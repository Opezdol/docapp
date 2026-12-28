"""Хранилище «Приказов»: ответы консультанта и комментарии редакторов.

Своя схема `orders` v1 (ADR-0047). Корпус по-прежнему лежит файлами и в БД не
копируется: здесь только журнал вопросов-ответов (включая отказы и ошибки LLM)
и комментарии к сохранённым ответам. Записи не удаляются и не анонимизируются —
хранение бессрочное по решению владельца.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from docapp.core.db import Schema, SqliteStore

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders_answers (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        TEXT NOT NULL,
    employee_id       INTEGER NOT NULL,
    question          TEXT NOT NULL,
    answer            TEXT NOT NULL,
    in_corpus         INTEGER NOT NULL,
    model             TEXT,
    provider          TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    cost_rub          REAL,
    latency_ms        INTEGER,
    citations_json    TEXT,
    defect            INTEGER NOT NULL DEFAULT 0,
    error             TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_answers_created
    ON orders_answers(created_at);
CREATE INDEX IF NOT EXISTS idx_orders_answers_employee
    ON orders_answers(employee_id);
CREATE TABLE IF NOT EXISTS orders_comments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    answer_id   INTEGER NOT NULL REFERENCES orders_answers(id) ON DELETE CASCADE,
    employee_id INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    text        TEXT NOT NULL,
    mark        TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_comments_answer
    ON orders_comments(answer_id);
"""

#: Версия схемы журнала «Приказов»: v1 — ответы и комментарии (ADR-0047).
SCHEMA_VERSION = 1
SCHEMA = Schema(module="orders", sql=_SCHEMA, version=SCHEMA_VERSION)

#: Допустимые метки комментария. В интерфейсе `ok` показывается как «ок».
COMMENT_MARKS: tuple[str, ...] = ("ok", "неточно", "ошибка")
MARK_LABELS: dict[str, str] = {"ok": "ок", "неточно": "неточно", "ошибка": "ошибка"}


def now_iso() -> str:
    """Момент записи — ISO-строка локального времени, как в остальных модулях."""
    return datetime.now().isoformat(timespec="seconds")


def normalize_mark(value: object) -> str | None:
    """Метка из формы → сохранённое значение; пусто — без метки.

    Принимаем и «ок» из интерфейса, и `ok` из схемы: в БД лежит только `ok`.
    """
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text == "ок":
        text = "ok"
    if text not in COMMENT_MARKS:
        raise ValueError(
            "Метка должна быть одной из: «ок», «неточно», «ошибка»"
        )
    return text


