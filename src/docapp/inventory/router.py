"""HTTP-адаптер модуля «Инвентаризация» (ADR-0017, ADR-0041, ADR-0042).

Правил здесь нет: проверки — в `service.py`, права — в `core/access`,
сотрудники — у модуля `people`. Роутер переводит HTTP в вызовы сервиса и
обратно.

Доступ: `inventory.view` — медсестра, старшая, заведующий; `inventory.manage` —
старшая и заведующий. Формы, регистрация оборудования, печать QR-меток и
импорт Excel рисуются только при `can_manage`.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

import segno
from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from docapp.config import inventory_dir, public_url
from docapp.core import access, web
from docapp.core.registry import container_of
from docapp.domain.employee import Employee
from docapp.inventory import import_xls, labels
from docapp.inventory.container import InventoryContainer
from docapp.inventory.service import (
    LABEL_COLUMNS,
    LABEL_ROWS,
    MAX_LABELS_PER_BATCH,
    InventoryError,
)
from docapp.inventory.store import Event, Item, Label
from docapp.people.container import PeopleContainer

TEMPLATES = web.templates(Path(__file__).parent / "templates")

router = APIRouter(prefix="/inventory")

#: Поля формы аппарата (порядок важен для подстановки значений после ошибки).
_ITEM_FORM_FIELDS: tuple[str, ...] = (
    "inv_number",
    "serial_number",
    "name",
    "category_id",
    "model",
    "year",
    "commissioned_at",
    "location_id",
    "note",
)

#: Поля формы локации.
_LOCATION_FORM_FIELDS: tuple[str, ...] = (
    "kind",
    "name",
    "number",
    "base",
    "building",
    "floor",
)

#: Поля формы регистрации нового аппарата (поля карточки плюс метка).
_REGISTER_NEW_FIELDS: tuple[str, ...] = (
    "inv_number",
    "serial_number",
    "name",
    "category_id",
    "new_category",
    "model",
    "year",
    "commissioned_at",
    "note",
)

#: Максимальный размер файла импорта.
_IMPORT_MAX_BYTES = 15 * 1024 * 1024
_FILE_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _service(request: Request):
    """Сервис из контейнера модуля (шов реестра, ADR-0017)."""
    return container_of(request, "inventory", InventoryContainer).service


def _people_names(request: Request) -> dict[int, str]:
    """ФИО сотрудников через владельца справочника (`people`), не JOIN'ом."""
    employees = container_of(request, "people", PeopleContainer).employees
    return {
        employee.id: employee.full_name
        for employee in employees.list_all()
        if employee.id is not None
    }


def _page_user(request: Request, permission: str = access.INVENTORY_VIEW) -> Employee | None:
    """Пользователь страницы: нет сессии — None (редирект), нет права — 403."""
    user = access.current_user(request)
    if user is not None:
        access.ensure(
            user,
            permission,
            message=(
                "Раздел «Инвентаризация» доступен медсестре, старшей сестре "
                "и заведующему"
            ),
        )
    return user


def _user_id(user: Employee) -> int:
    """id вошедшего: сессия хранит именно его, None тут невозможен."""
    if user.id is None:
        raise RuntimeError("У вошедшего сотрудника нет id")
    return user.id


