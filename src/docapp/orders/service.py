"""Сервис «Приказов»: загрузка корпуса, поиск, проверка цитат и ответ LLM."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import yaml

from docapp.orders.config import OrdersConfig
from docapp.orders.analytics import month_bounds, month_key, summarize
from docapp.orders.models import Order, Page, SearchDoc, Topic
from docapp.orders.search import BM25Index, search_tokens
from docapp.orders.store import OrdersStore
from docapp.orders.verify import parse_reference, verify_citations

logger = logging.getLogger(__name__)

_SECTION_RE = re.compile(r"(?m)^##\s+(.+?)\s*$")
_PAGE_RE = re.compile(r"(?m)^##\s+Стр\.\s+(\d+)\b.*$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")

ANSWER_PROMPT = """Ты — консультант отделения анестезиологии-реанимации по приказам больницы.

Ниже — фрагменты из базы (карточки тем и паспорта приказов). Ответь на вопрос ТОЛЬКО по этим фрагментам.

Верни СТРОГО JSON без обёртки:
{
  "в_корпусе": true,
  "ответ": "2-5 предложений по существу, с номерами приказов и датами",
  "пункты": [
    {"утверждение": "короткий тезис", "цитата": "дословный фрагмент из фрагментов ниже",
     "приказ": "N от DD.MM.YYYY", "страница": 3}
  ]
}

Правила:
- Если во фрагментах есть ответ на вопрос хотя бы по существу (пусть неполный) — «в_корпусе» true и приведи подтверждённые пункты. Не требуй, чтобы фрагменты отвечали на каждую часть вопроса.
- Если есть только общие слова или перечень тем без ответа по существу — верни {"в_корпусе": false, "ответ": "В корпусе ответа нет.", "пункты": []}. Не додумывай и не используй внешние знания.
- Каждый тезис обязан иметь дословную цитату. Цитата — только строка из блока «> …» (в паспортах и карточках тем это проверенная цитата). Абзац «Короткого ответа» или название темы — не цитата.
- В паспортах рядом с цитатой стоит только «— стр. N», а номер и дата — в заголовке фрагмента `[паспорт № N от DD.MM.YYYY]`; в карточках тем — строка «— N от DD.MM.YYYY, стр. K». В поле «приказ» всегда указывай номер и дату приказа, а не название темы.
- Не цитируй ячейки таблиц и заголовки разделов: они не считаются цитатой. Но значения из таблицы используй в «ответ» и в «утверждение», а цитатой бери дословную норму из блока «> …» рядом с ней.
- Если «в_корпусе» true, то «пункты» не могут быть пустыми: минимум один тезис с дословной цитатой и ссылкой на приказ и страницу.
- Если есть отменённый приказ и действующий — опирайся на действующий.
- Числа (дозы, объёмы, сроки, пороги) приводи только из фрагментов.
"""


class OrdersAnswerError(RuntimeError):
    """Ответ LLM не получен или не соответствует JSON-контракту."""


class AnswerLLM(Protocol):
    """Минимум, который сервису нужен от LLM-клиента (удобно подменять)."""

    last_usage: dict[str, int] | None
    last_raw_usage: dict[str, Any] | None

    async def complete_chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        reasoning_enabled: bool | None = None,
        timeout: float = 120.0,
        provider: str | None = None,
    ) -> str: ...


@dataclass
class Snapshot:
    """Одно поколение индекса: при reload заменяется целиком."""

    root: Path
    available: bool
    orders: dict[str, Order]
    topics: dict[str, Topic]
    docs: tuple[SearchDoc, ...]
    card_texts: dict[str, str]
    loaded_at: str
    errors: tuple[str, ...]
    card_index: BM25Index
    warnings: tuple[str, ...] = ()
    pages: dict[str, tuple[Page, ...]] = field(default_factory=dict)
    page_index: BM25Index | None = None
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)


def _frontmatter(text: str) -> tuple[dict, str]:
    """Отделить YAML front matter; без него весь файл — тело."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            try:
                data = yaml.safe_load("\n".join(lines[1:index])) or {}
            except yaml.YAMLError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            return data, "\n".join(lines[index + 1 :]).strip()
    return {}, text


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "да", "yes"}


def _text(value: object) -> str:
    return str(value or "").strip()


def _references(value: object) -> tuple[str, ...]:
    """Список ссылок из паспорта: только строки, без догадок о структуре."""
    if isinstance(value, list):
        return tuple(_text(item) for item in value if _text(item))
    if isinstance(value, str) and value.strip():
        return (value.strip(),)
    return ()


