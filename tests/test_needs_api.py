"""HTTP-тесты модуля `needs` («Потребности»): роли, заявки, доска, отчёты (T6).

Сотрудники сидятся как в tests/test_web.py (SqliteEmployeeStore + хеши
паролей), вход — POST /login. Каталог и БД «Потребностей» — временные
временная БД и каталог (NEEDS_CATALOG), чтобы не зависеть от seed-файла.
Неделя во всех запросах фиксированная (WEEK), чтобы тесты не зависели
от даты запуска. Заявки раздельные по разделу (category).
"""

import pytest
from fastapi.testclient import TestClient

from docapp.auth.passwords import hash_password
from docapp.domain.employee import DOCTOR, HEAD, HEAD_NURSE, NURSE, Employee
from docapp.needs.catalog import CATEGORY_MEDICAMENTS, CATEGORY_SOLUTIONS
from docapp.people.store import SqliteEmployeeStore
from docapp.web.app import create_app

#: Фиксированная неделя (понедельник) для всех запросов тестов.
WEEK = "2026-08-10"

SOL = CATEGORY_SOLUTIONS
MED = CATEGORY_MEDICAMENTS

#: Временный каталог: две базы по две точки, группы с особой «Растворы».
CATALOG_YAML = """\
bases:
  Ленская: [травма, урология]
  Таймырская: [экстренная, гной]

groups:
  Неспецифика:
    Атропин: амп
    Дексаметазон: амп
  Растворы:
    Физ 200/250: фл
    Рингер: фл
"""