def _human_dt(value: str) -> str:
    """ISO-время → «ДД.ММ.ГГГГ ЧЧ:ММ»."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return value


def _human_date(value: str) -> str:
    """ISO-дата → «ДД.ММ.ГГГГ»."""
    if not value:
        return ""
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except ValueError:
        return value


def _int_param(value: str | None) -> int | None:
    """Число из строки запроса; пусто или мусор — None."""
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _form_text(form, key: str) -> str:
    """Текстовое значение поля формы (пусто, если поля нет)."""
    return str(form.get(key) or "")


def _render(request: Request, user: Employee, template: str, context: dict,
            status_code: int = 200) -> HTMLResponse:
    """Отрисовать страницу с общим для раздела контекстом."""
    context.setdefault("user", user)
    context.setdefault("flash", request.session.pop("flash", None))
    context.setdefault(
        "can_manage", access.has(user.role, access.INVENTORY_MANAGE)
    )
    return TEMPLATES.TemplateResponse(
        request, template, context, status_code=status_code
    )


def _catalog(request: Request):
    """Локации и категории (включая архивные) — для подписей и фильтров."""
    service = _service(request)
    locations = {
        location.id: location
        for location in service.list_locations(include_inactive=True)
    }
    categories = {
        category.id: category
        for category in service.list_categories(include_inactive=True)
    }
    return locations, categories


def _event_text(event: Event, from_label: str, to_label: str) -> str:
    """Человеческий текст события истории."""
    if event.kind == labels.EVENT_CREATED:
        return labels.EVENT_LABELS[labels.EVENT_CREATED]
    if event.kind == labels.EVENT_EDITED:
        return (
            f"{labels.EVENT_LABELS[labels.EVENT_EDITED]}: {event.note}"
            if event.note
            else labels.EVENT_LABELS[labels.EVENT_EDITED]
        )
    if event.kind == labels.EVENT_MOVED:
        return f"{labels.EVENT_LABELS[labels.EVENT_MOVED]}: {from_label} → {to_label}"
    if event.kind in (labels.EVENT_LABEL_BOUND, labels.EVENT_LABEL_UNBOUND):
        return (
            f"{labels.EVENT_LABELS[event.kind]}: {event.note}"
            if event.note
            else labels.EVENT_LABELS[event.kind]
        )
    if event.kind == labels.EVENT_STATUS:
        return event.note or labels.EVENT_LABELS[labels.EVENT_STATUS]
    if event.kind == labels.EVENT_SCAN:
        return event.note or labels.EVENT_LABELS[labels.EVENT_SCAN]
    return event.note or event.kind


# ── QR и печать меток ────────────────────────────────────────────────


def _qr_svg(text: str) -> str:
    """QR-код встроенным SVG (segno): чёрный на белом с белым полем.

    segno рисует без viewBox — добавляем его, чтобы CSS масштабировал код
    ровно в 27 мм на наклейке 35×35 мм, а не оставлял в углу 37 пикселей.
    """
    qr = segno.make(text, error="m")
    svg = qr.svg_inline(border=4, dark="#000000", light="#ffffff", scale=1)
    match = re.search(r'<svg[^>]*\bwidth="(\d+)"[^>]*\bheight="(\d+)"', svg)
    if match:
        svg = svg.replace(
            "<svg ", f'<svg viewBox="0 0 {match.group(1)} {match.group(2)}" ', 1
        )
    return svg


def _token_url(request: Request, token: str) -> str:
    """Адрес карточки для QR: публичный адрес или адрес запроса."""
    base = public_url() or str(request.base_url).rstrip("/")
    return f"{base}/inventory/i/{token}"


def _print_context(request: Request, tokens: list[str], copies: int, *,
                   title: str, back_url: str, meta: str = "") -> dict:
    """Контекст печатного листа: токены размножены на копии, нарезаны на страницы."""
    cols = LABEL_COLUMNS.get(copies, LABEL_COLUMNS[2])
    per_page = cols * LABEL_ROWS
    stickers: list[dict] = []
    for token in tokens:
        qr = _qr_svg(_token_url(request, token))
        for _ in range(copies):
            stickers.append({"token": token, "qr": qr})
    pages = [stickers[index:index + per_page] for index in range(0, len(stickers), per_page)]
    return {
        "title": title,
        "meta": meta,
        "pages": pages,
        "cols": cols,
        "per_page": per_page,
        "total_labels": len(tokens),
        "total_stickers": len(stickers),
        "back_url": back_url,
    }


# ── обзор раздела ────────────────────────────────────────────────────


@router.get("", response_class=HTMLResponse)
def overview(request: Request):
    """Обзор: сводка по аппаратам, меткам и ссылки на действия."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    stats = service.stats()
    label_stats = service.label_stats()
    status_rows = [
        {
            "key": status,
            "label": labels.STATUS_LABELS[status],
            "count": stats["by_status"].get(status, 0),
        }
        for status in labels.STATUS_ORDER
    ]
    return _render(
        request,
        user,
        "inventory.html",
        {"stats": stats, "status_rows": status_rows, "label_stats": label_stats},
    )


# ── картотека ────────────────────────────────────────────────────────


