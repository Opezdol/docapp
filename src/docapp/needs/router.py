"""Маршруты модуля `needs` («Потребности»): страница, JSON-API, отчёты (задача T6).

Доступ по ролям (ADR-11): врач — 403 везде (раздел для медсестёр);
медсестра — каталог и заявки (создание, правка, отправка своих); старшая
сестра и заведующий — всё: доска, правка любых заявок, отчёты, аналитика,
закрытие/переоткрытие недель.

Авторизация — core.access (`current_user`, `require`, `ensure`); модуль больше
не импортирует docapp.web.app, поэтому кругового импорта нет и роутер
подключается в create_app обычным include_router. Шаблоны — свои
(needs/templates) поверх общего base.html (web/templates): Jinja2Templates
принимает список директорий.

Ошибки бизнес-слоя транслируются в HTTP: NeedsForbidden → 403,
NeedsClosed → 409, прочие ValueError → 400.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from docapp.core import access, period, web
from docapp.core.registry import container_of
from docapp.domain.employee import Employee
from docapp.needs import statuses
from docapp.needs.analytics import summarize
from docapp.needs.catalog import (
    CATEGORY_LABELS,
    CATEGORY_MEDICAMENTS,
    CATEGORY_SOLUTIONS,
    SAFE_GROUP,
)
from docapp.needs.container import NeedsContainer
from docapp.needs.report import aggregate_requests, build_xlsx, html_table
from docapp.needs.service import NeedsClosed, NeedsForbidden, NeedsService

#: Директории шаблонов: сначала «Потребностей», затем общие (base.html).
TEMPLATES = web.templates(Path(__file__).parent / "templates")

router = APIRouter(prefix="/needs")


def _container(request: Request) -> NeedsContainer:
    """Контейнер модуля «Потребности» из состояния приложения."""
    return container_of(request, "needs", NeedsContainer)


def _service(request: Request) -> NeedsService:
    """Сервис «Потребностей» из контейнера модуля."""
    return _container(request).service


def _valid_category(value: str | None, *, param: str = "category") -> str:
    """Проверить обязательный параметр раздела; невалидный — HTTP 400."""
    if value in (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS):
        return value
    raise HTTPException(
        status_code=400,
        detail=f"Параметр {param} должен быть 'solutions' или 'medicaments'",
    )


# ── проверка ролей ──────────────────────────────────────────────────

def _require_not_doctor(user: Employee) -> None:
    """Врач не имеет доступа к «Потребностям» вовсе (ADR-11, ADR-0023)."""
    access.ensure(
        user,
        access.NEEDS_VIEW_OWN,
        access.NEEDS_VIEW_ALL,
        message="Потребности доступны медсестре, старшей сестре и заведующему",
    )


def _require_catalog(user: Employee) -> None:
    """Правка каталога расходки: разрешение needs.catalog (ADR-0019, ADR-0023)."""
    access.ensure(user, access.NEEDS_CATALOG, message="Доступ к каталогу запрещён")


def _require_full(user: Employee) -> None:
    """Полные права: доска, отчёты, закрытие недель (head_nurse/head)."""
    access.ensure(
        user, access.NEEDS_MANAGE, message="Доступно только старшей сестре или заведующему"
    )


def _api_user(request: Request) -> Employee:
    """Текущий пользователь для JSON-API; без сессии — 401."""
    user = access.api_user(request)
    assert user.id is not None  # вошедший сотрудник всегда с id из БД
    return user


# ── страница раздела ──────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
def needs_page(request: Request):
    """Страница раздела «Потребности»: заявка точки и доска старшей."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    _require_not_doctor(user)
    return TEMPLATES.TemplateResponse(
        request, "needs.html", {"user": user, "flash": None}
    )


# ── каталог ─────────────────────────────────────────────────────────

