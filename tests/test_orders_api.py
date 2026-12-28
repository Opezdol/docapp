"""HTTP-границы «Приказов»: доступ по ролям, поиск, темы, reload, страница."""

from dataclasses import replace
import json
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

from docapp.auth.passwords import hash_password
from docapp.domain.employee import DOCTOR, EDITOR, HEAD, HEAD_NURSE, NURSE, Employee
from docapp.orders.config import OrdersConfig
from docapp.orders.service import OrdersService
from docapp.people.store import SqliteEmployeeStore
from docapp.web.app import create_app


FIXTURE = Path(__file__).parent / "fixtures" / "orders"


class FakeLLM:
    def __init__(self, content: str | None = None):
        self.content = content or json.dumps(
            {
                "в_корпусе": True,
                "ответ": "Переливание проводят после проверки.",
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
        self.calls = 0
        self.last_usage = {"prompt_tokens": 10, "completion_tokens": 5}
        self.last_raw_usage = {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "cost": 0.1,
        }

    async def complete_chat(self, messages, **kwargs):
        self.calls += 1
        return self.content


def _seed(db_path) -> None:
    with SqliteEmployeeStore(db_path) as store:
        people = {}
        for role, login, password in (
            (DOCTOR, "doc", "docpass"),
            (DOCTOR, "plain", "plainpass"),
            (HEAD, "head", "headpass"),
            (EDITOR, "editor", "editorpass"),
            (NURSE, "nurse", "nursepass"),
            (HEAD_NURSE, "headnurse", "headnursepass"),
        ):
            people[login] = store.add(
                Employee(
                    last_name="Тестов",
                    first_name=login,
                    role=role,
                    login=login,
                    password_hash=hash_password(password),
                )
            )
        # Врач с грантом «Редактор»: роль остаётся doctor, права — как у редактора.
        store.grant_editor(people["doc"].id, people["head"])


@pytest.fixture
def orders_env(tmp_path, monkeypatch):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    monkeypatch.setenv("DOCAPP_ORDERS_DIR", str(root))
    db_path = tmp_path / "web.db"
    _seed(db_path)
    app = create_app(db_path=db_path, secret="test-secret")
    fake = FakeLLM()
    container = app.state.containers["orders"]
    original = container.service
    app.state.containers["orders"] = replace(
        container,
        service=OrdersService(
            OrdersConfig(corpus_dir=root),
            llm=fake,
            store=original._store,
            employees=original._employees,
        ),
    )
    with TestClient(app, follow_redirects=False) as client:
        yield client, fake, root


def login(client: TestClient, login: str, password: str) -> None:
    response = client.post("/login", data={"login": login, "password": password})
    assert response.status_code == 303


class TestPageAccess:
    def test_anonymous_is_redirected_to_login(self, orders_env):
        client, _, _ = orders_env
        response = client.get("/orders")
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    @pytest.mark.parametrize(
        "login_name,password",
        [
            ("doc", "docpass"),
            ("head", "headpass"),
            ("editor", "editorpass"),
        ],
    )
    def test_doctor_with_grant_head_editor_can_open_page(
        self, orders_env, login_name, password
    ):
        client, _, _ = orders_env
        login(client, login_name, password)
        response = client.get("/orders")
        assert response.status_code == 200
        assert "Приказы" in response.text
        assert "Поиск" in response.text
        assert "Темы" in response.text
        assert "История" in response.text
        assert "Статистика" in response.text
        assert 'id="orders-history-form"' in response.text
        assert 'id="orders-history-comments"' in response.text
        assert 'id="orders-history-error"' in response.text
        assert 'id="orders-stats-month"' in response.text
        assert "/static/orders.js" in response.text

    def test_doctor_without_grant_is_forbidden(self, orders_env):
        client, _, _ = orders_env
        login(client, "plain", "plainpass")
        assert client.get("/orders").status_code == 403
        assert client.get("/orders/api/meta").status_code == 403
        assert client.get("/orders/api/search?q=гемоглобин").status_code == 403
        assert client.get("/orders/api/history").status_code == 403
        assert client.get("/orders/api/stats").status_code == 403
        assert client.post("/orders/ask", json={"question": "гемоглобин"}).status_code == 403

    def test_revoked_grant_closes_access_immediately(self, orders_env):
        """Снятый грант действует сразу: сессия та же, а права уже нет."""
        client, _, _ = orders_env
        login(client, "doc", "docpass")
        assert client.get("/orders").status_code == 200
        doctor = client.app.state.employees.get_by_login("doc")
        client.app.state.employees.revoke_editor(doctor.id, None)
        assert client.get("/orders").status_code == 403
        assert client.get("/orders/api/history").status_code == 403
        assert client.get("/orders/api/stats").status_code == 403

    @pytest.mark.parametrize(
        "login_name,password",
        [("nurse", "nursepass"), ("headnurse", "headnursepass")],
    )
    def test_nurses_are_forbidden(self, orders_env, login_name, password):
        client, _, _ = orders_env
        login(client, login_name, password)
        assert client.get("/orders").status_code == 403
        assert client.get("/orders/api/meta").status_code == 403
        assert client.get("/orders/api/search?q=гемоглобин").status_code == 403


class TestReadApi:
    def test_anonymous_api_is_401(self, orders_env):
        client, _, _ = orders_env
        assert client.get("/orders/api/meta").status_code == 401

    def test_meta_and_topics(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")

        meta = client.get("/orders/api/meta")
        assert meta.status_code == 200
        assert meta.json()["stats"]["orders"] == 3
        assert meta.json()["years"] == ["2025", "2026"]

        topics = client.get("/orders/api/topics")
        assert topics.status_code == 200
        assert {row["status"] for row in topics.json()["topics"]} == {
            "черновик",
            "опубликовано",
        }

    def test_search_and_filters(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")

        found = client.get("/orders/api/search", params={"q": "гемоглобин"})
        assert found.status_code == 200
        assert found.json()["items"]

        filtered = client.get(
            "/orders/api/search",
            params={"q": "утилизация отходов", "only_active": "true"},
        )
        assert filtered.status_code == 200
        assert filtered.json()["items"] == []

    def test_passport_page_and_missing_pdf(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")

        page = client.get("/orders/passport/2025-101")
        assert page.status_code == 200
        assert "№ 101 от 10.03.2025" in page.text
        assert "Переливание" in page.text
        assert client.get("/orders/passport/nope").status_code == 404
        assert client.get("/orders/pdf/2025-101").status_code == 404

    def test_pdf_requires_login_and_is_served_when_present(self, orders_env):
        client, _, root = orders_env
        pdf = root / "2025" / "prikaz-101.pdf"
        pdf.parent.mkdir(parents=True, exist_ok=True)
        pdf.write_bytes(b"%PDF-1.4\n% synthetic test file\n")

        assert client.get("/orders/pdf/2025-101").status_code == 303
        login(client, "doc", "docpass")
        response = client.get("/orders/pdf/2025-101")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/pdf")

    def test_page_reports_missing_corpus(self, orders_env):
        client, _, root = orders_env
        service = client.app.state.containers["orders"].service
        service._config = OrdersConfig(corpus_dir=root / "missing")
        assert service.reload()["available"] is False
        login(client, "doc", "docpass")
        response = client.get("/orders")
        assert response.status_code == 200
        assert "Корпус пока не загружен" in response.text

    def test_passport_markdown_links_are_removed(self, orders_env):
        client, _, root = orders_env
        passport = root / "passports" / "2025-101.md"
        passport.write_text(
            passport.read_text(encoding="utf-8")
            + "\n\n[Опасная ссылка](javascript:alert(1))\n",
            encoding="utf-8",
        )
        client.app.state.containers["orders"].service.reload()
        login(client, "doc", "docpass")
        response = client.get("/orders/passport/2025-101")

        assert response.status_code == 200
        assert "javascript:" not in response.text.lower()


class TestReload:
    def test_reload_is_only_for_head(self, orders_env):
        client, _, root = orders_env
        assert client.post("/orders/api/reload").status_code == 401

        for login_name, password in (
            ("doc", "docpass"),
            ("editor", "editorpass"),
            ("nurse", "nursepass"),
        ):
            login(client, login_name, password)
            assert client.post("/orders/api/reload").status_code == 403
            client.post("/logout")

        login(client, "head", "headpass")
        (root / "topics" / "new.md").write_text(
            "---\nтема: \"Новая тема\"\nприказы: [\"2025-101\"]\n"
            "статус: черновик\n---\n\n## Раздел\n\nТекст.\n",
            encoding="utf-8",
        )
        response = client.post("/orders/api/reload")
        assert response.status_code == 200
        assert response.json()["topics"] == 3


class TestAsk:
    def test_empty_question_is_400(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")
        assert client.post("/orders/ask", json={"question": "   "}).status_code == 400

    def test_ask_returns_checked_answer(self, orders_env):
        client, fake, _ = orders_env
        login(client, "doc", "docpass")
        response = client.post("/orders/ask", json={"question": "целевой гемоглобин"})
        assert response.status_code == 200
        body = response.json()
        assert body["в_корпусе"] is True
        assert body["цитат_ок"] == 1
        assert body["цитат_битых"] == 0
        assert fake.calls == 1

    def test_bad_llm_json_is_502(self, orders_env):
        client, fake, _ = orders_env
        fake.content = "не JSON"
        login(client, "doc", "docpass")
        response = client.post("/orders/ask", json={"question": "целевой гемоглобин"})
        assert response.status_code == 502
        assert "ответ" in response.json()["detail"].lower()


class TestHistory:
    def test_every_ask_is_recorded_with_usage_and_citations(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")
        assert client.post(
            "/orders/ask", json={"question": "целевой гемоглобин"}
        ).status_code == 200

        response = client.get("/orders/api/history")
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 1
        item = data["items"][0]
        assert item["question"] == "целевой гемоглобин"
        assert item["in_corpus"] is True
        assert item["defect"] is False
        assert item["prompt_tokens"] == 10
        assert item["completion_tokens"] == 5
        assert item["cost_rub"] == pytest.approx(0.1)
        assert item["latency_ms"] is not None
        assert item["model"] and item["provider"] == "venice"
        assert item["employee"] == "Тестов doc"
        assert item["citations"][0]["цитата"]
        assert item["citations"][0]["цитата_проверена"] is True

    def test_refusal_is_recorded_as_in_corpus_false(self, orders_env):
        client, fake, _ = orders_env
        login(client, "doc", "docpass")
        response = client.post(
            "/orders/ask", json={"question": "совершенно неизвестный термин"}
        )
        assert response.status_code == 200
        assert fake.calls == 0
        item = client.get("/orders/api/history").json()["items"][0]
        assert item["in_corpus"] is False
        assert item["answer"] == "В корпусе ответа нет."
        assert item["error"] is None
        assert item["cost_rub"] is None
        assert item["citations"] == []

    def test_llm_json_error_is_recorded_even_though_api_returns_502(self, orders_env):
        client, fake, _ = orders_env
        fake.content = "не JSON"
        login(client, "doc", "docpass")
        response = client.post(
            "/orders/ask", json={"question": "целевой гемоглобин"}
        )
        assert response.status_code == 502
        item = client.get("/orders/api/history").json()["items"][0]
        assert item["in_corpus"] is False
        assert item["error"]
        assert item["answer"] == ""
        assert item["prompt_tokens"] == 10
        assert item["cost_rub"] == pytest.approx(0.1)

    def test_comment_is_stored_and_filters_work(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")
        assert client.post(
            "/orders/ask", json={"question": "целевой гемоглобин"}
        ).status_code == 200
        item = client.get("/orders/api/history").json()["items"][0]
        answer_id = item["id"]

        bad = client.post(
            f"/orders/api/history/{answer_id}/comments",
            json={"text": "   ", "mark": ""},
        )
        assert bad.status_code == 400
        bad_mark = client.post(
            f"/orders/api/history/{answer_id}/comments",
            json={"text": "Текст", "mark": "неизвестно"},
        )
        assert bad_mark.status_code == 400
        assert client.post(
            "/orders/api/history/99999/comments",
            json={"text": "Текст", "mark": ""},
        ).status_code == 404
        assert client.get("/orders/api/history/99999").status_code == 404

        first = client.post(
            f"/orders/api/history/{answer_id}/comments",
            json={"text": "Ответ неточный", "mark": "неточно"},
        )
        assert first.status_code == 200
        assert first.json()["comment"]["mark"] == "неточно"
        second = client.post(
            f"/orders/api/answers/{answer_id}/comments",
            json={"text": "Это ошибка", "mark": "ошибка"},
        )
        assert second.status_code == 200

        item = client.get("/orders/api/history").json()["items"][0]
        assert item["comment_count"] == 2
        assert item["last_mark"] == "ошибка"
        assert [c["text"] for c in item["comments"]] == [
            "Ответ неточный",
            "Это ошибка",
        ]
        assert item["comments"][0]["employee"] == "Тестов doc"
        assert item["last_mark"] == item["comments"][-1]["mark"]

        assert client.get(
            "/orders/api/history", params={"has_comments": "true"}
        ).json()["total"] == 1
        assert client.get(
            "/orders/api/history", params={"mark": "ошибка"}
        ).json()["total"] == 1
        assert client.get(
            "/orders/api/history", params={"mark": "ok"}
        ).json()["total"] == 0
        assert client.get("/orders/api/history", params={"employee_id": 99999}).json()[
            "total"
        ] == 0
        assert client.get(
            "/orders/api/history", params={"date_from": "2999-01-01"}
        ).json()["total"] == 0

    def test_statistics_endpoint_returns_month_and_sums(self, orders_env):
        client, _, _ = orders_env
        login(client, "doc", "docpass")
        assert client.post(
            "/orders/ask", json={"question": "целевой гемоглобин"}
        ).status_code == 200
        item = client.get("/orders/api/history").json()["items"][0]
        month = item["created_at"][:7]

        response = client.get("/orders/api/stats", params={"month": month})
        assert response.status_code == 200
        stats = response.json()
        assert stats["month"] == month
        assert stats["questions"] == 1
        assert stats["unique_employees"] == 1
        assert stats["cost_total"] == pytest.approx(0.1)
        assert stats["cost_avg"] == pytest.approx(0.1)
        assert stats["prompt_tokens"] == 10
        assert stats["completion_tokens"] == 5
        assert stats["by_day"][0]["date"] == item["created_at"][:10]
        assert stats["by_employee"][0]["questions"] == 1
        assert client.get("/orders/api/statistics", params={"month": month}).status_code == 200

    def test_statistics_rejects_bad_month(self, orders_env):
        client, _, _ = orders_env
        login(client, "head", "headpass")
        assert client.get("/orders/api/stats", params={"month": "2026-13"}).status_code == 400
        assert client.get("/orders/api/stats", params={"month": "декабрь"}).status_code == 400

    def test_history_still_requires_curate(self, orders_env):
        client, _, _ = orders_env
        # У медсестры нет orders.read — 403; у врача без гранта тоже.
        login(client, "plain", "plainpass")
        assert client.get("/orders/api/history").status_code == 403
        assert client.get("/orders/api/stats").status_code == 403
        assert client.post(
            "/orders/api/history/1/comments", json={"text": "Текст"}
        ).status_code == 403
