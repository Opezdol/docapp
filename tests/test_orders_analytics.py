"""Журнал «Приказов»: схема v1, история, комментарии и статистика (ADR-0047)."""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from docapp.orders.analytics import month_bounds, month_key
from docapp.orders.config import OrdersConfig
from docapp.orders.service import OrdersAnswerError, OrdersService
from docapp.orders.store import OrdersStore, SCHEMA
from docapp.people.store import SqliteEmployeeStore
from factories import make_db

FIXTURE = Path(__file__).parent / "fixtures" / "orders"


def make_service(tmp_path):
    db = make_db(tmp_path)
    store = OrdersStore(db)
    employees = SqliteEmployeeStore(db)
    service = OrdersService(
        OrdersConfig(corpus_dir=tmp_path / "нет-корпуса"),
        store=store,
        employees=employees,
    )
    return service, store, employees


def _answer(
    store: OrdersStore,
    *,
    created_at: str,
    employee_id: int = 1,
    question: str = "Вопрос",
    answer: str = "Ответ",
    in_corpus: bool = True,
    defect: bool = False,
    prompt_tokens: int | None = 100,
    completion_tokens: int | None = 10,
    cost_rub: float | None = 1.0,
    latency_ms: int | None = 1000,
) -> int:
    return store.record_answer(
        created_at=created_at,
        employee_id=employee_id,
        question=question,
        answer=answer,
        in_corpus=in_corpus,
        model="qwen/qwen4-35b-a3b",
        provider="venice",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_rub=cost_rub,
        latency_ms=latency_ms,
        citations_json="[]",
        defect=defect,
    )


class TestOrdersSchema:
    def test_orders_v1_has_answers_comments_and_indexes(self, tmp_path):
        db = make_db(tmp_path)
        assert SCHEMA.module == "orders"
        assert SCHEMA.version == 1
        conn = sqlite3.connect(db)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert {"orders_answers", "orders_comments"} <= tables
            answer_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(orders_answers)")
            }
            comment_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(orders_comments)")
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            version = conn.execute(
                "SELECT version FROM schema_migrations WHERE module = 'orders'"
            ).fetchone()[0]
        finally:
            conn.close()

        assert answer_columns == {
            "id",
            "created_at",
            "employee_id",
            "question",
            "answer",
            "in_corpus",
            "model",
            "provider",
            "prompt_tokens",
            "completion_tokens",
            "cost_rub",
            "latency_ms",
            "citations_json",
            "defect",
            "error",
        }
        assert comment_columns == {
            "id",
            "answer_id",
            "employee_id",
            "created_at",
            "text",
            "mark",
        }
        assert "idx_orders_answers_created" in indexes
        assert "idx_orders_answers_employee" in indexes
        assert "idx_orders_comments_answer" in indexes
        assert version == 1

    def test_comment_marks_are_normalized_and_validated(self, tmp_path):
        _, store, _ = make_service(tmp_path)
        answer_id = _answer(store, created_at="2026-12-01T10:00:00")
        ok_id = store.add_comment(answer_id, 2, "Верно", "ок")
        none_id = store.add_comment(answer_id, 2, "Без метки", "")
        assert store.list_comments(answer_id)[0]["mark"] == "ok"
        assert store.list_comments(answer_id)[0]["id"] == ok_id
        assert store.list_comments(answer_id)[1]["mark"] is None
        assert store.list_comments(answer_id)[1]["id"] == none_id
        with pytest.raises(ValueError):
            store.add_comment(answer_id, 2, "   ", "ok")
        with pytest.raises(ValueError):
            store.add_comment(answer_id, 2, "Текст", "придумано")
        with pytest.raises(KeyError):
            store.add_comment(999, 2, "Текст", "ok")