def _seed(db_path) -> dict:
    """Врач, медсестра, старшая сестра и заведующий — с логинами и паролями."""
    with SqliteEmployeeStore(db_path) as es:
        doctor = es.add(
            Employee(
                last_name="Иванов", first_name="Иван", middle_name="Иванович",
                role=DOCTOR, login="ivanov", password_hash=hash_password("secret"),
            )
        )
        nurse = es.add(
            Employee(
                last_name="Сидорова", first_name="Анна", middle_name="Петровна",
                role=NURSE, login="anna", password_hash=hash_password("anna_pass"),
            )
        )
        head_nurse = es.add(
            Employee(
                last_name="Орлова", first_name="Елена", middle_name="Викторовна",
                role=HEAD_NURSE, login="elena", password_hash=hash_password("elena_pass"),
            )
        )
        head = es.add(
            Employee(
                last_name="Петров", first_name="Пётр",
                role=HEAD, login="petrov", password_hash=hash_password("pass123"),
            )
        )
    return {
        "doctor_id": doctor.id,
        "nurse_id": nurse.id,
        "head_nurse_id": head_nurse.id,
        "head_id": head.id,
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Приложение с временными БД: свои needs.db/catalog.yaml, консультант в tmp."""
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(CATALOG_YAML, encoding="utf-8")
    monkeypatch.setenv("NEEDS_CATALOG", str(catalog))
    # «Чат» — тоже во временный каталог, чтобы не трогать data/wiki
    db_path = tmp_path / "web.db"
    _seed(db_path)
    app = create_app(db_path=db_path, secret="test-secret")
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _login(client, login, password):
    """Войти; возвращает ответ POST /login (ожидается 303 на /)."""
    r = client.post("/login", data={"login": login, "password": password})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    return r


class TestNeedsPage:
    def test_requires_login(self, client):
        r = client.get("/needs", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/login"

    def test_role_access(self, client):
        # врач — 403 везде (ADR-11)
        _login(client, "ivanov", "secret")
        assert client.get("/needs").status_code == 403
        client.post("/logout")
        # медсестра — 200
        _login(client, "anna", "anna_pass")
        r = client.get("/needs")
        assert r.status_code == 200
        assert "Потребности" in r.text
        client.post("/logout")
        # старшая сестра — 200
        _login(client, "elena", "elena_pass")
        assert client.get("/needs").status_code == 200
        client.post("/logout")
        # заведующий — 200
        _login(client, "petrov", "pass123")
        assert client.get("/needs").status_code == 200


class TestCatalog:
    def test_catalog_for_nurse(self, client):
        _login(client, "anna", "anna_pass")
        r = client.get("/needs/api/catalog")
        assert r.status_code == 200
        data = r.json()
        assert set(data["bases"]) == {"Ленская", "Таймырская"}
        assert data["bases"]["Ленская"] == ["травма", "урология"]
        assert data["groups"]["Неспецифика"]["Атропин"] == "амп"
        assert data["groups"]["Растворы"]["Рингер"] == "фл"

    def test_catalog_forbidden_for_doctor(self, client):
        _login(client, "ivanov", "secret")
        assert client.get("/needs/api/catalog").status_code == 403


class TestClosedSections:
    def test_nurse_sees_closed_sections(self, client):
        # изначально закрытых разделов нет
        _login(client, "anna", "anna_pass")
        r = client.get("/needs/api/closed", params={"week": WEEK})
        assert r.status_code == 200
        assert r.json()["closed"] == []
        client.post("/logout")

        # старшая закрывает растворы Ленской
        _login(client, "elena", "elena_pass")
        r = client.post("/needs/api/close", json={"base": "Ленская", "category": SOL, "week": WEEK})
        assert r.status_code == 200
        client.post("/logout")

        # медсестра сразу видит закрытый раздел (без доски и 409)
        _login(client, "anna", "anna_pass")
        r = client.get("/needs/api/closed", params={"week": WEEK})
        assert r.status_code == 200
        assert {"base": "Ленская", "category": SOL} in r.json()["closed"]

    def test_closed_forbidden_for_doctor(self, client):
        _login(client, "ivanov", "secret")
        assert client.get("/needs/api/closed", params={"week": WEEK}).status_code == 403


class TestPointsStatus:
    def test_points_status_from_nurse_perspective(self, client):
        # медсестра: изначально у всех точек статус none
        _login(client, "anna", "anna_pass")
        r = client.get("/needs/api/points", params={"category": MED, "week": WEEK})
        assert r.status_code == 200
        pts = {p["point"]: p["status"] for p in r.json()["points"]}
        assert set(pts) == {"травма", "урология", "экстренная", "гной"}
        assert all(s == "none" for s in pts.values())

        # черновик → draft; отправка → sent
        client.post("/needs/api/request", json={
            "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
            "lines": [{"item": "Атропин", "qty": 2}],
        })
        pts = {p["point"]: p["status"] for p in client.get(
            "/needs/api/points", params={"category": MED, "week": WEEK}).json()["points"]}
        assert pts["травма"] == "draft"
        assert pts["урология"] == "none"
        client.post("/needs/api/request/submit", json={
            "base": "Ленская", "point": "травма", "category": MED, "week": WEEK})
        pts = {p["point"]: p["status"] for p in client.get(
            "/needs/api/points", params={"category": MED, "week": WEEK}).json()["points"]}
        assert pts["травма"] == "sent"
        client.post("/logout")

        # старшая: чужой отправленный виден (sent), чужой черновик скрыт (none)
        _login(client, "elena", "elena_pass")
        client.post("/needs/api/request", json={
            "base": "Ленская", "point": "урология", "category": MED, "week": WEEK,
            "lines": [{"item": "Атропин", "qty": 1}],
        })
        client.post("/needs/api/request/submit", json={
            "base": "Ленская", "point": "урология", "category": MED, "week": WEEK})
        client.post("/needs/api/request", json={
            "base": "Таймырская", "point": "экстренная", "category": MED, "week": WEEK,
            "lines": [{"item": "Атропин", "qty": 1}],
        })  # черновик старшей — не отправлен
        client.post("/logout")

        _login(client, "anna", "anna_pass")
        pts = {p["point"]: p["status"] for p in client.get(
            "/needs/api/points", params={"category": MED, "week": WEEK}).json()["points"]}
        assert pts["травма"] == "sent"       # свой отправленный
        assert pts["урология"] == "sent"     # чужой отправленный виден
        assert pts["экстренная"] == "draft"  # чужой черновик виден: черновик общий (ADR-0036)

    def test_points_forbidden_for_doctor(self, client):
        _login(client, "ivanov", "secret")
        assert client.get("/needs/api/points", params={"category": MED, "week": WEEK}).status_code == 403


class TestRequests:
    def test_save_request_with_snapshots(self, client):
        _login(client, "anna", "anna_pass")
        # медикаменты
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская",
                "point": "травма",
                "category": MED,
                "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 5}],
            },
        )
        assert r.status_code == 200
        req = r.json()["request"]
        assert req["base"] == "Ленская"
        assert req["point"] == "травма"
        assert req["week_start"] == WEEK
        assert req["category"] == MED
        assert req["status"] == "draft"
        nurse = client.app.state.employees.get_by_login("anna")
        assert req["author_id"] == nurse.id
        lines = {line["item"]: line for line in req["lines"]}
        assert lines["Атропин"]["unit"] == "амп"
        assert lines["Атропин"]["grp"] == "Неспецифика"
        assert lines["Атропин"]["qty"] == 5

        # растворы — отдельная заявка
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская",
                "point": "травма",
                "category": SOL,
                "week": WEEK,
                "lines": [{"item": "Физ 200/250", "qty": 3}],
            },
        )
        assert r.status_code == 200
        req = r.json()["request"]
        assert req["category"] == SOL
        lines = {line["item"]: line for line in req["lines"]}
        assert lines["Физ 200/250"]["unit"] == "фл"
        assert lines["Физ 200/250"]["grp"] == "Растворы"

    def test_missing_category_returns_400(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request",
            json={"base": "Ленская", "point": "травма", "lines": [{"item": "Атропин", "qty": 1}]},
        )
        assert r.status_code == 400

    def test_save_mixed_section_returns_400(self, client):
        """Растворы-заявка с медикамент-строкой — 400 (валидация раздела)."""
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская",
                "point": "травма",
                "category": SOL,
                "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 1}],
            },
        )
        assert r.status_code == 400

    def test_doctor_cannot_save(self, client):
        _login(client, "ivanov", "secret")
        r = client.post(
            "/needs/api/request",
            json={"base": "Ленская", "point": "травма", "category": MED, "lines": [{"item": "Атропин", "qty": 1}]},
        )
        assert r.status_code == 403

    def test_shared_draft_editable_sent_locked_and_revert(self, client):
        """Занятая точка: состав виден, править нельзя; старшая открывает (ADR-0038)."""
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        assert r.status_code == 200
        client.post("/logout")

        # вторая медсестра
        other = Employee(
            last_name="Козлова", first_name="Мария", role=NURSE,
            login="masha", password_hash=hash_password("masha_pass"),
        )
        client.app.state.employees.add(other)
        _login(client, "masha", "masha_pass")
        # состав чужого черновика виден, но править нельзя
        r = client.get(
            "/needs/api/request",
            params={"base": "Ленская", "point": "травма", "category": MED, "week": WEEK},
        )
        assert r.status_code == 200
        assert r.json()["status"] == "draft"
        assert r.json()["can_edit"] is False
        anna = client.app.state.employees.get_by_login("anna")
        assert r.json()["author_id"] == anna.id
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 9}],
            },
        )
        assert r.status_code == 403
        # сетка точек: точка помечена «занята» с фамилией автора
        r = client.get("/needs/api/points", params={"category": MED, "week": WEEK})
        cell = [p for p in r.json()["points"]
                if p["base"] == "Ленская" and p["point"] == "травма"][0]
        assert cell["status"] == "draft"
        assert cell["can_edit"] is False
        assert cell["author_name"] == "Сидорова Анна Петровна"
        assert cell["opened"] is False
        # открыть точку сестра не может
        r = client.post(
            "/needs/api/open-point",
            json={"base": "Ленская", "point": "травма", "week": WEEK},
        )
        assert r.status_code == 403
        client.post("/logout")

        # старшая открывает точку — и сестра дополняет чужой черновик
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/needs/api/open-point",
            json={"base": "Ленская", "point": "травма", "week": WEEK},
        )
        assert r.status_code == 200
        assert r.json()["opened"] is True
        client.post("/logout")

        _login(client, "masha", "masha_pass")
        r = client.get(
            "/needs/api/request",
            params={"base": "Ленская", "point": "травма", "category": MED, "week": WEEK},
        )
        assert r.json()["can_edit"] is True
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 4}, {"item": "Дексаметазон", "qty": 1}],
            },
        )
        assert r.status_code == 200
        assert len(r.json()["request"]["lines"]) == 2
        # сохранение «забрало» точку: отметка снята, а авторство перешло к Марии
        r = client.get("/needs/api/points", params={"category": MED, "week": WEEK})
        cell = [p for p in r.json()["points"]
                if p["base"] == "Ленская" and p["point"] == "травма"][0]
        assert cell["opened"] is False
        assert cell["can_edit"] is True          # точка теперь её (ADR-0039)
        assert cell["author_name"] == "Козлова Мария"
        client.post("/logout")

        # прежняя сестра точку уже не правит — нужен новый открыв от старшей
        _login(client, "anna", "anna_pass")
        r = client.get("/needs/api/points", params={"category": MED, "week": WEEK})
        cell = [p for p in r.json()["points"]
                if p["base"] == "Ленская" and p["point"] == "травма"][0]
        assert cell["can_edit"] is False

    def test_closed_week_blocks_save(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post("/needs/api/close", json={"base": "Ленская", "category": MED, "week": WEEK})
        assert r.status_code == 200
        client.post("/logout")

        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        assert r.status_code == 409


class TestBoard:
    def _seed_board(self, client):
        """Заявка медсестры (отправленная) на травме в разделе медикаментов."""
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "травма", "category": MED, "week": WEEK},
        )
        client.post("/logout")

    def test_board_for_head_nurse(self, client):
        self._seed_board(client)
        _login(client, "elena", "elena_pass")
        r = client.get("/needs/api/board", params={"week": WEEK})
        assert r.status_code == 200
        cells = {(c["base"], c["point"], c["category"]): c for c in r.json()["board"]}
        # все точки обеих баз × два раздела
        assert len(cells) == 8
        # отправленная медикаменты-заявка
        sent = cells[("Ленская", "травма", MED)]
        assert sent["status"] == "sent"
        assert sent["author_name"] == "Сидорова Анна Петровна"
        assert sent["is_closed"] is False
        # тот же раздел на другой точке — пусто
        assert cells[("Ленская", "урология", MED)]["status"] == "none"
        assert cells[("Ленская", "урология", MED)]["author_name"] is None
        # растворы той же точки — пусто
        assert cells[("Ленская", "травма", SOL)]["status"] == "none"
        assert cells[("Таймырская", "экстренная", MED)]["is_closed"] is False

    def test_board_forbidden_for_nurse(self, client):
        _login(client, "anna", "anna_pass")
        assert client.get("/needs/api/board").status_code == 403


class TestCloseReopen:
    def test_close_returns_unsent_points(self, client):
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        client.post("/logout")

        _login(client, "elena", "elena_pass")
        r = client.post("/needs/api/close", json={"base": "Ленская", "category": MED, "week": WEEK})
        assert r.status_code == 200
        data = r.json()
        assert data["closed"] is True
        # заявка травмы не отправлена — обе точки базы в предупреждении (по разделу)
        assert set(data["unsent_points"]) == {"травма", "урология"}

    def test_close_only_one_section(self, client):
        """Закрытие растворов не трогает медикаменты той же базы (F7)."""
        _login(client, "elena", "elena_pass")
        r = client.post("/needs/api/close", json={"base": "Ленская", "category": SOL, "week": WEEK})
        assert r.status_code == 200
        # растворы закрыты, медикаменты — нет
        board = client.get("/needs/api/board", params={"week": WEEK}).json()["board"]
        cells = {(c["base"], c["category"]): c for c in board}
        assert cells[("Ленская", SOL)]["is_closed"] is True
        assert cells[("Ленская", MED)]["is_closed"] is False

    def test_reopen_after_close(self, client):
        _login(client, "elena", "elena_pass")
        client.post("/needs/api/close", json={"base": "Ленская", "category": MED, "week": WEEK})
        r = client.post("/needs/api/reopen", json={"base": "Ленская", "category": MED, "week": WEEK})
        assert r.status_code == 200
        assert r.json() == {"reopened": True}

    def test_nurse_cannot_close(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post("/needs/api/close", json={"base": "Ленская", "category": MED, "week": WEEK})
        assert r.status_code == 403


class TestReport:
    def _seed_sent_requests(self, client):
        """Отправленные заявки Ленской за WEEK в обоих разделах."""
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": SOL, "week": WEEK,
                "lines": [{"item": "Физ 200/250", "qty": 4}],
            },
        )
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "урология", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 1}],
            },
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "травма", "category": MED, "week": WEEK},
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "травма", "category": SOL, "week": WEEK},
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "урология", "category": MED, "week": WEEK},
        )
        client.post("/logout")

    def test_report_xlsx_for_head_nurse(self, client):
        self._seed_sent_requests(client)
        _login(client, "elena", "elena_pass")
        r = client.get(
            "/needs/report.xlsx",
            params={"base": "Ленская", "category": MED, "week": WEEK},
        )
        assert r.status_code == 200
        assert "spreadsheetml" in r.headers["content-type"]
        assert r.content[:2] == b"PK"  # сигнатура zip/xlsx

    def test_report_xlsx_missing_category_returns_400(self, client):
        _login(client, "elena", "elena_pass")
        r = client.get("/needs/report.xlsx", params={"base": "Ленская", "week": WEEK})
        assert r.status_code == 400

    def test_report_xlsx_forbidden_for_nurse(self, client):
        _login(client, "anna", "anna_pass")
        r = client.get(
            "/needs/report.xlsx",
            params={"base": "Ленская", "category": MED, "week": WEEK},
        )
        assert r.status_code == 403

    def test_report_page_html(self, client):
        self._seed_sent_requests(client)
        _login(client, "elena", "elena_pass")
        r = client.get(
            "/needs/report",
            params={"base": "Ленская", "category": MED, "week": WEEK},
        )
        assert r.status_code == 200
        assert "Отчёт по потребностям" in r.text
        assert "База:" in r.text  # html_table отрендерен через |safe


class TestAnalytics:
    def _seed_sent_request(self, client):
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": MED, "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 2}],
            },
        )
        client.post(
            "/needs/api/request",
            json={
                "base": "Ленская", "point": "травма", "category": SOL, "week": WEEK,
                "lines": [{"item": "Физ 200/250", "qty": 3}],
            },
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "травма", "category": MED, "week": WEEK},
        )
        client.post(
            "/needs/api/request/submit",
            json={"base": "Ленская", "point": "травма", "category": SOL, "week": WEEK},
        )
        client.post("/logout")

    def test_analytics_for_head_nurse(self, client):
        self._seed_sent_request(client)
        _login(client, "elena", "elena_pass")
        r = client.get(
            "/needs/api/analytics",
            params={"from": WEEK, "to": WEEK},
        )
        assert r.status_code == 200
        data = r.json()
        assert "solutions" in data
        assert "groups" in data
        assert data["groups"]["Неспецифика"]["Атропин"]["qty"] == 2
        # особая группа «Растворы» идёт поточково в solutions
        assert data["solutions"]["Физ 200/250"]["ИТОГО"] == 3
        assert data["section"] is None

    def test_analytics_section_filter(self, client):
        self._seed_sent_request(client)
        _login(client, "elena", "elena_pass")
        r = client.get(
            "/needs/api/analytics",
            params={"from": WEEK, "to": WEEK, "section": SOL},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["section"] == SOL
        assert data["groups"] == {}
        assert data["solutions"]["Физ 200/250"]["ИТОГО"] == 3

    def test_analytics_forbidden_for_nurse(self, client):
        _login(client, "anna", "anna_pass")
        r = client.get(
            "/needs/api/analytics",
            params={"from": WEEK, "to": WEEK},
        )
        assert r.status_code == 403


class TestMixedRequest:
    """Общая форма заявки (ADR-0037): строки делятся по разделам на сервере.

    Форма у сестры одна — одно поисковое поле и один список, поэтому клиент не
    называет раздел: сервер берёт группу препарата из каталога и сохраняет обе
    части прежним движком (две заявки, свой отчёт у каждой).
    """

    def test_save_splits_lines_by_catalog_group(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [
                    {"item": "Атропин", "qty": 5},
                    {"item": "Физ 200/250", "qty": 2},
                ],
            },
        )
        assert r.status_code == 200
        reqs = r.json()["requests"]
        assert reqs["solutions"]["category"] == SOL
        assert [l["item"] for l in reqs["solutions"]["lines"]] == ["Физ 200/250"]
        assert reqs["solutions"]["lines"][0]["grp"] == "Растворы"
        assert reqs["medicaments"]["category"] == MED
        assert [l["item"] for l in reqs["medicaments"]["lines"]] == ["Атропин"]

    def test_absent_section_is_not_created(self, client):
        """Позиции только одного раздела — второй заявки не появляется."""
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 3}],
            },
        )
        assert r.status_code == 200
        assert r.json()["requests"]["solutions"] is None
        r = client.get(
            "/needs/api/request",
            params={"base": "Ленская", "point": "травма", "category": SOL, "week": WEEK},
        )
        assert r.status_code == 404

    def test_unknown_item_goes_to_medicaments(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "НетТакогоПрепарата", "qty": 1}],
            },
        )
        assert r.status_code == 200
        assert r.json()["requests"]["medicaments"] is not None
        assert r.json()["requests"]["solutions"] is None

    def test_submit_sends_both_sections_and_warns_with_section(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed/submit",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [
                    {"item": "Атропин", "qty": 0},
                    {"item": "Физ 200/250", "qty": 4},
                ],
            },
        )
        assert r.status_code == 200
        data = r.json()
        assert data["requests"]["solutions"]["status"] == "sent"
        assert data["requests"]["medicaments"]["status"] == "sent"
        assert data["warnings"] == ["«Медикаменты» Атропин: 0"]

    def test_busy_point_blocks_mixed_save_without_partial_write(self, client):
        """Точку ведёт другая сестра — общая форма не пишет ничего (проверка до записи)."""
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 1}],
            },
        )
        client.post("/logout")
        other = Employee(
            last_name="Козлова", first_name="Мария", role=NURSE,
            login="masha", password_hash=hash_password("masha_pass"),
        )
        client.app.state.employees.add(other)
        _login(client, "masha", "masha_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [
                    {"item": "Атропин", "qty": 2},
                    {"item": "Физ 200/250", "qty": 5},
                ],
            },
        )
        assert r.status_code == 403
        # растворы не сохранились «наполовину»: заявки нет вовсе
        r = client.get(
            "/needs/api/request",
            params={"base": "Ленская", "point": "травма", "category": SOL, "week": WEEK},
        )
        assert r.status_code == 404

    def test_empty_lines_refused(self, client):
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={"base": "Ленская", "point": "травма", "week": WEEK, "lines": []},
        )
        assert r.status_code == 400

    def test_mixed_forbidden_for_doctor(self, client):
        _login(client, "ivanov", "secret")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 1}],
            },
        )
        assert r.status_code == 403


    def test_mixed_submit_closes_point_whole(self, client):
        """Только медикаменты в форме — точка всё равно закрыта целиком (ADR-0039)."""
        _login(client, "anna", "anna_pass")
        r = client.post(
            "/needs/api/request/mixed/submit",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 4}],
            },
        )
        assert r.status_code == 200
        data = r.json()["requests"]
        assert data["medicaments"]["status"] == "sent"
        assert data["solutions"]["status"] == "sent"
        assert data["solutions"]["lines"] == []
        client.post("/logout")

        # на доске точка отправлена в обоих разделах, «не отправлено» нет
        _login(client, "elena", "elena_pass")
        board = client.get("/needs/api/board", params={"week": WEEK}).json()["board"]
        statuses = {c["category"]: c["status"] for c in board
                    if c["base"] == "Ленская" and c["point"] == "травма"}
        assert statuses == {"solutions": "sent", "medicaments": "sent"}
        client.post("/logout")

        # другая сестра точку не дополняет — она закрыта целиком
        other = Employee(
            last_name="Козлова", first_name="Мария", role=NURSE,
            login="masha", password_hash=hash_password("masha_pass"),
        )
        client.app.state.employees.add(other)
        _login(client, "masha", "masha_pass")
        r = client.post(
            "/needs/api/request/mixed",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Физ 200/250", "qty": 2}],
            },
        )
        assert r.status_code == 403

    def test_empty_section_report_is_empty_not_broken(self, client):
        """Отчёт по разделу без позиций отдаётся пустым и не падает (ADR-0039)."""
        _login(client, "anna", "anna_pass")
        client.post(
            "/needs/api/request/mixed/submit",
            json={
                "base": "Ленская", "point": "травма", "week": WEEK,
                "lines": [{"item": "Атропин", "qty": 4}],
            },
        )
        client.post("/logout")
        _login(client, "elena", "elena_pass")
        r = client.get(
            "/needs/report", params={"base": "Ленская", "category": SOL, "week": WEEK}
        )
        assert r.status_code == 200
        assert "Атропин" not in r.text
        r = client.get(
            "/needs/report.xlsx", params={"base": "Ленская", "category": SOL, "week": WEEK}
        )
        assert r.status_code == 200
        assert r.content[:2] == b"PK"

class TestCatalogEditor:
    """Редактор препаратов (ADR-0040): страница, формы, «Сейф» вне заявок."""

    def test_page_for_head_nurse_lists_all_groups(self, client):
        _login(client, "elena", "elena_pass")
        page = client.get("/needs/catalog")
        assert page.status_code == 200
        for name in ("Неспецифика", "Остродефицитные", "Медикаменты",
                     "Антибиотики", "Растворы", "Сейф"):
            assert name in page.text

    def test_nurse_and_doctor_forbidden(self, client):
        _login(client, "anna", "anna_pass")
        assert client.get("/needs/catalog").status_code == 403
        assert client.post(
            "/needs/catalog/item", data={"group": "Сейф", "name": "Морфин"}
        ).status_code == 403
        client.post("/logout")
        _login(client, "ivanov", "secret")
        assert client.get("/needs/catalog").status_code == 403

    def test_add_rename_and_delete_item(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/needs/catalog/item",
            data={"group": "Сейф", "name": "Морфин", "unit": "амп"},
        )
        assert r.status_code == 303 and r.headers["location"] == "/needs/catalog"
        full = client.get("/needs/api/catalog", params={"include_safe": "1"}).json()
        assert full["groups"]["Сейф"] == {"Морфин": "амп"}

        # Переименование: новая позиция плюс удаление старой.
        client.post(
            "/needs/catalog/item",
            data={"group": "Сейф", "old_name": "Морфин", "name": "Морфин 1%", "unit": "амп"},
        )
        full = client.get("/needs/api/catalog", params={"include_safe": "1"}).json()
        assert full["groups"]["Сейф"] == {"Морфин 1%": "амп"}

        r = client.post(
            "/needs/catalog/item/delete", data={"group": "Сейф", "name": "Морфин 1%"}
        )
        assert r.status_code == 303
        full = client.get("/needs/api/catalog", params={"include_safe": "1"}).json()
        assert full["groups"]["Сейф"] == {}

    def test_safe_group_hidden_from_request_api(self, client):
        """В заявках сестры «Сейф» нет, в редакторе — есть."""
        _login(client, "elena", "elena_pass")
        client.post(
            "/needs/catalog/item",
            data={"group": "Сейф", "name": "Морфин", "unit": "амп"},
        )
        common = client.get("/needs/api/catalog").json()
        assert "Сейф" not in common["groups"]
        assert "Морфин" not in str(common["groups"])
        full = client.get("/needs/api/catalog", params={"include_safe": "1"}).json()
        assert "Морфин" in full["groups"]["Сейф"]

    def test_changes_are_logged(self, client):
        _login(client, "petrov", "pass123")
        client.post(
            "/needs/catalog/item", data={"group": "Сейф", "name": "Протромплекс", "unit": "фл"}
        )
        audit = client.get("/needs/api/catalog/audit").json()["audit"]
        assert any("Протромплекс" in str(row) for row in audit)