@router.get("/api/catalog")
def catalog(request: Request):
    """Каталог расходки: базы, точки и группы с позициями (nurse+).

    Группа «Сейф» в заявках сестёр не участвует (из неё строится чеклист в
    отчёте, ADR-0040), поэтому по умолчанию её нет. Редактор панели просит
    `?include_safe=1` и получает весь каталог.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    catalog_obj = _container(request).catalog
    groups = catalog_obj.groups()
    if request.query_params.get("include_safe") != "1":
        groups = {name: items for name, items in groups.items() if name != SAFE_GROUP}
    return {"bases": catalog_obj.bases(), "groups": groups}


@router.get("/api/catalog/audit")
def catalog_audit(request: Request):
    """Журнал правок каталога (needs.catalog): кто, когда и что менял.

    Отвечает на вопрос «кто убрал позицию из расходки», которого раньше не было:
    каталог был файлом, и правку было не проследить.
    """
    user = _api_user(request)
    _require_catalog(user)
    return {"audit": _service(request).catalog_audit(user.role)}


@router.get("/api/catalog/export")
def catalog_export(request: Request):
    """Выгрузка каталога в YAML — резервная копия, которую видно глазами.

    Импорт YAML остаётся только командой CLI (`docapp import-legacy --catalog`):
    в интерфейсе каталог правят по позициям, файлом его не затирают.
    """
    user = _api_user(request)
    _require_catalog(user)
    text = _service(request).catalog_export()
    filename = f"catalog-{date.today().isoformat()}.yaml"
    return Response(
        content=text.encode("utf-8"),
        media_type="application/x-yaml; charset=utf-8",
        headers={"Content-Disposition": web.content_disposition(filename)},
    )


@router.post("/api/catalog/item")
async def catalog_item_save(request: Request):
    """Добавить или изменить позицию каталога (needs.catalog).

    Тело: {group, name, unit}. Ответ — {ok, message}: текст для баннера.
    Правка пишется в журнал каталога тем же действием (ADR-0019).
    """
    user = _api_user(request)
    _require_catalog(user)
    body = await request.json()
    try:
        message = _service(request).catalog_upsert(
            user.id,
            user.role,
            str(body.get("group") or ""),
            str(body.get("name") or ""),
            str(body.get("unit") or ""),
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "message": message}


@router.post("/api/catalog/item/delete")
async def catalog_item_delete(request: Request):
    """Убрать позицию каталога (в отправленных заявках остаются снимки)."""
    user = _api_user(request)
    _require_catalog(user)
    body = await request.json()
    try:
        message = _service(request).catalog_delete_item(
            user.id, user.role, str(body.get("group") or ""), str(body.get("name") or "")
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "message": message}


@router.post("/api/catalog/point")
async def catalog_point_save(request: Request):
    """Добавить точку пополнения (нужна, когда у базы появляется новое место)."""
    user = _api_user(request)
    _require_catalog(user)
    body = await request.json()
    try:
        message = _service(request).catalog_add_point(
            user.id, user.role, str(body.get("base") or ""), str(body.get("point") or "")
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "message": message}


@router.post("/api/catalog/point/delete")
async def catalog_point_delete(request: Request):
    """Убрать точку пополнения."""
    user = _api_user(request)
    _require_catalog(user)
    body = await request.json()
    try:
        message = _service(request).catalog_delete_point(
            user.id, user.role, str(body.get("base") or ""), str(body.get("point") or "")
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "message": message}


@router.get("/api/closed")
def closed_sections(request: Request):
    """Закрытые разделы недели (nurse+): список {base, category} за неделю.

    Медсестре это нужно, чтобы сразу видеть закрытые разделы (не дожидаясь
    409 при сохранении). Данные не персональные — только факт закрытия
    раздела базы, поэтому доступны всем кроме врача.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    week = request.query_params.get("week") or period.week_start()
    return {"closed": _service(request).closed_sections(week), "week": week}


@router.get("/api/points")
def points_status(request: Request):
    """Статусы точек раздела (nurse+): для сетки точек.

    К ячейкам service.points_for_user добавлены ФИО автора заявки и признак
    «точка открыта старшей для дополнения» — по ним интерфейс решает, помечать
    ли точку занятой (ADR-0038). Обязателен параметр category.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    category = _valid_category(request.query_params.get("category"))
    week = request.query_params.get("week") or period.week_start()
    service = _service(request)
    cells = service.points_for_user(user.id, user.role, category, week)
    employees = request.app.state.employees
    opened = {(info["base"], info["point"]): info for info in service.open_points(week)}
    for cell in cells:
        author_id = cell.get("author_id")
        author = employees.get_by_id(author_id) if author_id is not None else None
        cell["author_name"] = author.full_name if author else None
        info = opened.get((cell["base"], cell["point"]))
        opener = employees.get_by_id(info["opened_by"]) if info else None
        cell["opened"] = bool(info)
        cell["opened_by_name"] = opener.full_name if opener else None
    return {"points": cells, "category": category, "week": week}


# ── заявки ──────────────────────────────────────────────────────────

@router.get("/api/request")
def get_request(request: Request):
    """Заявка точки раздела за неделю (nurse+): 404, если её нет.

    Состав виден всем, кому доступен раздел, — включая чужой черновик: по нему
    видно, что точка занята (ADR-0038). Право правки отдаётся отдельным полем
    `can_edit`, чтобы интерфейс не повторял правила сервиса.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    params = request.query_params
    base = params.get("base") or ""
    point = params.get("point") or ""
    category = _valid_category(params.get("category"))
    if not base or not point:
        raise HTTPException(status_code=400, detail="Параметры base и point обязательны")
    week = params.get("week") or period.week_start()
    service = _service(request)
    result = service.get_for_user(user.id, user.role, base, point, category, week)
    if result is None:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    result["can_edit"] = service.can_edit(
        user.id, user.role, base, point, category, week
    )
    return result


