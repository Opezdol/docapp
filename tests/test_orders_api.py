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
        for role, login, password in (
            (DOCTOR, "doc", "docpass"),
            (HEAD, "head", "headpass"),
            (EDITOR, "editor", "editorpass"),
            (NURSE, "nurse", "nursepass"),
            (HEAD_NURSE, "headnurse", "headnursepass"),
        ):
            store.add(
                Employee(
                    last_name="Тестов",
                    first_name=login,
                    role=role,
                    login=login,
                    password_hash=hash_password(password),
                )
            )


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
    app.state.containers["orders"] = replace(
        container,
        service=OrdersService(OrdersConfig(corpus_dir=root), llm=fake),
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
    def test_doctor_head_editor_can_open_page(self, orders_env, login_name, password):
        client, _, _ = orders_env
        login(client, login_name, password)
        response = client.get("/orders")
        assert response.status_code == 200
        assert "Приказы" in response.text
        assert "Поиск" in response.text
        assert "Темы" in response.text
        assert "/static/orders.js" in response.text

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
