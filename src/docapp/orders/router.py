"""HTTP-адаптер «Приказов»: страница, поиск, темы, паспорт и ответ."""

from __future__ import annotations

from pathlib import Path
import re
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from docapp.core import access, web
from docapp.core.registry import container_of
from docapp.domain.employee import Employee
from docapp.orders.analytics import month_bounds, month_key
from docapp.orders.container import OrdersContainer
from docapp.orders.service import OrdersAnswerError, OrdersService
from docapp.wiki.markdown import render_html

TEMPLATES = web.templates(Path(__file__).parent / "templates")

router = APIRouter(prefix="/orders")
_ANCHOR_RE = re.compile(r"</?a\b[^>]*>", re.IGNORECASE)


def _service(request: Request) -> OrdersService:
    return container_of(request, "orders", OrdersContainer).service


def _page_user(request: Request) -> Employee | None:
    """Пользователь страницы: нет сессии — redirect, нет права — 403."""
    user = access.current_user(request)
    if user is not None:
        access.ensure(
            user,
            access.ORDERS_READ,
            message="Раздел «Приказы» доступен заведующему и редактору",
        )
    return user


def _api_user(request: Request) -> Employee:
    user = access.api_user(request)
    access.ensure(
        user,
        access.ORDERS_READ,
        message="Раздел «Приказы» доступен заведующему и редактору",
    )
    return user


def _curator(request: Request) -> Employee:
    """История, комментарии и статистика — только orders.curate."""
    user = access.api_user(request)
    access.ensure(
        user,
        access.ORDERS_CURATE,
        message="История, комментарии и статистика доступны заведующему и редактору",
    )
    return user


@router.get("", response_class=HTMLResponse)
def orders_page(request: Request):
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    can_curate = access.has(user, access.ORDERS_CURATE)
    return TEMPLATES.TemplateResponse(
        request,
        "orders.html",
        {
            "user": user,
            "meta": service.meta(),
            "is_head": access.has(user, access.ORDERS_MANAGE),
            "can_curate": can_curate,
            "staff": service.staff() if can_curate else [],
            "current_month": datetime.now().strftime("%Y-%m"),
        },
    )


@router.get("/api/meta")
def orders_meta(request: Request):
    _api_user(request)
    return _service(request).meta()


@router.get("/api/topics")
def orders_topics(request: Request):
    _api_user(request)
    return {"topics": _service(request).topics()}


@router.get("/api/search")
def orders_search(
    request: Request,
    q: str = "",
    year: int | None = None,
    number: str = "",
    topic: str = "",
    only_active: bool = False,
    limit: int = 10,
):
    _api_user(request)
    items = _service(request).search(
        q,
        year=year,
        number=number,
        topic=topic or None,
        only_active=only_active,
        limit=limit,
    )
    return {"query": q, "items": items}


@router.post("/ask")
async def orders_ask(request: Request):
    user = _api_user(request)
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный JSON") from exc
    question = str(body.get("question") or "").strip() if isinstance(body, dict) else ""
    if not question:
        raise HTTPException(status_code=400, detail="Пустой вопрос")
    if len(question) > 2000:
        raise HTTPException(status_code=400, detail="Вопрос длиннее 2000 символов")
    try:
        return await _service(request).ask(question, employee_id=user.id)
    except OrdersAnswerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ── история, комментарии, статистика (ADR-0047) ─────────────────────


@router.get("/api/history")
def orders_history(
    request: Request,
    date_from: str = "",
    date_to: str = "",
    month: str = "",
    employee_id: int | None = None,
    has_comments: bool = False,
    mark: str = "",
    limit: int = 50,
    offset: int = 0,
):
    """История ответов с фильтрами; по умолчанию последние 50."""
    _curator(request)
    params = request.query_params
    # Синонимы параметров: интерфейс шлёт date_from/date_to, но ссылка может
    # прийти и с from/to или from_date/to_date.
    date_from = date_from or params.get("from") or params.get("from_date") or ""
    date_to = date_to or params.get("to") or params.get("to_date") or ""
    if not has_comments:
        has_comments = params.get("comments_only", "").lower() in {
            "1",
            "true",
            "on",
            "yes",
        }
    if employee_id is None and params.get("employee"):
        try:
            employee_id = int(str(params.get("employee")))
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Сотрудник указан неверно"
            ) from exc
    if month:
        try:
            key = month_key(month)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        date_from, date_to, _ = month_bounds(key)
    try:
        return _service(request).history(
            date_from=date_from or None,
            date_to=date_to or None,
            employee_id=employee_id,
            has_comments=has_comments,
            mark=mark or None,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/history/{answer_id}")
def orders_history_answer(request: Request, answer_id: int):
    """Один ответ с комментариями."""
    _curator(request)
    item = _service(request).answer(answer_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Ответ не найден")
    return item


@router.post("/api/history/{answer_id}/comments")
@router.post("/api/answers/{answer_id}/comments")
async def orders_add_comment(request: Request, answer_id: int):
    """Добавить комментарий редактора к сохранённому ответу."""
    user = _curator(request)
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Некорректный JSON")
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Текст комментария обязателен")
    try:
        comment = _service(request).add_comment(
            answer_id, int(user.id or 0), text, body.get("mark") or None
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Ответ не найден") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "comment": comment,
        "item": _service(request).answer(answer_id),
    }


@router.get("/api/stats")
@router.get("/api/statistics")
def orders_stats(request: Request, month: str = ""):
    """Статистика за месяц (по умолчанию текущий)."""
    _curator(request)
    try:
        return _service(request).statistics(month or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/reload")
def orders_reload(request: Request):
    user = _api_user(request)
    access.ensure(
        user,
        access.ORDERS_MANAGE,
        message="Обновлять базу приказов может только заведующий",
    )
    return {"ok": True, **_service(request).reload()}


@router.get("/passport/{slug}", response_class=HTMLResponse)
def orders_passport(request: Request, slug: str):
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    order = service.order(slug)
    if order is None:
        raise HTTPException(status_code=404, detail="Приказ не найден")
    body = service.passport_body(slug) or ""
    # render_html экранирует HTML, но пропускает любую схему в href. Ссылки в
    # паспорте не нужны: убираем теги <a>, оставляя экранированный текст.
    body_html = _ANCHOR_RE.sub("", render_html(body))
    return TEMPLATES.TemplateResponse(
        request,
        "passport.html",
        {
            "user": user,
            "order": order,
            "body_html": body_html,
            "has_pdf": service.pdf_path(slug) is not None,
        },
    )


@router.get("/pdf/{slug}")
def orders_pdf(request: Request, slug: str):
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    path = _service(request).pdf_path(slug)
    if path is None:
        raise HTTPException(status_code=404, detail="PDF не включён в корпус")
    return FileResponse(path, media_type="application/pdf")