@router.get("/items", response_class=HTMLResponse)
def items_page(request: Request):
    """Картотека: поиск, фильтры по локации, категории, статусу и метке."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    params = request.query_params
    q = params.get("q", "")
    location_filter = _int_param(params.get("location"))
    category_filter = _int_param(params.get("category"))
    status_filter = params.get("status") or ""
    if status_filter not in labels.STATUS_ORDER:
        status_filter = ""
    label_filter = params.get("label") or ""
    has_label = {"bound": True, "missing": False}.get(label_filter)

    items = service.list_items(
        q=q,
        location_id=location_filter,
        category_id=category_filter,
        status=status_filter or None,
        has_label=has_label,
    )
    locations, categories = _catalog(request)
    label_map = service.label_map()
    rows = [
        {
            "item": item,
            "category": categories.get(item.category_id) if item.category_id else None,
            "location": locations.get(item.location_id),
            "label_token": label_map[item.id].token if item.id in label_map else "",
        }
        for item in items
    ]
    return _render(
        request,
        user,
        "items.html",
        {
            "rows": rows,
            "q": q,
            "location_filter": location_filter,
            "category_filter": category_filter,
            "status_filter": status_filter,
            "label_filter": label_filter,
            "location_options": service.list_locations(),
            "category_options": service.list_categories(),
            "status_order": labels.STATUS_ORDER,
            "status_labels": labels.STATUS_LABELS,
        },
    )


def _category_options(service, current_id: int | None):
    """Активные категории плюс текущая, даже если она скрыта."""
    options = list(service.list_categories())
    if current_id is not None and not any(c.id == current_id for c in options):
        current = service.get_category(current_id)
        if current is not None:
            options.append(current)
    return options


def _location_options(service, current_id: int | None):
    """Активные локации плюс текущая, даже если она в архиве."""
    options = list(service.list_locations())
    if current_id is not None and not any(l.id == current_id for l in options):
        current = service.get_location(current_id)
        if current is not None:
            options.append(current)
    return options


def _item_form_values(item: Item) -> dict:
    """Значения формы правки из карточки."""
    return {
        "inv_number": item.inv_number,
        "serial_number": item.serial_number,
        "name": item.name,
        "category_id": str(item.category_id) if item.category_id else "",
        "model": item.model,
        "year": "" if item.year is None else str(item.year),
        "commissioned_at": item.commissioned_at,
        "location_id": str(item.location_id),
        "note": item.note,
    }


def _render_item_form(
    request: Request,
    user: Employee,
    *,
    values: dict,
    item: Item | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Форма создания/правки аппарата (одна на оба случая)."""
    service = _service(request)
    current_category = _int_param(str(values.get("category_id") or ""))
    current_location = _int_param(str(values.get("location_id") or ""))
    return _render(
        request,
        user,
        "item_form.html",
        {
            "item": item,
            "values": values,
            "error": error,
            "categories": _category_options(service, current_category),
            "locations": _location_options(service, current_location),
            "status_labels": labels.STATUS_LABELS,
        },
        status_code=status_code,
    )


@router.get("/items/new", response_class=HTMLResponse)
def item_new_page(request: Request):
    """Форма нового аппарата (без метки; метку привязывают на обходе)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    locations = service.list_locations()
    default_location = next(
        (loc.id for loc in locations if loc.kind == labels.LOCATION_STORAGE), None
    )
    values = {field: "" for field in _ITEM_FORM_FIELDS}
    if default_location is not None:
        values["location_id"] = str(default_location)
    return _render_item_form(request, user, values=values)


@router.post("/items")
async def item_create(request: Request):
    """Завести аппарат; ошибка правил возвращает форму с сообщением."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    values = {field: _form_text(form, field) for field in _ITEM_FORM_FIELDS}
    service = _service(request)
    try:
        item = service.create_item(
            _user_id(user),
            inv_number=values["inv_number"],
            serial_number=values["serial_number"],
            name=values["name"],
            category_id=values["category_id"],
            model=values["model"],
            year=values["year"],
            commissioned_at=values["commissioned_at"],
            location_id=values["location_id"],
            note=values["note"],
        )
    except InventoryError as exc:
        return _render_item_form(
            request, user, values=values, error=str(exc), status_code=400
        )
    request.session["flash"] = f"Аппарат «{item.name}» добавлен"
    return RedirectResponse(f"/inventory/items/{item.id}", status_code=303)


@router.get("/items/{item_id}", response_class=HTMLResponse)
def item_page(request: Request, item_id: int):
    """Карточка аппарата: поля, метка, история и действия по правам."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/items", status_code=303)

    locations, categories = _catalog(request)
    names = _people_names(request)
    label = service.item_label(item.id)
    events = []
    for event in service.list_events(item.id, limit=20):
        from_location = (
            locations.get(event.from_location_id) if event.from_location_id else None
        )
        to_location = (
            locations.get(event.to_location_id) if event.to_location_id else None
        )
        events.append(
            {
                "at": _human_dt(event.at),
                "who": names.get(event.by_id, "—") if event.by_id else "—",
                "kind": event.kind,
                "text": _event_text(
                    event,
                    from_location.label if from_location else "?",
                    to_location.label if to_location else "?",
                ),
            }
        )
    return _render(
        request,
        user,
        "item.html",
        {
            "item": item,
            "category": categories.get(item.category_id) if item.category_id else None,
            "location": locations.get(item.location_id),
            "status_label": labels.STATUS_LABELS.get(item.status, item.status),
            "created_by_name": names.get(item.created_by, "—"),
            "created_at": _human_dt(item.created_at),
            "updated_at": _human_dt(item.updated_at),
            "commissioned_label": _human_date(item.commissioned_at),
            "events": events,
            "label": label,
            "label_bound_at": _human_dt(label.bound_at) if label and label.bound_at else "",
            "label_bound_by": (
                names.get(label.bound_by, "—") if label and label.bound_by else ""
            ),
        },
    )


@router.get("/items/{item_id}/edit", response_class=HTMLResponse)
def item_edit_page(request: Request, item_id: int):
    """Форма правки карточки (только старшая и заведующий)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/items", status_code=303)
    return _render_item_form(
        request, user, values=_item_form_values(item), item=item
    )