@router.post("/api/request")
async def save_request(request: Request):
    """Создать или отредактировать заявку раздела (nurse+): снимки unit/grp из каталога.

    Тело: {base, point, category, week?, lines: [{item, qty}], status?}. Ответ —
    {"request": {...}} с полной заявкой (строки со снимками unit/grp).
    NeedsForbidden → 403, NeedsClosed → 409, ValueError → 400.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    body = await request.json()
    base = str(body.get("base") or "")
    point = str(body.get("point") or "")
    if not base or not point:
        return JSONResponse({"error": "base и point обязательны"}, status_code=400)
    category = _valid_category(body.get("category"))
    week = body.get("week") or period.week_start()
    lines = body.get("lines") or []
    status = body.get("status") or statuses.DRAFT
    try:
        saved = _service(request).save(
            user.id, user.role, base, point, category, week, lines, status=status
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except NeedsClosed as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"request": saved}


@router.post("/api/request/mixed")
async def save_request_mixed(request: Request):
    """Сохранить заявку точки из общей формы: строки делятся по разделам.

    Форма у сестры одна (ADR-0037), а разделы остались прежними, поэтому
    сервер раскладывает строки по группе препарата и сохраняет обе части.
    Тело: {base, point, week?, lines: [{item, qty}]}. Ответ —
    {"requests": {solutions: заявка|null, medicaments: заявка|null}}.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    body = await request.json()
    base = str(body.get("base") or "")
    point = str(body.get("point") or "")
    if not base or not point:
        return JSONResponse({"error": "base и point обязательны"}, status_code=400)
    week = body.get("week") or period.week_start()
    lines = body.get("lines") or []
    try:
        saved = _service(request).save_mixed(
            user.id, user.role, base, point, week, lines
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except NeedsClosed as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"requests": saved}