class TestHistory:
    def test_history_filters_comments_marks_and_employee(self, tmp_path):
        service, store, _ = make_service(tmp_path)
        first = _answer(
            store,
            created_at="2026-12-01T10:00:00",
            employee_id=1,
            question="Первый вопрос",
        )
        second = _answer(
            store,
            created_at="2026-12-02T10:00:00",
            employee_id=2,
            question="Второй вопрос",
            in_corpus=False,
        )
        assert service.history()["total"] == 2
        assert [row["id"] for row in service.history()["items"]] == [second, first]

        assert service.history(employee_id=1)["total"] == 1
        assert service.history(date_from="2026-12-02", date_to="2026-12-02")[
            "total"
        ] == 1
        assert service.history(has_comments=True)["total"] == 0

        store.add_comment(second, 1, "Проверить", "ошибка")
        store.add_comment(second, 1, "Ещё раз", "неточно")
        only_commented = service.history(has_comments=True)
        assert only_commented["total"] == 1
        item = only_commented["items"][0]
        assert item["id"] == second
        assert item["comment_count"] == 2
        assert item["last_mark"] == "неточно"
        assert [comment["text"] for comment in item["comments"]] == [
            "Проверить",
            "Ещё раз",
        ]
        assert service.history(mark="ошибка")["total"] == 1
        assert service.history(mark="ok")["total"] == 0

        detail = service.answer(second)
        assert detail["question"] == "Второй вопрос"
        assert detail["comment_count"] == 2
        assert service.answer(999) is None
        assert service.history()["limit"] == 50
        assert service.history(limit=1)["items"][0]["id"] == second

    def test_last_mark_ignores_a_later_comment_without_a_mark(self, tmp_path):
        service, store, _ = make_service(tmp_path)
        answer_id = _answer(store, created_at="2026-12-01T10:00:00")
        store.add_comment(answer_id, 2, "Замечание", "ошибка")
        store.add_comment(answer_id, 2, "Просто пояснение", None)
        item = service.history()["items"][0]
        assert item["comment_count"] == 2
        assert item["last_mark"] == "ошибка"

    def test_comment_author_name_comes_from_people(self, tmp_path):
        service, store, _ = make_service(tmp_path)
        answer_id = _answer(store, created_at="2026-12-01T10:00:00")
        comment = service.add_comment(answer_id, 3, "Комментарий", "ok")
        assert comment["employee_id"] == 3
        assert comment["employee"] == "Тестов3 Тест"

    def test_history_filters_by_date_and_month_via_service(self, tmp_path):
        service, store, _ = make_service(tmp_path)
        _answer(store, created_at="2026-11-30T23:59:59", question="ноябрь")
        _answer(store, created_at="2026-12-01T00:00:00", question="декабрь")
        assert [item["question"] for item in service.history()["items"]] == [
            "декабрь",
            "ноябрь",
        ]
        assert service.history(date_from="2026-12-01", date_to="2026-12-31")[
            "total"
        ] == 1