@router.post("/items/{item_id}/edit")
async def item_update(request: Request, item_id: int):
    """Сохранить карточку; ошибка правил возвращает форму с сообщением."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    values = {field: _form_text(form, field) for field in _ITEM_FORM_FIELDS}
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/items", status_code=303)
    try:
        updated = service.update_item(
            _user_id(user),
            item_id,
            inv_number=values["inv_number"],
            serial_number=values["serial_number"],
            name=values["name"],
            category_id=values["category_id"],
            model=values["model"],
            year=values["year"],
            commissioned_at=values["commissioned_at"],
            location_id=values["location_id"],
            note=values["note"],
        )
    except InventoryError as exc:
        return _render_item_form(
            request, user, values=values, item=item, error=str(exc), status_code=400
        )
    request.session["flash"] = f"Карточка «{updated.name}» сохранена"
    return RedirectResponse(f"/inventory/items/{updated.id}", status_code=303)


@router.post("/items/{item_id}/unbind-label")
def item_unbind_label(request: Request, item_id: int):
    """Отвязать метку от аппарата (исправление ошибки привязки)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _service(request).unbind_label(_user_id(user), item_id)
    except InventoryError as exc:
        request.session["flash"] = str(exc)
    else:
        request.session["flash"] = "Метка отвязана — код можно привязать заново"
    return RedirectResponse(f"/inventory/items/{item_id}", status_code=303)


@router.get("/items/{item_id}/label")
def item_label_print(request: Request, item_id: int):
    """Печать наклейки аппарата (тот же токен, по умолчанию две копии)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/items", status_code=303)
    label = service.item_label(item.id)
    if label is None:
        request.session["flash"] = "У аппарата нет привязанной метки"
        return RedirectResponse(f"/inventory/items/{item_id}", status_code=303)
    copies = _int_param(request.query_params.get("copies")) or 2
    if copies not in LABEL_COLUMNS:
        copies = 2
    context = _print_context(
        request,
        [label.token],
        copies,
        title=f"Метка: {item.name}",
        back_url=f"/inventory/items/{item_id}",
        meta=(
            f"Инв. № {item.inv_number or '—'} · код {label.token} · "
            f"копий: {copies}"
        ),
    )
    return TEMPLATES.TemplateResponse(request, "labels_print.html", context)


@router.get("/i/{token}")
def item_by_token(request: Request, token: str):
    """Переход по QR: привязанная метка ведёт в карточку аппарата."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    label, item = service.lookup_label(token)
    code = token.strip().upper()
    if label is not None and item is not None:
        return RedirectResponse(f"/inventory/items/{item.id}", status_code=303)
    return _render(
        request,
        user,
        "label_free.html",
        {"token": code, "known": label is not None},
        status_code=200 if label is not None else 404,
    )


# ── регистрация оборудования ────────────────────────────────────────


def _active_location(service, value: str | None):
    """Активная локация из параметра запроса или None."""
    location_id = _int_param(value)
    if location_id is None:
        return None
    location = service.get_location(location_id)
    if location is None or not location.active:
        return None
    return location


