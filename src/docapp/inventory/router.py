"""HTTP-адаптер модуля «Инвентаризация» (ADR-0017, ADR-0041).

Правил здесь нет: проверки — в `service.py`, права — в `core/access`,
сотрудники — у модуля `people`. Роутер переводит HTTP в вызовы сервиса и
обратно: список картотеки, карточка, формы, справочники локаций и категорий.

Доступ: `inventory.view` — медсестра, старшая, заведующий; `inventory.manage` —
старшая и заведующий. Формы и кнопки правки рисуются только при `can_manage`.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from docapp.core import access, web
from docapp.core.registry import container_of
from docapp.domain.employee import Employee
from docapp.inventory import labels
from docapp.inventory.container import InventoryContainer
from docapp.inventory.service import InventoryError
from docapp.inventory.store import Event, Item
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
    "number",
    "base",
    "building",
    "floor",
    "profile",
    "name",
)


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
    if event.kind == labels.EVENT_STATUS:
        return event.note or labels.EVENT_LABELS[labels.EVENT_STATUS]
    if event.kind == labels.EVENT_SCAN:
        return event.note or labels.EVENT_LABELS[labels.EVENT_SCAN]
    return event.note or event.kind


# ── обзор раздела ────────────────────────────────────────────────────


@router.get("", response_class=HTMLResponse)
def overview(request: Request):
    """Обзор: сводка по аппаратам и ссылки на картотеку и справочники."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    stats = service.stats()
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
        {"stats": stats, "status_rows": status_rows},
    )


# ── картотека ────────────────────────────────────────────────────────


@router.get("/items", response_class=HTMLResponse)
def items_page(request: Request):
    """Картотека: поиск, фильтры по локации, категории и статусу."""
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

    items = service.list_items(
        q=q,
        location_id=location_filter,
        category_id=category_filter,
        status=status_filter or None,
    )
    locations, categories = _catalog(request)
    rows = [
        {
            "item": item,
            "category": categories.get(item.category_id) if item.category_id else None,
            "location": locations.get(item.location_id),
        }
        for item in items
    ]
    location_options = service.list_locations()
    category_options = service.list_categories()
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
            "location_options": location_options,
            "category_options": category_options,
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
    """Форма нового аппарата (только старшая и заведующий)."""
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
    """Карточка аппарата: поля, история и (по правам) кнопка правки."""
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
    values = {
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
    return _render_item_form(request, user, values=values, item=item)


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


@router.get("/i/{token}")
def item_by_token(request: Request, token: str):
    """Переход по QR: токен ведёт в карточку аппарата (ADR-0041)."""
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    item = _service(request).get_item_by_token(token)
    if item is None:
        request.session["flash"] = "Аппарат с таким кодом не найден"
        return RedirectResponse("/inventory/items", status_code=303)
    return RedirectResponse(f"/inventory/items/{item.id}", status_code=303)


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
            "number": location.number,
            "base": location.base,
            "building": location.building,
            "floor": location.floor,
            "profile": location.profile,
            "name": location.name,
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
            number=values["number"],
            base=values["base"],
            building=values["building"],
            floor=values["floor"],
            profile=values["profile"],
            name=values["name"],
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
            number=values["number"],
            base=values["base"],
            building=values["building"],
            floor=values["floor"],
            profile=values["profile"],
            name=values["name"],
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