def _first_heading(body: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _markdown_sections(body: str) -> list[tuple[str, str]]:
    """Разделы по заголовкам `## `; преамбулу в поиск не включаем."""
    matches = list(_SECTION_RE.finditer(body))
    if not matches:
        text = body.strip()
        return [("", text)] if text else []
    sections: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        sections.append((match.group(1).strip(), body[match.end() : end].strip()))
    return sections


def _parse_pages(text: str) -> tuple[Page, ...]:
    """Разобрать `## Стр. N`; при отсутствии маркеров — одна страница."""
    matches = list(_PAGE_RE.finditer(text))
    if not matches:
        _, body = _frontmatter(text)
        return (Page(1, body),) if body.strip() else ()
    pages: list[Page] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        pages.append(Page(int(match.group(1)), text[match.end() : end].strip()))
    return tuple(pages)


def _under(root: Path, relative: str) -> Path | None:
    """Путь из метаданных не должен выходить за каталог корпуса."""
    if not relative:
        return None
    root_resolved = root.resolve()
    candidate = (root_resolved / relative).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    return candidate


def load_snapshot(root: Path) -> Snapshot:
    """Прочитать decisions/passports/topics и собрать индекс карточек."""
    loaded_at = datetime.now().isoformat(timespec="seconds")
    empty = Snapshot(
        root=root,
        available=False,
        orders={},
        topics={},
        docs=(),
        card_texts={},
        loaded_at=loaded_at,
        errors=(),
        card_index=BM25Index(()),
    )
    if not root.is_dir():
        empty.errors = ("Корпус приказов не найден",)
        return empty

    decisions_file = root / "decisions" / "decisions.json"
    try:
        decisions = json.loads(decisions_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        empty.errors = ("Не найден decisions/decisions.json",)
        return empty
    except (OSError, ValueError) as exc:
        empty.errors = (f"Не удалось прочитать decisions.json: {exc}",)
        return empty
    if not isinstance(decisions, dict):
        empty.errors = ("decisions.json должен быть объектом",)
        return empty

    errors: list[str] = []
    orders: dict[str, Order] = {}
    topics: dict[str, Topic] = {}
    docs: list[SearchDoc] = []
    card_parts: dict[str, list[str]] = {}
    cancellation_refs: dict[str, tuple[str, ...]] = {}
    cancelled_by_claims: dict[str, tuple[str, ...]] = {}

    for slug, decision in sorted(decisions.items()):
        if not isinstance(decision, dict) or decision.get("решение") != "вкл":
            continue
        if not isinstance(slug, str) or not _SLUG_RE.fullmatch(slug):
            errors.append("Некорректный идентификатор приказа в decisions.json")
            continue
        passport_file = _under(root, f"passports/{slug}.md")
        if passport_file is None:
            errors.append(f"Некорректный путь паспорта {slug}")
            continue
        try:
            raw = passport_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            errors.append(f"Нет паспорта {slug}")
            continue
        meta, body = _frontmatter(raw)
        json_meta: dict = {}
        json_data: dict = {}
        json_file = passport_file.with_suffix(".json")
        if json_file.exists():
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    if isinstance(data.get("meta"), dict):
                        json_meta = data["meta"]
                    if isinstance(data.get("data"), dict):
                        json_data = data["data"]
            except (OSError, UnicodeError, ValueError):
                errors.append(f"Не читается JSON паспорта {slug}")
        cancellation_refs[slug] = _references(json_data.get("отменяет"))
        cancelled_by_claims[slug] = _references(json_data.get("отменён_чем"))
        combined = {**json_meta, **meta}
        number = _text(combined.get("номер")) or slug.split("-", 1)[-1]
        order_date = _text(combined.get("дата"))
        md_path = _text(combined.get("источник") or combined.get("md"))
        pdf_path = _text(combined.get("pdf"))
        note = _text(decision.get("примечание"))
        cancelled = "отменен" in note.casefold().replace("ё", "е")
        order = Order(
            slug=slug,
            number=number,
            date=order_date,
            title=_text(combined.get("тема")),
            md_path=md_path,
            pdf_path=pdf_path,
            cancelled=cancelled,
            cancelled_note=note if cancelled else "",
            cancellation_source="decisions" if cancelled else "",
            dsp=_truthy(combined.get("дсп")),
            passport_body=body,
        )
        orders[slug] = order
        card_parts[slug] = [raw]
        for section, text in _markdown_sections(body):
            docs.append(
                SearchDoc(
                    kind="passport",
                    owner_slug=slug,
                    title=order.label,
                    section=section,
                    body=text,
                    order_slugs=(slug,),
                )
            )

    # Отмена может быть не отмечена в decisions.json, но прямо следовать из
    # паспорта включённого приказа: поле data.отменяет. Сопоставляем только по
    # номеру и дате (или однозначному номеру); неоднозначное не угадываем.
    warnings: list[str] = []
    by_number: dict[str, list[Order]] = {}
    for order in orders.values():
        by_number.setdefault(order.number, []).append(order)
    linked_targets: dict[str, set[str]] = {}
    for source_slug, refs in cancellation_refs.items():
        source = orders.get(source_slug)
        if source is None:
            continue
        for reference in refs:
            parsed = parse_reference(reference)
            if parsed is None:
                warnings.append(
                    f"Не разобрана ссылка отмены: {source.label} → {reference}"
                )
                continue
            candidates = [
                order
                for order in by_number.get(parsed["number"], [])
                if order.slug != source.slug
            ]
            if parsed["date"]:
                candidates = [
                    order for order in candidates if order.date == parsed["date"]
                ]
            elif parsed["year"]:
                candidates = [
                    order for order in candidates if order.year == parsed["year"]
                ]
            if not candidates:
                continue
            if len(candidates) > 1 and not parsed["date"]:
                warnings.append(
                    f"Неоднозначная ссылка отмены: {source.label} → {reference}"
                )
                continue
            for target in candidates:
                linked_targets.setdefault(target.slug, set()).add(source.slug)

    for target_slug, source_slugs in linked_targets.items():
        target = orders[target_slug]
        labels = tuple(sorted(orders[slug].label for slug in source_slugs))
        cancelling = "; ".join(labels)
        if target.cancelled:
            orders[target_slug] = replace(
                target,
                cancelled_by=tuple(dict.fromkeys((*target.cancelled_by, *labels))),
            )
        else:
            orders[target_slug] = replace(
                target,
                cancelled=True,
                cancelled_note=(
                    f"Отменён приказом {cancelling} — по паспорту отменяющего приказа"
                ),
                cancelled_by=labels,
                cancellation_source="passport",
            )

    # Явное поле паспорта «отменён_чем» тоже считается доказательством отмены.
    for slug, refs in cancelled_by_claims.items():
        order = orders.get(slug)
        if order is None or not refs or order.cancelled:
            continue
        orders[slug] = replace(
            order,
            cancelled=True,
            cancelled_note="Отменён: " + "; ".join(refs) + " — по паспорту приказа",
            cancelled_by=refs,
            cancellation_source="passport",
        )

    topics_dir = root / "topics"
    for path in sorted(topics_dir.glob("*.md")) if topics_dir.is_dir() else []:
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            errors.append(f"Не читается карточка темы {path.name}")
            continue
        meta, body = _frontmatter(raw)
        title = _text(meta.get("тема")) or _first_heading(body) or path.stem
        status = _text(meta.get("статус"))
        raw_orders = meta.get("приказы")
        if isinstance(raw_orders, list):
            order_slugs = tuple(_text(value) for value in raw_orders if _text(value))
        elif isinstance(raw_orders, str):
            order_slugs = tuple(re.findall(r"\d{4}-\d+(?:-\w+)?", raw_orders))
        else:
            order_slugs = ()
        topic = Topic(
            slug=path.stem,
            title=title,
            status=status,
            order_slugs=order_slugs,
            body=body,
        )
        topics[topic.slug] = topic
        for order_slug in order_slugs:
            order = orders.get(order_slug)
            if order is not None and not order.cancelled:
                card_parts.setdefault(order_slug, []).append(raw)
        for section, text in _markdown_sections(body):
            docs.append(
                SearchDoc(
                    kind="topic",
                    owner_slug=topic.slug,
                    title=topic.title,
                    section=section,
                    body=text,
                    order_slugs=order_slugs,
                    topic_slug=topic.slug,
                    status=status,
                )
            )

    return Snapshot(
        root=root,
        available=True,
        orders=orders,
        topics=topics,
        docs=tuple(docs),
        card_texts={
            slug: "\n\n".join(parts) for slug, parts in card_parts.items()
        },
        loaded_at=loaded_at,
        errors=tuple(errors),
        warnings=tuple(warnings),
        card_index=BM25Index(docs),
    )


def _parse_json_answer(content: str) -> dict:
    """Достать JSON из ответа модели, отбросив обёртку/служебные символы."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", str(content or ""))
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    start, end = stripped.find("{"), stripped.rfind("}")
    if start < 0 or end <= start:
        raise OrdersAnswerError("Модель вернула ответ не в JSON")
    try:
        data = json.loads(stripped[start : end + 1])
    except ValueError as exc:
        raise OrdersAnswerError("Не удалось разобрать JSON ответа модели") from exc
    if not isinstance(data, dict):
        raise OrdersAnswerError("Модель вернула JSON не объектом")
    return data


def _excerpt(text: str, query: str, limit: int) -> str:
    """Вырезать из длинного раздела абзацы, ближайшие к словам вопроса.

    Разделы «Нормы» бывают длиннее лимита: нужный абзац может стоять в конце.
    Режем по абзацам, считаем пересечение с токенами вопроса и добираем соседей,
    чтобы рядом с тезисом остались его цитата и ссылка на страницу.
    """
    if len(text) <= limit:
        return text
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    query_words = set(search_tokens(query))
    if not query_words or len(blocks) <= 1:
        return text[:limit]
    scored = []
    for index, block in enumerate(blocks):
        overlap = len(query_words & set(search_tokens(block)))
        if overlap:
            scored.append((overlap, index))
    if not scored:
        return text[:limit]
    priority: list[int] = []
    seen: set[int] = set()
    for _overlap, index in sorted(scored, key=lambda pair: (-pair[0], pair[1])):
        for neighbour in (index, index + 1, index - 1):
            if 0 <= neighbour < len(blocks) and neighbour not in seen:
                seen.add(neighbour)
                priority.append(neighbour)
    chosen: list[int] = []
    used = 0
    for index in priority:
        block = blocks[index]
        extra = len(block) + (2 if chosen else 0)
        if used + extra <= limit:
            chosen.append(index)
            used += extra
    if not chosen:
        return text[:limit]
    return "\n\n".join(blocks[index] for index in sorted(chosen))


class OrdersService:
    """Владеет индексом в памяти и обращается к LLM только по найденным фрагментам."""

    def __init__(
        self,
        config: OrdersConfig,
        llm: AnswerLLM | None = None,
        store: OrdersStore | None = None,
        employees: Any | None = None,
    ) -> None:
        self._config = config
        self._llm = llm
        # Журнал ответов и комментариев (ADR-0047). В приложении всегда есть;
        # в модульных тестах поиска его можно не подключать.
        self._store = store
        # Справочник сотрудников для имён в истории и статистике (people).
        self._employees = employees
        self._lock = threading.RLock()
        # Один LLM-клиент хранит usage в атрибутах; ответы «Приказов»
        # сериализуем, чтобы два параллельных вопроса не перепутали стоимость.
        self._answer_lock = asyncio.Lock()
        self._snapshot = load_snapshot(config.corpus_dir)

    def reload(self) -> dict:
        """Перечитать файлы и атомарно заменить индекс."""
        snapshot = load_snapshot(self._config.corpus_dir)
        with self._lock:
            self._snapshot = snapshot
        return self.stats()

    def stats(self) -> dict:
        snapshot = self._snapshot
        orders = list(snapshot.orders.values())
        errors = list(snapshot.errors)
        return {
            "available": snapshot.available,
            "orders": len(orders),
            "active": sum(not order.cancelled for order in orders),
            "cancelled": sum(order.cancelled for order in orders),
            "cancelled_by_links": sum(
                order.cancellation_source == "passport" for order in orders
            ),
            "topics": len(snapshot.topics),
            "sections": len(snapshot.docs),
            "loaded_at": snapshot.loaded_at,
            "errors": errors,
            "warnings": list(snapshot.warnings),
            "error": errors[0] if errors else "",
        }

    def meta(self) -> dict:
        snapshot = self._snapshot
        years = sorted(
            {order.year for order in snapshot.orders.values() if order.year}
        )
        return {
            "stats": self.stats(),
            "years": years,
            "cancellations": [
                {
                    "slug": order.slug,
                    "label": order.label,
                    "note": order.cancelled_note,
                    "source": order.cancellation_source,
                }
                for order in sorted(
                    snapshot.orders.values(), key=lambda item: item.slug
                )
                if order.cancelled
            ],
            "topics": [
                {
                    "slug": topic.slug,
                    "title": topic.title,
                    "status": topic.status,
                    "orders": len(topic.order_slugs),
                }
                for topic in sorted(snapshot.topics.values(), key=lambda row: row.slug)
            ],
        }

    def order(self, slug: str) -> Order | None:
        return self._snapshot.orders.get(slug)

    def topics(self) -> list[dict]:
        snapshot = self._snapshot
        result: list[dict] = []
        for topic in sorted(snapshot.topics.values(), key=lambda row: row.slug):
            orders = []
            for slug in topic.order_slugs:
                order = snapshot.orders.get(slug)
                orders.append(
                    {
                        "slug": slug,
                        "label": order.label if order else slug,
                        "cancelled": order.cancelled if order else False,
                    }
                )
            result.append(
                {
                    "slug": topic.slug,
                    "title": topic.title,
                    "status": topic.status,
                    "orders": orders,
                    "sections": [
                        {"section": section, "body": text}
                        for section, text in _markdown_sections(topic.body)
                    ],
                }
            )
        return result

    def passport_body(self, slug: str) -> str | None:
        order = self.order(slug)
        return order.passport_body if order else None

    def pdf_path(self, slug: str) -> Path | None:
        order = self.order(slug)
        if order is None:
            return None
        path = _under(self._snapshot.root, order.pdf_path)
        return path if path is not None and path.is_file() else None

    # ── журнал ответов, история, комментарии, статистика (ADR-0047) ──

    def _employee_name(self, employee_id: int) -> str:
        """ФИО сотрудника для истории/статистики; без справочника — id."""
        if self._employees is not None:
            lookup = getattr(self._employees, "get_by_id", None)
            if lookup is not None:
                try:
                    employee = lookup(int(employee_id))
                except Exception:  # noqa: BLE001 — имя не должно ломать историю
                    logger.exception("Не удалось прочитать сотрудника %s", employee_id)
                    employee = None
                if employee is not None:
                    return getattr(employee, "full_name", str(employee))
        return f"Сотрудник #{employee_id}"

    def staff(self) -> list[dict]:
        """Сотрудники для фильтра истории (включая уволенных, если они есть)."""
        if self._employees is None:
            return []
        list_all = getattr(self._employees, "list_all", None)
        if list_all is None:
            return []
        result: list[dict] = []
        for employee in list_all():
            result.append(
                {
                    "id": employee.id,
                    "name": employee.full_name,
                    "login": employee.login,
                    "active": bool(employee.active),
                }
            )
        return result

    def _comment_view(self, comment: dict) -> dict:
        same = dict(comment)
        same["employee"] = self._employee_name(int(comment["employee_id"]))
        same["employee_name"] = same["employee"]
        return same

    def _answer_view(
        self, row: dict, comments: list[dict] | None = None
    ) -> dict:
        """Строка БД → карточка истории для интерфейса."""
        view = dict(row)
        view["in_corpus"] = bool(row.get("in_corpus"))
        view["defect"] = bool(row.get("defect"))
        view["employee"] = self._employee_name(int(row["employee_id"]))
        view["employee_name"] = view["employee"]
        try:
            citations = json.loads(row.get("citations_json") or "[]")
        except (TypeError, ValueError):
            citations = []
        view["citations"] = citations if isinstance(citations, list) else []
        if comments is not None:
            view["comments"] = [self._comment_view(comment) for comment in comments]
            view["comment_count"] = len(comments)
            marked = [comment.get("mark") for comment in comments if comment.get("mark")]
            view["last_mark"] = marked[-1] if marked else None
        else:
            view.setdefault("comment_count", 0)
            view.setdefault("last_mark", None)
            view.setdefault("comments", [])
        return view

    def answer(self, answer_id: int) -> dict | None:
        """Один ответ с комментариями (для API истории)."""
        if self._store is None:
            return None
        row = self._store.get_answer(int(answer_id))
        if row is None:
            return None
        comments = self._store.list_comments_for([int(answer_id)]).get(
            int(answer_id), []
        )
        return self._answer_view(row, comments)

    def history(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        employee_id: int | None = None,
        has_comments: bool = False,
        mark: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Последние ответы (по умолчанию 50) с фильтрами и комментариями."""
        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        if self._store is None:
            return {"items": [], "total": 0, "limit": limit, "offset": offset}
        rows = self._store.list_history(
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
            has_comments=has_comments,
            mark=mark,
            limit=limit,
            offset=offset,
        )
        comments = self._store.list_comments_for([int(row["id"]) for row in rows])
        items = [
            self._answer_view(row, comments.get(int(row["id"]), [])) for row in rows
        ]
        total = self._store.count_history(
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
            has_comments=has_comments,
            mark=mark,
        )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def add_comment(
        self,
        answer_id: int,
        employee_id: int,
        text: str,
        mark: str | None = None,
    ) -> dict:
        """Добавить комментарий редактора к ответу и вернуть его."""
        if self._store is None:
            raise RuntimeError("Хранилище «Приказов» не подключено")
        comment_id = self._store.add_comment(
            int(answer_id), int(employee_id), text, mark
        )
        comments = self._store.list_comments_for([int(answer_id)]).get(
            int(answer_id), []
        )
        for comment in comments:
            if int(comment["id"]) == comment_id:
                return self._comment_view(comment)
        raise RuntimeError("Комментарий записан, но не найден")

    def statistics(
        self, month: str | None = None, *, now: datetime | None = None
    ) -> dict:
        """Статистика за календарный месяц (по умолчанию текущий)."""
        key = month_key(month, now)
        if self._store is None:
            return summarize([], {}, month=key, employee_name=self._employee_name)
        first_day, last_day, _ = month_bounds(key)
        answers = self._store.list_history(
            date_from=first_day, date_to=last_day, limit=None
        )
        comments = self._store.list_comments_for(
            [int(row["id"]) for row in answers]
        )
        return summarize(
            answers,
            comments,
            month=key,
            employee_name=self._employee_name,
        )

    def _pages(self, snapshot: Snapshot, order: Order) -> tuple[Page, ...]:
        with snapshot.lock:
            if order.slug in snapshot.pages:
                return snapshot.pages[order.slug]
            path = _under(snapshot.root, order.md_path)
            pages: tuple[Page, ...] = ()
            if path is not None and path.is_file():
                try:
                    pages = _parse_pages(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError):
                    logger.exception("Не читается текст приказа %s", order.slug)
            snapshot.pages[order.slug] = pages
            return pages

    def _page_map(self, snapshot: Snapshot, order: Order) -> dict[int, str]:
        return {page.number: page.text for page in self._pages(snapshot, order)}

    def _page_index(self, snapshot: Snapshot) -> BM25Index:
        with snapshot.lock:
            if snapshot.page_index is not None:
                return snapshot.page_index
            docs: list[SearchDoc] = []
            for order in snapshot.orders.values():
                for page in self._pages(snapshot, order):
                    docs.append(
                        SearchDoc(
                            kind="page",
                            owner_slug=order.slug,
                            title=order.label,
                            section=f"Страница {page.number}",
                            body=page.text,
                            order_slugs=(order.slug,),
                            page=page.number,
                        )
                    )
            snapshot.page_index = BM25Index(docs)
            return snapshot.page_index

    @staticmethod
    def _number(value: object) -> str:
        text = str(value or "").strip()
        text = re.sub(r"^\s*№\s*", "", text)
        return text.lstrip("0") or ("0" if text else "")

    def _matches(
        self,
        snapshot: Snapshot,
        doc: SearchDoc,
        *,
        year: object,
        number: object,
        topic: str | None,
        only_active: bool,
    ) -> bool:
        orders = [
            snapshot.orders[slug]
            for slug in doc.order_slugs
            if slug in snapshot.orders
        ]
        selected = snapshot.topics.get(topic) if topic else None
        topic_is_document = bool(topic and doc.topic_slug == topic)
        if topic and not topic_is_document and selected is None:
            return False
        needs_one_order = bool(
            year not in (None, "")
            or number not in (None, "")
            or (topic and not topic_is_document)
        )
        if needs_one_order:
            def fits(order: Order) -> bool:
                if year not in (None, "") and order.year != str(year):
                    return False
                if number not in (None, "") and order.number != self._number(number):
                    return False
                if (
                    topic
                    and not topic_is_document
                    and selected is not None
                    and order.slug not in selected.order_slugs
                ):
                    return False
                return True

            if not any(fits(order) for order in orders):
                return False
        # Карточки тем — синтез, а не сам отменённый приказ: они остаются
        # в контексте всегда (ADR-0044), даже если среди их приказов есть отменённый.
        if (
            only_active
            and doc.kind in {"passport", "page"}
            and any(order.cancelled for order in orders)
        ):
            return False
        return True

    def _hit(self, snapshot: Snapshot, doc: SearchDoc, score: float) -> dict:
        orders = [
            snapshot.orders[slug]
            for slug in doc.order_slugs
            if slug in snapshot.orders
        ]
        topic = snapshot.topics.get(doc.topic_slug) if doc.topic_slug else None
        url = None
        if doc.kind == "passport":
            url = f"/orders/passport/{doc.owner_slug}"
        elif doc.kind == "page":
            url = f"/orders/passport/{doc.owner_slug}"
        return {
            "kind": doc.kind,
            "title": doc.title,
            "section": doc.section,
            "text": doc.body,
            "score": round(float(score), 4),
            "topic_slug": doc.topic_slug,
            "topic_title": topic.title if topic else "",
            "status": doc.status,
            "order_slug": doc.owner_slug if doc.kind != "topic" else None,
            "order_label": doc.title if doc.kind != "topic" else "",
            "page": doc.page,
            "cancelled": any(order.cancelled for order in orders),
            "cancelled_note": next(
                (order.cancelled_note for order in orders if order.cancelled), ""
            ),
            "orders": [
                {"slug": order.slug, "label": order.label, "cancelled": order.cancelled}
                for order in orders
            ],
            "url": url,
        }

    def search(
        self,
        query: str,
        *,
        year: object = None,
        number: object = None,
        topic: str | None = None,
        only_active: bool = False,
        limit: int = 10,
    ) -> list[dict]:
        """BM25 по карточкам/паспортам, а при промахе — по страницам md."""
        snapshot = self._snapshot
        query = str(query or "").strip()
        limit = max(1, min(int(limit), 50))

        def accepted(doc: SearchDoc) -> bool:
            return self._matches(
                snapshot,
                doc,
                year=year,
                number=number,
                topic=topic,
                only_active=only_active,
            )

        if not query:
            if not any((year not in (None, ""), number not in (None, ""), topic, only_active)):
                return []
            docs = [doc for doc in snapshot.docs if accepted(doc)]
            return [self._hit(snapshot, doc, 0.0) for doc in docs[:limit]]

        found = snapshot.card_index.search(query, n=limit, predicate=accepted)
        if not found:
            found = self._page_index(snapshot).search(
                query, n=limit, predicate=accepted
            )
        return [self._hit(snapshot, doc, score) for doc, score in found]

    def _resolve(self, snapshot: Snapshot, reference: str) -> Order | None:
        text = str(reference or "").strip()
        if text in snapshot.orders:
            return snapshot.orders[text]
        parsed = parse_reference(text)
        if parsed is None:
            return None
        candidates = [
            order
            for order in snapshot.orders.values()
            if order.number == parsed["number"]
        ]
        if parsed["date"]:
            candidates = [order for order in candidates if order.date == parsed["date"]]
        elif parsed["year"]:
            candidates = [order for order in candidates if order.year == parsed["year"]]
        if not candidates:
            return None
        # В корпусе есть одинаковые по номеру/дате дубли паспортов (их
        # распознанный текст совпадает). Ссылка LLM не может их различить,
        # поэтому берём действующий экземпляр, а при отсутствии — первый
        # (проверка сама пометит отменённый).
        active = [order for order in candidates if not order.cancelled]
        return active[0] if active else candidates[0]

    def verify(self, items: list) -> list[dict]:
        """Проверить пункты ответа по текущему снимку корпуса."""
        snapshot = self._snapshot
        return verify_citations(
            items,
            resolve_order=lambda reference: self._resolve(snapshot, reference),
            pages_for=lambda order: self._page_map(snapshot, order),
            card_text_for=lambda order: snapshot.card_texts.get(order.slug, ""),
        )

    @staticmethod
    def _found(hits: list[dict]) -> list[dict]:
        return [
            {
                "kind": hit["kind"],
                "title": hit["title"],
                "section": hit["section"],
                "order_label": hit["order_label"],
                "page": hit["page"],
                "topic_slug": hit["topic_slug"],
                "url": hit["url"],
            }
            for hit in hits
        ]

    def _context_hits(
        self, question: str, snapshot: Snapshot, hits: list[dict]
    ) -> list[dict]:
        """Добрать к top-5 страховочные фрагменты корпуса (всего до восьми).

        Карточки тем — курируемый синтез, а «Нормы» паспорта — основное
        содержание лучшего приказа. Иногда BM25 не выводит их в шесть строк
        (например, слово в вопросе стоит в другой падежной форме), поэтому
        ответ теряет факт. Всего фрагментов остаётся не больше восьми.
        """
        chosen = list(hits[: min(self._config.top_k, 5)])
        seen = {
            (
                hit["kind"],
                hit.get("order_slug"),
                hit.get("topic_slug"),
                hit["section"],
                hit.get("page"),
            )
            for hit in chosen
        }

        def add(doc: SearchDoc) -> None:
            if len(chosen) >= 8:
                return
            hit = self._hit(snapshot, doc, 0.0)
            key = (
                hit["kind"],
                hit.get("order_slug"),
                hit.get("topic_slug"),
                hit["section"],
                hit.get("page"),
            )
            if key not in seen:
                chosen.append(hit)
                seen.add(key)

        topic_found = snapshot.card_index.search(
            question, n=1, predicate=lambda doc: doc.kind == "topic"
        )
        if topic_found:
            topic_doc = topic_found[0][0]
            # Короткий ответ полезен как обзор, а следующий лучший раздел той же
            # темы даёт дословную цитату со ссылкой на приказ и страницу.
            for doc in snapshot.docs:
                if (
                    doc.kind == "topic"
                    and doc.topic_slug == topic_doc.topic_slug
                    and doc.section == "Короткий ответ"
                ):
                    add(doc)
                    break
            detail = snapshot.card_index.search(
                question,
                n=1,
                predicate=lambda doc: (
                    doc.topic_slug == topic_doc.topic_slug
                    and doc.section != "Короткий ответ"
                ),
            )
            if detail:
                add(detail[0][0])

        passport_hits = [hit for hit in hits if hit["kind"] == "passport"]
        if passport_hits:
            top = max(passport_hits, key=lambda hit: hit["score"])
            for doc in snapshot.docs:
                if (
                    doc.kind == "passport"
                    and doc.owner_slug == top["order_slug"]
                    and doc.section == "Нормы"
                ):
                    add(doc)
                    break
        return chosen

    @staticmethod
    def _empty_answer(question: str, started: float, found: list[dict]) -> dict:
        return {
            "вопрос": question,
            "в_корпусе": False,
            "ответ": "В корпусе ответа нет.",
            "пункты": [],
            "цитат_ок": 0,
            "цитат_битых": 0,
            "дефект": False,
            "предупреждение": "",
            "найдено": found,
            "usage": None,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    @staticmethod
    def _as_int(value: object) -> int | None:
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _as_float(value: object) -> float | None:
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _record_answer(
        self,
        *,
        employee_id: int | None,
        question: str,
        answer: str,
        in_corpus: bool,
        defect: bool = False,
        error: str | None = None,
        raw_usage: dict | None = None,
        token_usage: dict | None = None,
        latency_ms: int | None = None,
        items: list[dict] | None = None,
    ) -> int | None:
        """Записать ответ в журнал; сбой записи не должен ломать ответ (ADR-0047).

        Стоимость берётся только из `usage.cost` RouterAI; если поля нет —
        NULL, а не ноль (ноль мы бы посчитали бесплатным ответом).
        """
        if self._store is None:
            return None
        raw = raw_usage if isinstance(raw_usage, dict) else {}
        tokens = token_usage if isinstance(token_usage, dict) else {}
        prompt_tokens = self._as_int(tokens.get("prompt_tokens"))
        if prompt_tokens is None:
            prompt_tokens = self._as_int(raw.get("prompt_tokens"))
        completion_tokens = self._as_int(tokens.get("completion_tokens"))
        if completion_tokens is None:
            completion_tokens = self._as_int(raw.get("completion_tokens"))
        try:
            return self._store.record_answer(
                employee_id=int(employee_id or 0),
                question=question,
                answer=answer,
                in_corpus=bool(in_corpus),
                model=self._config.llm_model,
                provider=self._config.llm_provider,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_rub=self._as_float(raw.get("cost")),
                latency_ms=latency_ms,
                citations_json=json.dumps(items or [], ensure_ascii=False),
                defect=bool(defect),
                error=error,
            )
        except Exception:  # noqa: BLE001 — журнал не должен ронять /ask
            logger.exception("Не удалось записать ответ «Приказов» в журнал")
            return None

    async def ask(self, question: str, employee_id: int | None = None) -> dict:
        """Найти фрагменты, спросить LLM, проверить цитаты и записать ответ."""
        question = str(question or "").strip()
        if not question:
            raise ValueError("Пустой вопрос")
        started = time.perf_counter()
        snapshot = self._snapshot
        hits = self.search(question, only_active=True, limit=self._config.top_k)
        if not hits:
            result = self._empty_answer(question, started, [])
            self._record_answer(
                employee_id=employee_id,
                question=question,
                answer=result["ответ"],
                in_corpus=False,
                latency_ms=result["latency_ms"],
                items=[],
            )
            return result
        hits = self._context_hits(question, snapshot, hits)
        found = self._found(hits)
        if self._llm is None:
            error = "LLM-клиент не настроен"
            self._record_answer(
                employee_id=employee_id,
                question=question,
                answer="",
                in_corpus=False,
                error=error,
                latency_ms=int((time.perf_counter() - started) * 1000),
                items=[],
            )
            raise OrdersAnswerError(error)

        parts: list[str] = []
        for hit in hits:
            if hit["kind"] == "topic":
                label = f'тема {hit["topic_title"]} · {hit["section"]}'
            elif hit["kind"] == "passport":
                label = f'паспорт {hit["order_label"]} · {hit["section"]}'
            else:
                label = (
                    f'страница {hit["order_label"]}, стр. {hit["page"]}'
                    f' · {hit["section"]}'
                )
            text = _excerpt(hit["text"], question, self._config.fragment_chars)
            parts.append(f"[{label}]\n{text}")
        messages = [
            {
                "role": "user",
                "content": ANSWER_PROMPT
                + "\n\n---\n\nВОПРОС: "
                + question
                + "\n\nФРАГМЕНТЫ:\n"
                + "\n\n".join(parts),
            }
        ]
        raw_usage: dict | None = None
        token_usage: dict | None = None
        try:
            async with self._answer_lock:
                content = await self._llm.complete_chat(
                    messages,
                    temperature=0.0,
                    max_tokens=3000,
                    reasoning_enabled=False,
                    timeout=30.0,
                    provider=self._config.llm_provider,
                )
                raw_usage = getattr(self._llm, "last_raw_usage", None)
                token_usage = getattr(self._llm, "last_usage", None)
        except Exception as exc:  # noqa: BLE001 — HTTP/JSON ошибки клиента
            self._record_answer(
                employee_id=employee_id,
                question=question,
                answer="",
                in_corpus=False,
                error=str(exc) or "Не удалось получить ответ сервиса ИИ",
                raw_usage=raw_usage,
                token_usage=token_usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
                items=[],
            )
            raise OrdersAnswerError("Не удалось получить ответ сервиса ИИ") from exc
        try:
            data = _parse_json_answer(content)
        except OrdersAnswerError as exc:
            self._record_answer(
                employee_id=employee_id,
                question=question,
                answer="",
                in_corpus=False,
                error=str(exc),
                raw_usage=raw_usage,
                token_usage=token_usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
                items=[],
            )
            raise
        in_corpus = _truthy(data.get("в_корпусе"))
        answer = str(data.get("ответ") or "").strip()
        raw_items = data.get("пункты") or []
        if not isinstance(raw_items, list):
            raw_items = []
        items = self.verify([item for item in raw_items if isinstance(item, dict)])
        if not in_corpus:
            answer = "В корпусе ответа нет."
            items = []
        ok = sum(
            1
            for item in items
            if item.get("цитата_проверена") or item.get("проверена_по_значениям")
        )
        bad = len(items) - ok
        defect = bool(in_corpus and ok == 0)
        usage = raw_usage or token_usage
        if isinstance(usage, dict):
            usage = dict(usage)
        latency_ms = int((time.perf_counter() - started) * 1000)
        result = {
            "вопрос": question,
            "в_корпусе": bool(in_corpus),
            "ответ": answer,
            "пункты": items,
            "цитат_ок": ok,
            "цитат_битых": bad,
            "дефект": defect,
            "предупреждение": (
                "Внимание: в ответе нет ни одной подтверждённой цитаты — "
                "это дефект ответа, не используйте его как основание."
                if defect
                else ""
            ),
            "найдено": found,
            "usage": usage,
            "latency_ms": latency_ms,
            "модель": self._config.llm_model,
        }
        self._record_answer(
            employee_id=employee_id,
            question=question,
            answer=answer,
            in_corpus=bool(in_corpus),
            defect=defect,
            raw_usage=raw_usage,
            token_usage=token_usage,
            latency_ms=latency_ms,
            items=items,
        )
        return result