class TestStatistics:
    def _dataset(self, tmp_path):
        service, store, _ = make_service(tmp_path)
        a1 = _answer(
            store,
            created_at="2026-12-01T09:00:00",
            employee_id=1,
            question="Первый",
            prompt_tokens=100,
            completion_tokens=10,
            cost_rub=1.0,
            latency_ms=1000,
        )
        a2 = _answer(
            store,
            created_at="2026-12-01T10:00:00",
            employee_id=1,
            question="Второй",
            in_corpus=False,
            prompt_tokens=50,
            completion_tokens=5,
            cost_rub=0.5,
            latency_ms=2000,
        )
        a3 = _answer(
            store,
            created_at="2026-12-02T10:00:00",
            employee_id=2,
            question="Третий",
            defect=True,
            prompt_tokens=200,
            completion_tokens=20,
            cost_rub=None,
            latency_ms=3000,
        )
        a4 = _answer(
            store,
            created_at="2026-12-31T10:00:00",
            employee_id=3,
            question="Четвёртый",
            prompt_tokens=40,
            completion_tokens=4,
            cost_rub=0.25,
            latency_ms=None,
        )
        _answer(store, created_at="2027-01-01T00:00:00", question="Январь")
        store.add_comment(a2, 2, "Ошибка в ответе", "ошибка")
        store.add_comment(a3, 1, "Неточно", "неточно")
        store.add_comment(a3, 1, "Проверил", "ok")
        store.add_comment(a4, 2, "Без метки", None)
        return service, store, (a1, a2, a3, a4)

    def test_month_totals_days_employees_and_interest(self, tmp_path):
        service, _, _ = self._dataset(tmp_path)
        stats = service.statistics("2026-12")

        assert stats["month"] == "2026-12"
        assert stats["label"] == "декабрь 2026"
        assert stats["questions"] == 4
        assert stats["unique_employees"] == 3
        assert stats["questions_per_employee"] == pytest.approx(4 / 3)
        assert stats["not_in_corpus"] == 1
        assert stats["not_in_corpus_share"] == pytest.approx(0.25)
        assert stats["defects"] == 1
        assert stats["defect_share"] == pytest.approx(0.25)
        assert stats["prompt_tokens"] == 390
        assert stats["completion_tokens"] == 39
        assert stats["cost_total"] == pytest.approx(1.75)
        assert stats["cost_avg"] == pytest.approx(1.75 / 4)
        assert stats["latency_avg_ms"] == pytest.approx(2000)
        assert stats["latency_max_ms"] == pytest.approx(3000)
        assert stats["comments"] == 4
        assert stats["answers_with_comments"] == 3
        assert stats["answers_error"] == 1
        assert stats["answers_inaccurate"] == 1
        assert stats["answers_ok"] == 1

        assert stats["unique_askers"] == 3
        assert stats["returning_askers"] == 1
        assert stats["returning_share"] == pytest.approx(1 / 3)
        assert stats["active_days"] == 3
        assert stats["days"] == 31
        assert stats["questions_per_day"] == pytest.approx(4 / 31)

        assert [day["date"] for day in stats["by_day"]] == [
            "2026-12-01",
            "2026-12-02",
            "2026-12-31",
        ]
        assert stats["by_day"][0]["questions"] == 2
        assert stats["by_day"][0]["not_in_corpus"] == 1
        assert stats["by_day"][0]["comments"] == 1
        assert stats["by_day"][1]["defects"] == 1

        people = stats["by_employee"]
        assert [row["employee_id"] for row in people] == [1, 2, 3]
        assert people[0]["employee"] == "Тестов1 Тест"
        assert people[0]["questions"] == 2
        assert people[0]["prompt_tokens"] == 150
        assert people[0]["cost_total"] == pytest.approx(1.5)
        assert people[0]["not_in_corpus"] == 1
        assert people[0]["comments"] == 1
        assert people[1]["defects"] == 1
        assert people[1]["cost_total"] == pytest.approx(0)

    def test_month_defaults_to_current_and_rejects_garbage(self, tmp_path):
        service, _, _ = self._dataset(tmp_path)
        stats = service.statistics(now=datetime(2026, 12, 15, 12, 0, 0))
        assert stats["month"] == "2026-12"
        assert stats["questions"] == 4
        with pytest.raises(ValueError):
            service.statistics("2026-13")
        with pytest.raises(ValueError):
            service.statistics("декабрь")

    def test_empty_month_is_zeroes_not_a_crash(self, tmp_path):
        service, _, _ = make_service(tmp_path)
        stats = service.statistics("2026-01")
        assert stats["questions"] == 0
        assert stats["unique_employees"] == 0
        assert stats["cost_total"] == 0
        assert stats["cost_avg"] == 0
        assert stats["by_day"] == []
        assert stats["by_employee"] == []

    def test_month_helpers(self):
        assert month_key("2026-12") == "2026-12"
        assert month_key(None, datetime(2026, 12, 15)) == "2026-12"
        assert month_bounds("2026-12") == ("2026-12-01", "2026-12-31", 31)
        assert month_bounds("2024-02") == ("2024-02-01", "2024-02-29", 29)