def _registration_results(request: Request, location, items) -> list[dict]:
    """Строки результата поиска для страницы регистрации и JSON-поиска."""
    service = _service(request)
    locations, categories = _catalog(request)
    label_map = service.label_map()
    return [
        {
            "item": item,
            "category": categories.get(item.category_id) if item.category_id else None,
            "location": locations.get(item.location_id),
            "label_token": label_map[item.id].token if item.id in label_map else "",
        }
        for item in items
    ]


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    """Регистрация оборудования: выбор локации и поиск одним полем."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    params = request.query_params
    location = _active_location(service, params.get("location"))
    q = params.get("q", "")
    inv = params.get("inv", "")
    serial = params.get("serial", "")
    # Старые ссылки с inv/serial ещё работают; новое поле одно — q.
    query = q if q.strip() else (inv or serial)
    results = []
    searched = False
    if location is not None and query.strip():
        searched = True
        if q.strip():
            items = service.find_items_any(q)
        else:
            items = service.find_items(inv=inv, serial=serial)
        results = _registration_results(request, location, items)
    return _render(
        request,
        user,
        "register.html",
        {
            "locations": service.list_locations(),
            "location": location,
            "q": query,
            "searched": searched,
            "results": results,
            "kinds": labels.LOCATION_KINDS,
            "kind_labels": labels.LOCATION_KIND_LABELS,
        },
    )


@router.get("/register/search")
def register_search(request: Request):
    """Живой поиск по номеру для страницы регистрации (JSON)."""
    user = access.current_user(request)
    if user is None:
        return JSONResponse({"error": "Требуется вход"}, status_code=401)
    if not access.has(user.role, access.INVENTORY_MANAGE):
        return JSONResponse({"error": "Нет доступа"}, status_code=403)
    service = _service(request)
    params = request.query_params
    location = _active_location(service, params.get("location"))
    if location is None:
        return JSONResponse({"error": "Локация не найдена"}, status_code=400)
    q = params.get("q", "")
    rows = _registration_results(request, location, service.find_items_any(q))
    results = []
    for row in rows:
        item = row["item"]
        token = row["label_token"]
        results.append(
            {
                "id": item.id,
                "name": item.name,
                "inv_number": item.inv_number,
                "serial_number": item.serial_number,
                "category": row["category"].name if row["category"] else "",
                "location": row["location"].label if row["location"] else "",
                "has_label": bool(token),
                "label_token": token,
                "bind_url": f"/inventory/register/{item.id}?location={location.id}",
                "card_url": f"/inventory/items/{item.id}",
            }
        )
    return JSONResponse(
        {
            "count": len(results),
            "query": q,
            "results": results,
            "create_url": (
                f"/inventory/register/new?location={location.id}"
                f"&inv={quote(q.strip())}"
            ),
        }
    )


@router.post("/register/locations")
async def register_location_create(request: Request):
    """Добавить локацию прямо на обходе (старшая/заведующий)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    service = _service(request)
    try:
        location = service.add_location(
            kind=_form_text(form, "kind") or labels.LOCATION_OR,
            name=_form_text(form, "name"),
            number=_form_text(form, "number"),
            base=_form_text(form, "base"),
        )
    except InventoryError as exc:
        request.session["flash"] = str(exc)
        return RedirectResponse("/inventory/register", status_code=303)
    return RedirectResponse(
        f"/inventory/register?location={location.id}", status_code=303
    )


def _render_register_new(
    request: Request,
    user: Employee,
    *,
    location,
    values: dict,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Форма регистрации нового аппарата (с выбором метки)."""
    service = _service(request)
    return _render(
        request,
        user,
        "register_new.html",
        {
            "location": location,
            "values": values,
            "error": error,
            "categories": _category_options(
                service, _int_param(str(values.get("category_id") or ""))
            ),
            "status_labels": labels.STATUS_LABELS,
        },
        status_code=status_code,
    )


@router.get("/register/new", response_class=HTMLResponse)
def register_new_page(request: Request):
    """Форма нового аппарата на обходе (локация уже выбрана)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    location = _active_location(service, request.query_params.get("location"))
    if location is None:
        request.session["flash"] = "Сначала выберите локацию"
        return RedirectResponse("/inventory/register", status_code=303)
    values = {field: "" for field in _REGISTER_NEW_FIELDS}
    values["inv_number"] = request.query_params.get("inv", "")
    values["serial_number"] = request.query_params.get("serial", "")
    return _render_register_new(
        request, user, location=location, values=values
    )


@router.post("/register/new")
async def register_new_create(request: Request):
    """Завести новый аппарат и привязать к нему отсканированную метку."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    location_id = _form_text(form, "location_id")
    values = {field: _form_text(form, field) for field in _REGISTER_NEW_FIELDS}
    token = _form_text(form, "token")
    service = _service(request)
    location = _active_location(service, location_id)
    if location is None:
        request.session["flash"] = "Сначала выберите локацию"
        return RedirectResponse("/inventory/register", status_code=303)
    try:
        if values["new_category"].strip():
            category = service.resolve_category(values["new_category"])
            category_id = category.id
        else:
            category_id = values["category_id"]
        item = service.register_new_item(
            _user_id(user),
            inv_number=values["inv_number"],
            serial_number=values["serial_number"],
            name=values["name"],
            category_id=category_id,
            location_id=location.id,
            model=values["model"],
            year=values["year"],
            commissioned_at=values["commissioned_at"],
            note=values["note"],
            token=token,
        )
    except InventoryError as exc:
        return _render_register_new(
            request,
            user,
            location=location,
            values={**values, "token": token},
            error=str(exc),
            status_code=400,
        )
    label = service.item_label(item.id)
    request.session["flash"] = (
        f"Зарегистрировано: «{item.name}»"
        + (f" · метка {label.token}" if label is not None else "")
    )
    return RedirectResponse(
        f"/inventory/register?location={location.id}", status_code=303
    )


def _render_register_item(
    request: Request,
    user: Employee,
    *,
    item: Item,
    location,
    locations: list,
    error: str | None = None,
    token: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    """Страница привязки метки к существующему аппарату."""
    service = _service(request)
    label = service.item_label(item.id)
    _, categories = _catalog(request)
    return _render(
        request,
        user,
        "register_item.html",
        {
            "item": item,
            "category": categories.get(item.category_id) if item.category_id else None,
            "item_location": service.get_location(item.location_id),
            "location": location,
            "target_location": location or service.get_location(item.location_id),
            "locations": locations,
            "label": label,
            "error": error,
            "token": token,
        },
        status_code=status_code,
    )


@router.get("/register/{item_id}", response_class=HTMLResponse)
def register_item_page(request: Request, item_id: int):
    """Привязка метки к найденному по номеру аппарату."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/register", status_code=303)
    location = _active_location(service, request.query_params.get("location"))
    return _render_register_item(
        request,
        user,
        item=item,
        location=location,
        locations=service.list_locations(),
    )