class OrdersStore(SqliteStore):
    """Ответы и комментарии «Приказов» в единой БД."""

    schema = SCHEMA

    # ── ответы ───────────────────────────────────────────────────────

    def record_answer(
        self,
        *,
        employee_id: int,
        question: str,
        answer: str,
        in_corpus: bool,
        model: str | None = None,
        provider: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        cost_rub: float | None = None,
        latency_ms: int | None = None,
        citations_json: str | None = None,
        defect: bool = False,
        error: str | None = None,
        created_at: str | None = None,
    ) -> int:
        """Записать один ответ (в том числе отказ или ошибку LLM)."""
        cur = self._conn.execute(
            "INSERT INTO orders_answers (created_at, employee_id, question, answer, "
            "in_corpus, model, provider, prompt_tokens, completion_tokens, cost_rub, "
            "latency_ms, citations_json, defect, error) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                created_at or now_iso(),
                employee_id,
                str(question),
                str(answer),
                1 if in_corpus else 0,
                model,
                provider,
                prompt_tokens,
                completion_tokens,
                cost_rub,
                latency_ms,
                citations_json,
                1 if defect else 0,
                error,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get_answer(self, answer_id: int) -> dict | None:
        """Один ответ по id (без комментариев) или None."""
        row = self._conn.execute(
            "SELECT * FROM orders_answers WHERE id = ?", (answer_id,)
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _history_filters(
        *,
        date_from: str | None,
        date_to: str | None,
        employee_id: int | None,
        has_comments: bool,
        mark: str | None,
    ) -> tuple[str, list[Any]]:
        """Условия для истории/статистики: период, сотрудник, комментарии, метка."""
        clauses: list[str] = []
        params: list[Any] = []
        if date_from:
            clauses.append("substr(a.created_at, 1, 10) >= ?")
            params.append(str(date_from))
        if date_to:
            clauses.append("substr(a.created_at, 1, 10) <= ?")
            params.append(str(date_to))
        if employee_id is not None:
            clauses.append("a.employee_id = ?")
            params.append(int(employee_id))
        if has_comments:
            clauses.append(
                "EXISTS (SELECT 1 FROM orders_comments c WHERE c.answer_id = a.id)"
            )
        if mark:
            clauses.append(
                "EXISTS (SELECT 1 FROM orders_comments c "
                "WHERE c.answer_id = a.id AND c.mark = ?)"
            )
            params.append(normalize_mark(mark))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where, params

    def list_history(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        employee_id: int | None = None,
        has_comments: bool = False,
        mark: str | None = None,
        limit: int | None = 50,
        offset: int = 0,
    ) -> list[dict]:
        """Ответы для истории, новые сверху, с числом комментариев и меткой.

        `last_mark` — последняя выставленная метка (комментарий без метки её
        не стирает); фильтр `mark` ищет ответ, у которого такая метка
        встречается хотя бы у одного комментария.
        """
        where, params = self._history_filters(
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
            has_comments=has_comments,
            mark=mark,
        )
        sql = (
            "SELECT a.*, "
            "(SELECT COUNT(*) FROM orders_comments c WHERE c.answer_id = a.id) "
            "AS comment_count, "
            "(SELECT c.mark FROM orders_comments c WHERE c.answer_id = a.id "
            "AND c.mark IS NOT NULL "
            "ORDER BY c.created_at DESC, c.id DESC LIMIT 1) AS last_mark "
            "FROM orders_answers a"
            + where
            + " ORDER BY a.created_at DESC, a.id DESC"
        )
        args = list(params)
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            args.extend([int(limit), int(offset)])
        rows = self._conn.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def count_history(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        employee_id: int | None = None,
        has_comments: bool = False,
        mark: str | None = None,
    ) -> int:
        """Сколько ответов подходит под фильтры истории."""
        where, params = self._history_filters(
            date_from=date_from,
            date_to=date_to,
            employee_id=employee_id,
            has_comments=has_comments,
            mark=mark,
        )
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM orders_answers a" + where, params
        ).fetchone()
        return int(row["n"])

    # ── комментарии ──────────────────────────────────────────────────

    def add_comment(
        self,
        answer_id: int,
        employee_id: int,
        text: str,
        mark: str | None = None,
        *,
        created_at: str | None = None,
    ) -> int:
        """Добавить комментарий к ответу; текст обязателен, метка — нет."""
        body = str(text or "").strip()
        if not body:
            raise ValueError("Текст комментария обязателен")
        normalized = normalize_mark(mark)
        if self.get_answer(answer_id) is None:
            raise KeyError("Ответ не найден")
        cur = self._conn.execute(
            "INSERT INTO orders_comments "
            "(answer_id, employee_id, created_at, text, mark) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                answer_id,
                employee_id,
                created_at or now_iso(),
                body,
                normalized,
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def list_comments(self, answer_id: int) -> list[dict]:
        """Комментарии ответа в хронологическом порядке."""
        rows = self._conn.execute(
            "SELECT * FROM orders_comments WHERE answer_id = ? "
            "ORDER BY created_at, id",
            (answer_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_comments_for(self, answer_ids: list[int]) -> dict[int, list[dict]]:
        """Комментарии сразу для набора ответов: id ответа → список.

        Большие наборы режем на пачки: SQLite на хостинге ограничивает число
        параметров одного запроса (обычно 999), а месяц с тысячей вопросов —
        уже реальность для бессрочной истории.
        """
        result: dict[int, list[dict]] = {int(answer_id): [] for answer_id in answer_ids}
        ids = [int(answer_id) for answer_id in answer_ids]
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                "SELECT * FROM orders_comments WHERE answer_id IN ("
                + placeholders
                + ") ORDER BY created_at, id",
                chunk,
            ).fetchall()
            for row in rows:
                result.setdefault(int(row["answer_id"]), []).append(dict(row))
        return result
