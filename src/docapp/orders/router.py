"""HTTP-адаптер «Приказов»: страница, поиск, темы, паспорт и ответ."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from docapp.core import access, web
from docapp.core.registry import container_of
from docapp.domain.employee import Employee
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
            message="Раздел «Приказы» доступен врачу, редактору и заведующему",
        )
    return user


def _api_user(request: Request) -> Employee:
    user = access.api_user(request)
    access.ensure(
        user,
        access.ORDERS_READ,
        message="Раздел «Приказы» доступен врачу, редактору и заведующему",
    )
    return user


@router.get("", response_class=HTMLResponse)
def orders_page(request: Request):
    user = _page_user(request)
    if user is None:
        return RedirectResponse("/login", status_code=303)
    service = _service(request)
    return TEMPLATES.TemplateResponse(
        request,
        "orders.html",
        {
            "user": user,
            "meta": service.meta(),
            "is_head": access.has(user.role, access.ORDERS_MANAGE),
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
    _api_user(request)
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
        return await _service(request).ask(question)
    except OrdersAnswerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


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