@router.post("/register/{item_id}/bind")
async def register_item_bind(request: Request, item_id: int):
    """Привязать отсканированную метку к аппарату и задать локацию."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    item = service.get_item(item_id)
    if item is None:
        request.session["flash"] = "Аппарат не найден"
        return RedirectResponse("/inventory/register", status_code=303)
    form = await request.form()
    location_id = _form_text(form, "location_id")
    token = _form_text(form, "token")
    location = _active_location(service, location_id)
    try:
        updated = service.bind_label(
            _user_id(user), item_id, token, location_id
        )
    except InventoryError as exc:
        return _render_register_item(
            request,
            user,
            item=item,
            location=location,
            locations=service.list_locations(),
            error=str(exc),
            token=token,
            status_code=400,
        )
    label = service.item_label(updated.id)
    request.session["flash"] = (
        f"Метка привязана: «{updated.name}»"
        + (f" · код {label.token}" if label is not None else "")
    )
    target_location = location.id if location is not None else updated.location_id
    return RedirectResponse(
        f"/inventory/register?location={target_location}", status_code=303
    )


# ── печать партий меток ──────────────────────────────────────────────


@router.get("/labels", response_class=HTMLResponse)
def labels_page(request: Request):
    """Страница QR-меток: сколько свободно, партии, печать новой партии."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    batch_rows = []
    for batch in service.list_label_batches(20):
        batch_labels = service.labels_for_batch(batch.id)
        batch_rows.append(
            {
                "batch": batch,
                "labels": len(batch_labels),
                "bound": sum(1 for label in batch_labels if label.item_id is not None),
            }
        )
    return _render(
        request,
        user,
        "labels.html",
        {
            "stats": service.label_stats(),
            "batch_rows": batch_rows,
            "copies_options": (1, 2, 3),
            "default_copies": 2,
            "default_count": 50,
            "max_labels": MAX_LABELS_PER_BATCH,
        },
    )


@router.post("/labels/batches")
async def label_batch_create(request: Request):
    """Напечатать новую партию заранее (метки свободны до привязки)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    try:
        batch = _service(request).create_label_batch(
            _user_id(user),
            _form_text(form, "count"),
            _form_text(form, "copies") or "2",
            note=_form_text(form, "note"),
        )
    except InventoryError as exc:
        request.session["flash"] = str(exc)
        return RedirectResponse("/inventory/labels", status_code=303)
    return RedirectResponse(
        f"/inventory/labels/batches/{batch.id}", status_code=303
    )


@router.get("/labels/batches/{batch_id}")
def label_batch_print(request: Request, batch_id: int):
    """Печатный лист партии (35×35 мм, сетка по копиям)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    batch = service.get_label_batch(batch_id)
    if batch is None:
        request.session["flash"] = "Партия не найдена"
        return RedirectResponse("/inventory/labels", status_code=303)
    labels_list = service.labels_for_batch(batch.id)
    tokens = [label.token for label in labels_list]
    context = _print_context(
        request,
        tokens,
        batch.copies,
        title=f"QR-метки · партия №{batch.id}",
        back_url="/inventory/labels",
        meta=(
            f"{_human_dt(batch.created_at)} · меток: {len(tokens)} · "
            f"копий: {batch.copies} · наклеек: {len(tokens) * batch.copies}"
        ),
    )
    return TEMPLATES.TemplateResponse(request, "labels_print.html", context)


# ── импорт Excel ─────────────────────────────────────────────────────


def _imports_dir() -> Path:
    """Папка загруженных файлов импорта (внутри каталога модуля)."""
    path = inventory_dir() / "imports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _render_import_page(request: Request, user: Employee, *, error: str | None = None,
                        preview: dict | None = None, result: dict | None = None,
                        status_code: int = 200) -> HTMLResponse:
    """Страница импорта: загрузка, предпросмотр, результат."""
    return _render(
        request,
        user,
        "import.html",
        {"error": error, "preview": preview, "result": result},
        status_code=status_code,
    )