@router.post("/api/request/mixed/submit")
async def submit_request_mixed(request: Request):
    """Сохранить и отправить оба раздела общей формы (ADR-0037).

    Ответ — {"requests": {...}, "warnings": [...]}; предупреждения о строках с
    нулевым количеством помечены разделом.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    body = await request.json()
    base = str(body.get("base") or "")
    point = str(body.get("point") or "")
    if not base or not point:
        return JSONResponse({"error": "base и point обязательны"}, status_code=400)
    week = body.get("week") or period.week_start()
    lines = body.get("lines") or []
    try:
        result = _service(request).submit_mixed(
            user.id, user.role, base, point, week, lines
        )
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except NeedsClosed as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return result


@router.post("/api/request/submit")
async def submit_request(request: Request):
    """Отправить заявку раздела (nurse+): статус 'sent' + предупреждения о нулевых строках.

    Ответ — {"request": {...}, "warnings": [...]}. NeedsForbidden → 403,
    NeedsClosed → 409, ValueError → 400.
    """
    user = _api_user(request)
    _require_not_doctor(user)
    body = await request.json()
    base = str(body.get("base") or "")
    point = str(body.get("point") or "")
    if not base or not point:
        return JSONResponse({"error": "base и point обязательны"}, status_code=400)
    category = _valid_category(body.get("category"))
    week = body.get("week") or period.week_start()
    try:
        result = _service(request).submit(user.id, user.role, base, point, category, week)
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except NeedsClosed as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return result


# ── доска старшей и закрытие недель ─────────────────────────────────

@router.get("/api/board")
def board(request: Request):
    """Доска старшей: все точки обеих баз по разделам со статусом, автором и закрытием.

    Только head_nurse/head. К ячейкам service.board добавлены author_name
    (ФИО автора заявки из employees или None) и is_closed (закрыт ли
    раздел базы: (base, category)).
    """
    user = _api_user(request)
    _require_full(user)
    week = request.query_params.get("week") or period.week_start()
    service = _service(request)
    cells = service.board(week)
    employees = request.app.state.employees
    for cell in cells:
        author_id = cell["author_id"]
        author = employees.get_by_id(author_id) if author_id is not None else None
        cell["author_name"] = author.full_name if author else None
        cell["is_closed"] = service.is_closed(cell["base"], cell["category"], week)
    return {"board": cells, "week": week}


@router.post("/api/close")
async def close_week(request: Request):
    """Закрыть неделю для базы и раздела (только head_nurse/head): 200 или 403."""
    user = _api_user(request)
    _require_full(user)
    body = await request.json()
    base = str(body.get("base") or "")
    if not base:
        return JSONResponse({"error": "base обязателен"}, status_code=400)
    category = _valid_category(body.get("category"))
    week = body.get("week") or period.week_start()
    try:
        result = _service(request).close(user.id, user.role, base, category, week)
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    return result


@router.post("/api/reopen")
async def reopen_week(request: Request):
    """Переоткрыть неделю для базы и раздела (только head_nurse/head): 200 или 403."""
    user = _api_user(request)
    _require_full(user)
    body = await request.json()
    base = str(body.get("base") or "")
    if not base:
        return JSONResponse({"error": "base обязателен"}, status_code=400)
    category = _valid_category(body.get("category"))
    week = body.get("week") or period.week_start()
    try:
        result = _service(request).reopen(user.id, user.role, base, category, week)
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    return result


@router.post("/api/open-point")
async def open_point(request: Request):
    """Открыть точку для дополнения другой сестрой (только head_nurse/head).

    Тело: {base, point, week?}. Точка открывается целиком (оба раздела, ADR-0038).
    Отметка снимается сама, когда сестра нажмёт «Сохранить» или «Отправить».
    """
    user = _api_user(request)
    _require_full(user)
    body = await request.json()
    base = str(body.get("base") or "")
    point = str(body.get("point") or "")
    if not base or not point:
        return JSONResponse({"error": "base и point обязательны"}, status_code=400)
    week = body.get("week") or period.week_start()
    try:
        result = _service(request).open_point(user.id, user.role, base, point, week)
    except NeedsForbidden as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return result


# ── редактор каталога: страница (ADR-0040) ──────────────────────────

#: Порядок групп в редакторе и в отчёте: как их называет отделение.
CATALOG_GROUP_ORDER = (
    "Неспецифика",
    "Остродефицитные",
    "Медикаменты",
    "Антибиотики",
    "Растворы",
    SAFE_GROUP,
)


def _catalog_groups_for_page(catalog_obj) -> list[dict]:
    """Группы каталога в порядке отделения, с позициями «название — единица»."""
    groups = catalog_obj.groups()
    # Шесть групп отделения показываются всегда, даже пустые: иначе первую
    # позицию в «Сейф» или «Антибиотики» некуда вписать.
    order = list(CATALOG_GROUP_ORDER) + [
        name for name in groups if name not in CATALOG_GROUP_ORDER
    ]
    return [
        {
            "name": name,
            "is_safe": name == SAFE_GROUP,
            "positions": [
                {"name": item, "unit": unit}
                for item, unit in (groups.get(name) or {}).items()
            ],
        }
        for name in order
    ]


@router.get("/catalog", response_class=HTMLResponse)
def catalog_page(request: Request):
    """Редактор препаратов и растворов (needs.catalog: старшая и заведующий)."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    access.ensure(user, access.NEEDS_CATALOG)
    service = _service(request)
    audit = [
        {
            "at_label": row["at"][:16].replace("T", " "),
            "who": row["who"],
            "text": (
                f'{row["action"]} · {row["entity"]} «{row["entity_key"]}»'
                + (f" — {row['details']}" if row["details"] else "")
            ),
        }
        for row in service.catalog_audit(user.role, limit=20)
    ]
    return TEMPLATES.TemplateResponse(
        request,
        "catalog.html",
        {
            "user": user,
            "groups": _catalog_groups_for_page(_container(request).catalog),
            "audit": audit,
            "flash": request.session.pop("flash", None),
        },
    )


@router.post("/catalog/item")
async def catalog_item_form(request: Request):
    """Добавить или изменить позицию (форма редактора): 303 назад в редактор.

    Переименование — это новая позиция плюс удаление старой: в отправленных
    заявках остаются снимки прежнего названия, поэтому история не ломается.
    """
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    access.ensure(user, access.NEEDS_CATALOG)
    form = await request.form()
    group = str(form.get("group") or "").strip()
    name = str(form.get("name") or "").strip()
    unit = str(form.get("unit") or "").strip()
    old_name = str(form.get("old_name") or "").strip()
    service = _service(request)
    try:
        service.catalog_upsert(user.id, user.role, group, name, unit)
        if old_name and old_name != name:
            service.catalog_delete_item(user.id, user.role, group, old_name)
        request.session["flash"] = f"Сохранено: {name}" + (f", {unit}" if unit else "")
    except (NeedsForbidden, ValueError) as exc:
        request.session["flash"] = f"Не сохранено: {exc}"
    return RedirectResponse("/needs/catalog", status_code=303)