class FakeLLM:
    def __init__(self, content: str, *, cost: float | None = 0.25, fail=False):
        self.content = content
        self.fail = fail
        self.last_usage = {"prompt_tokens": 30, "completion_tokens": 12}
        self.last_raw_usage = {"prompt_tokens": 30, "completion_tokens": 12}
        if cost is not None:
            self.last_raw_usage["cost"] = cost

    async def complete_chat(self, messages, **kwargs):
        if self.fail:
            raise RuntimeError("сбой сети")
        return self.content


def _good_answer() -> str:
    return json.dumps(
        {
            "в_корпусе": True,
            "ответ": "Ответ по корпусу.",
            "пункты": [
                {
                    "утверждение": "Проверка обязательна.",
                    "цитата": "Переливание компонентов крови проводят только после двукратной проверки.",
                    "приказ": "101 от 10.03.2025",
                    "страница": 1,
                }
            ],
        },
        ensure_ascii=False,
    )


def _ask_service(tmp_path, llm, store=None):
    db = make_db(tmp_path)
    return OrdersService(
        OrdersConfig(corpus_dir=FIXTURE),
        llm,
        store=store if store is not None else OrdersStore(db),
    )


class TestAskRecording:
    @pytest.mark.asyncio
    async def test_success_records_tokens_cost_citations_and_employee(self, tmp_path):
        service = _ask_service(tmp_path, FakeLLM(_good_answer()))
        result = await service.ask("целевой гемоглобин", employee_id=4)
        assert result["в_корпусе"] is True
        history = service.history()["items"]
        assert len(history) == 1
        row = history[0]
        assert row["employee_id"] == 4
        assert row["question"] == "целевой гемоглобин"
        assert row["in_corpus"] is True
        assert row["defect"] is False
        assert row["prompt_tokens"] == 30
        assert row["completion_tokens"] == 12
        assert row["cost_rub"] == pytest.approx(0.25)
        assert row["citations"][0]["цитата"].startswith("Переливание")

    @pytest.mark.asyncio
    async def test_missing_cost_stays_null_not_zero(self, tmp_path):
        service = _ask_service(tmp_path, FakeLLM(_good_answer(), cost=None))
        await service.ask("целевой гемоглобин", employee_id=4)
        assert service.history()["items"][0]["cost_rub"] is None

    @pytest.mark.asyncio
    async def test_no_hits_refusal_is_recorded_without_llm(self, tmp_path):
        llm = FakeLLM(_good_answer())
        service = _ask_service(tmp_path, llm)
        result = await service.ask("совершенно неизвестный термин", employee_id=4)
        assert result["в_корпусе"] is False
        row = service.history()["items"][0]
        assert row["in_corpus"] is False
        assert row["error"] is None
        assert row["cost_rub"] is None
        assert row["answer"] == "В корпусе ответа нет."

    @pytest.mark.asyncio
    async def test_llm_failure_is_recorded_and_raised(self, tmp_path):
        service = _ask_service(tmp_path, FakeLLM("", fail=True))
        with pytest.raises(OrdersAnswerError):
            await service.ask("целевой гемоглобин", employee_id=4)
        row = service.history()["items"][0]
        assert row["in_corpus"] is False
        assert "сбой сети" in row["error"]

    @pytest.mark.asyncio
    async def test_broken_store_does_not_break_answer(self, tmp_path, caplog):
        class BrokenStore:
            def record_answer(self, **kwargs):
                raise RuntimeError("диск переполнен")

        service = _ask_service(tmp_path, FakeLLM(_good_answer()), store=BrokenStore())
        result = await service.ask("целевой гемоглобин", employee_id=4)
        assert result["в_корпусе"] is True
        assert "журнал" in caplog.text.lower() or "не удалось записать" in caplog.text.lower()

    @pytest.mark.asyncio
    async def test_ask_without_employee_id_still_records(self, tmp_path):
        """HTTP всегда передаёт сотрудника; прямой вызов не должен терять ответ."""
        service = _ask_service(tmp_path, FakeLLM(_good_answer()))
        await service.ask("целевой гемоглобин")
        assert service.history()["items"][0]["employee_id"] == 0