@router.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
    """Импорт картотеки из Excel."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return _render_import_page(request, user)


@router.post("/import/preview", response_class=HTMLResponse)
async def import_preview(request: Request, file: UploadFile = File(...)):
    """Проверить файл и показать сводку перед импортом."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    filename = file.filename or ""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".xls", ".xlsx", ".xlsm"}:
        return _render_import_page(
            request, user, error="Нужен файл Excel: .xls или .xlsx",
            status_code=400,
        )
    data = await file.read()
    if not data:
        return _render_import_page(request, user, error="Файл пуст", status_code=400)
    if len(data) > _IMPORT_MAX_BYTES:
        return _render_import_page(
            request, user, error="Файл больше 15 МБ", status_code=400
        )
    try:
        parsed = import_xls.parse_excel(data, filename)
    except import_xls.ImportXlsError as exc:
        return _render_import_page(request, user, error=str(exc), status_code=400)
    file_id = uuid.uuid4().hex
    (_imports_dir() / f"{file_id}{suffix}").write_bytes(data)
    summary = import_xls.summarize(parsed, import_xls.SCOPE_MED)
    preview = {
        "file_id": file_id,
        "filename": Path(filename).name,
        "summary": summary,
        "scopes": [scope for scope, _ in summary["analytics"]],
        "scope": summary["scope"],
    }
    return _render_import_page(request, user, preview=preview)


@router.post("/import/commit", response_class=HTMLResponse)
async def import_commit(request: Request):
    """Импортировать строки выбранной аналитики в картотеку."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    file_id = _form_text(form, "file_id").strip()
    scope = _form_text(form, "scope").strip() or import_xls.SCOPE_MED
    if not _FILE_ID_RE.match(file_id):
        request.session["flash"] = "Файл не найден — загрузите заново"
        return RedirectResponse("/inventory/import", status_code=303)
    found = sorted(_imports_dir().glob(f"{file_id}.*"))
    if not found:
        request.session["flash"] = "Файл не найден — загрузите заново"
        return RedirectResponse("/inventory/import", status_code=303)
    path = found[0]
    try:
        parsed = import_xls.parse_excel(path.read_bytes(), path.name)
    except import_xls.ImportXlsError as exc:
        return _render_import_page(request, user, error=str(exc), status_code=400)
    service = _service(request)
    storage = service.default_storage_location()
    if storage is None:
        return _render_import_page(
            request, user, error="В справочнике нет локации «Склад»", status_code=400
        )
    rows = import_xls.rows_for_scope(parsed, scope)
    result = service.import_items(_user_id(user), rows, storage.id)
    result.update(
        {
            "scope": scope,
            "total_in_scope": len(rows),
            "filename": path.name,
            "location": storage.label,
        }
    )
    try:
        path.unlink()
    except OSError:
        pass
    return _render_import_page(request, user, result=result)


# ── локации ──────────────────────────────────────────────────────────


def _render_locations_page(request: Request, user: Employee,
                           error: str | None = None,
                           status_code: int = 200) -> HTMLResponse:
    """Справочник локаций."""
    service = _service(request)
    return _render(
        request,
        user,
        "locations.html",
        {
            "locations": service.list_locations(include_inactive=True),
            "kind_labels": labels.LOCATION_KIND_LABELS,
            "error": error,
        },
        status_code=status_code,
    )


def _location_values(location=None, form=None) -> dict:
    """Значения формы локации из записи или из присланной формы."""
    if form is not None:
        return {field: _form_text(form, field) for field in _LOCATION_FORM_FIELDS}
    values = {field: "" for field in _LOCATION_FORM_FIELDS}
    if location is not None:
        values = {
            "kind": location.kind,
            "name": location.name,
            "number": location.number,
            "base": location.base,
            "building": location.building,
            "floor": location.floor,
        }
    else:
        values["kind"] = labels.LOCATION_OR
    return values


def _render_location_form(
    request: Request,
    user: Employee,
    *,
    values: dict,
    location=None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Форма создания/правки локации."""
    return _render(
        request,
        user,
        "location_form.html",
        {
            "location": location,
            "values": values,
            "error": error,
            "kinds": labels.LOCATION_KINDS,
            "kind_labels": labels.LOCATION_KIND_LABELS,
        },
        status_code=status_code,
    )


@router.get("/locations", response_class=HTMLResponse)
def locations_page(request: Request):
    """Справочник локаций: операционные, склад, внешние."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return _render_locations_page(request, user)


@router.get("/locations/new", response_class=HTMLResponse)
def location_new_page(request: Request):
    """Форма новой локации (только старшая и заведующий)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return _render_location_form(request, user, values=_location_values())