@router.post("/catalog/item/delete")
async def catalog_item_delete_form(request: Request):
    """Убрать позицию из каталога (форма редактора): 303 назад в редактор."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    access.ensure(user, access.NEEDS_CATALOG)
    form = await request.form()
    group = str(form.get("group") or "").strip()
    name = str(form.get("name") or "").strip()
    service = _service(request)
    try:
        service.catalog_delete_item(user.id, user.role, group, name)
        request.session["flash"] = f"Удалено: {name}"
    except (NeedsForbidden, ValueError) as exc:
        request.session["flash"] = f"Не удалено: {exc}"
    return RedirectResponse("/needs/catalog", status_code=303)


# ── отчёт-форма для аптеки ──────────────────────────────────────────

def _report_agg(request: Request) -> tuple[dict, str]:
    """Агрегат отчёта по базе и разделу за неделю (только отправленные заявки)."""
    base = request.query_params.get("base") or ""
    if not base:
        raise HTTPException(status_code=400, detail="Параметр base обязателен")
    category = _valid_category(request.query_params.get("category"))
    week = request.query_params.get("week") or period.week_start()
    container = _container(request)
    requests = container.store.list_requests(base, category, week)
    return aggregate_requests(requests, base, category, week, container.catalog), category


@router.get("/report", response_class=HTMLResponse)
def report_page(request: Request):
    """Отчёт-форма для аптеки по базе и разделу за неделю: HTML (head_nurse/head)."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    _require_full(user)
    agg, category = _report_agg(request)
    return TEMPLATES.TemplateResponse(
        request,
        "report.html",
        {
            "user": user,
            "flash": None,
            "agg": agg,
            "report": html_table(agg),
            "category": category,
            "category_label": CATEGORY_LABELS[category],
        },
    )


@router.get("/report.xlsx")
def report_xlsx(request: Request):
    """Отчёт-форма для аптеки: .xlsx раздела для скачивания (head_nurse/head)."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    _require_full(user)
    agg, category = _report_agg(request)
    label = CATEGORY_LABELS[category]
    filename = f"потребности-{label}-{agg['base']}-{agg['week_start']}.xlsx"
    return web.xlsx_response(build_xlsx(agg), filename)


# ── аналитика ───────────────────────────────────────────────────────

def _analytics_params(request: Request) -> tuple[str, str, str | None, str | None, str | None, str | None]:
    """Параметры аналитики: from/to обязательны, base/point/group/section — опциональны."""
    params = request.query_params
    from_week = params.get("from") or ""
    to_week = params.get("to") or ""
    if not from_week or not to_week:
        raise HTTPException(status_code=400, detail="Параметры from и to обязательны")
    section = params.get("section") or None
    if section is not None and section not in (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS):
        raise HTTPException(
            status_code=400,
            detail="Параметр section должен быть 'solutions' или 'medicaments'",
        )
    return (
        from_week,
        to_week,
        params.get("base") or None,
        params.get("point") or None,
        params.get("group") or None,
        section,
    )


@router.get("/analytics", response_class=HTMLResponse)
def analytics_page(request: Request):
    """Страница аналитики по истории заявок."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    _require_full(user)
    return TEMPLATES.TemplateResponse(
        request, "analytics.html", {"user": user, "flash": None}
    )


@router.get("/api/analytics")
def analytics(request: Request):
    """Свод заявок за период недель (только head_nurse/head): solutions/groups."""
    user = _api_user(request)
    _require_full(user)
    from_week, to_week, base, point, group, section = _analytics_params(request)
    container = _container(request)
    requests = container.store.list_range(from_week, to_week, base, point)
    return summarize(
        requests, container.catalog, from_week, to_week, base, group, section
    )


@router.get("/api/analytics.xlsx")
def analytics_xlsx(request: Request):
    """Экспорт свода за период в .xlsx (только head_nurse/head)."""
    user = access.current_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    _require_full(user)
    from_week, to_week, base, point, group, section = _analytics_params(request)
    container = _container(request)
    requests = container.store.list_range(from_week, to_week, base, point)
    summary = summarize(
        requests, container.catalog, from_week, to_week, base, group, section
    )
    filename = f"потребности-аналитика-{from_week}-{to_week}.xlsx"
    return web.xlsx_response(build_xlsx(summary), filename)