@router.post("/locations")
async def location_create(request: Request):
    """Добавить локацию."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    values = _location_values(form=form)
    service = _service(request)
    try:
        location = service.add_location(
            kind=values["kind"],
            name=values["name"],
            number=values["number"],
            base=values["base"],
            building=values["building"],
            floor=values["floor"],
        )
    except InventoryError as exc:
        return _render_location_form(
            request, user, values=values, error=str(exc), status_code=400
        )
    request.session["flash"] = f"Локация «{location.label}» добавлена"
    return RedirectResponse("/inventory/locations", status_code=303)


@router.get("/locations/{location_id}/edit", response_class=HTMLResponse)
def location_edit_page(request: Request, location_id: int):
    """Форма правки локации (только старшая и заведующий)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    location = _service(request).get_location(location_id)
    if location is None:
        request.session["flash"] = "Локация не найдена"
        return RedirectResponse("/inventory/locations", status_code=303)
    return _render_location_form(
        request, user, values=_location_values(location=location), location=location
    )


@router.post("/locations/{location_id}/edit")
async def location_update(request: Request, location_id: int):
    """Сохранить поля локации."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    location = service.get_location(location_id)
    if location is None:
        request.session["flash"] = "Локация не найдена"
        return RedirectResponse("/inventory/locations", status_code=303)
    form = await request.form()
    values = _location_values(form=form)
    try:
        updated = service.update_location(
            location_id,
            kind=values["kind"],
            name=values["name"],
            number=values["number"],
            base=values["base"],
            building=values["building"],
            floor=values["floor"],
        )
    except InventoryError as exc:
        return _render_location_form(
            request, user, values=values, location=location,
            error=str(exc), status_code=400,
        )
    request.session["flash"] = f"Локация «{updated.label}» сохранена"
    return RedirectResponse("/inventory/locations", status_code=303)


@router.post("/locations/{location_id}/archive")
def location_archive(request: Request, location_id: int):
    """Убрать локацию в архив (если в ней нет аппаратов)."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        location = _service(request).set_location_active(location_id, False)
    except InventoryError as exc:
        request.session["flash"] = str(exc)
        return RedirectResponse("/inventory/locations", status_code=303)
    request.session["flash"] = f"Локация «{location.label}» в архиве"
    return RedirectResponse("/inventory/locations", status_code=303)


@router.post("/locations/{location_id}/restore")
def location_restore(request: Request, location_id: int):
    """Вернуть локацию из архива."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    try:
        location = _service(request).set_location_active(location_id, True)
    except InventoryError as exc:
        request.session["flash"] = str(exc)
        return RedirectResponse("/inventory/locations", status_code=303)
    request.session["flash"] = f"Локация «{location.label}» возвращена"
    return RedirectResponse("/inventory/locations", status_code=303)


# ── категории ────────────────────────────────────────────────────────


def _render_categories_page(
    request: Request,
    user: Employee,
    *,
    error: str | None = None,
    new_name: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    """Справочник категорий: добавление, переименование, скрытие."""
    service = _service(request)
    return _render(
        request,
        user,
        "categories.html",
        {
            "categories": service.list_categories(include_inactive=True),
            "error": error,
            "new_name": new_name,
        },
        status_code=status_code,
    )


@router.get("/categories", response_class=HTMLResponse)
def categories_page(request: Request):
    """Справочник категорий."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return _render_categories_page(request, user)


@router.post("/categories")
async def category_create(request: Request):
    """Добавить категорию."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    name = _form_text(form, "name")
    try:
        category = _service(request).add_category(name)
    except InventoryError as exc:
        return _render_categories_page(
            request, user, error=str(exc), new_name=name, status_code=400
        )
    request.session["flash"] = f"Категория «{category.name}» добавлена"
    return RedirectResponse("/inventory/categories", status_code=303)


@router.post("/categories/{category_id}")
async def category_rename(request: Request, category_id: int):
    """Переименовать категорию."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    form = await request.form()
    name = _form_text(form, "name")
    try:
        category = _service(request).rename_category(category_id, name)
    except InventoryError as exc:
        return _render_categories_page(
            request, user, error=str(exc), status_code=400
        )
    request.session["flash"] = f"Категория переименована: «{category.name}»"
    return RedirectResponse("/inventory/categories", status_code=303)


@router.post("/categories/{category_id}/toggle")
def category_toggle(request: Request, category_id: int):
    """Скрыть категорию или вернуть в список."""
    user = _page_user(request, access.INVENTORY_MANAGE)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    category = service.get_category(category_id)
    if category is None:
        request.session["flash"] = "Категория не найдена"
        return RedirectResponse("/inventory/categories", status_code=303)
    updated = service.set_category_active(category_id, not category.active)
    request.session["flash"] = (
        f"Категория «{updated.name}» возвращена"
        if updated.active
        else f"Категория «{updated.name}» скрыта"
    )
    return RedirectResponse("/inventory/categories", status_code=303)
