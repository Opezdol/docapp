"""HTTP-тесты модуля «Инвентаризация»: права, картотека, справочники (ADR-0041)."""

import pytest
from fastapi.testclient import TestClient

from docapp.auth.passwords import hash_password
from docapp.domain.employee import DOCTOR, HEAD, HEAD_NURSE, NURSE, Employee
from docapp.people.store import SqliteEmployeeStore
from docapp.web.app import create_app


def _seed(db_path) -> dict:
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
def client(tmp_path):
    db_path = tmp_path / "web.db"
    _seed(db_path)
    app = create_app(db_path=db_path, secret="test-secret")
    with TestClient(app, follow_redirects=False) as c:
        yield c


def _login(client, login, password):
    r = client.post("/login", data={"login": login, "password": password})
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    return r


def _service(client):
    return client.app.state.containers["inventory"].service


def _defaults(client) -> dict:
    """id категории «ИВЛ» и локации «Склад» из стартовых справочников."""
    service = _service(client)
    category = next(c for c in service.list_categories() if c.name == "ИВЛ")
    location = next(l for l in service.list_locations() if l.kind == "storage")
    return {"category_id": str(category.id), "location_id": str(location.id)}


def _item_form(client, **overrides) -> dict:
    data = {
        "inv_number": "0012345",
        "serial_number": "SN-100",
        "name": "Аппарат наркозно-дыхательный",
        "model": "Prima",
        "year": "2020",
        "commissioned_at": "2021-03-15",
        "note": "",
    }
    data.update(_defaults(client))
    data.update(overrides)
    return data


def _create_item(client, **overrides) -> int:
    r = client.post("/inventory/items", data=_item_form(client, **overrides))
    assert r.status_code == 303, r.text
    item_id = int(r.headers["location"].rstrip("/").split("/")[-1])
    return item_id


class TestAccess:
    def test_requires_login(self, client):
        r = client.get("/inventory", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/login"

    def test_doctor_has_no_access_and_no_menu(self, client):
        _login(client, "ivanov", "secret")
        assert client.get("/inventory").status_code == 403
        assert "Инвентаризация" not in client.get("/").text

    def test_nurse_sees_section_and_views_card_file(self, client):
        _login(client, "anna", "anna_pass")
        page = client.get("/")
        assert "Инвентаризация" in page.text
        assert 'href="/inventory"' in page.text
        assert client.get("/inventory").status_code == 200
        items = client.get("/inventory/items")
        assert items.status_code == 200
        assert "Добавить аппарат" not in items.text
        assert client.get("/inventory/locations").status_code == 200
        assert client.get("/inventory/categories").status_code == 200

    def test_nurse_cannot_manage(self, client):
        _login(client, "anna", "anna_pass")
        assert client.get("/inventory/items/new").status_code == 403
        assert client.post("/inventory/items", data=_item_form(client)).status_code == 403
        assert client.get("/inventory/locations/new").status_code == 403
        assert client.post("/inventory/locations", data={"kind": "or"}).status_code == 403
        assert client.post("/inventory/categories", data={"name": "УЗИ"}).status_code == 403
        assert client.post("/inventory/locations/1/archive").status_code == 403

    def test_head_nurse_and_head_can_manage(self, client):
        for login, password in (("elena", "elena_pass"), ("petrov", "pass123")):
            client.cookies.clear()
            _login(client, login, password)
            assert "Инвентаризация" in client.get("/").text
            assert client.get("/inventory/items/new").status_code == 200
            assert "Добавить аппарат" in client.get("/inventory/items").text


class TestCreateAndCard:
    def test_create_item_and_see_card(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        card = client.get(f"/inventory/items/{item_id}")
        assert card.status_code == 200
        for text in (
            "Аппарат наркозно-дыхательный",
            "0012345",
            "SN-100",
            "ИВЛ",
            "Prima",
            "2020",
            "15.03.2021",
            "Склад",
            "В работе",
            "Аппарат заведён",
        ):
            assert text in card.text, text

    def test_create_form_has_fields(self, client):
        _login(client, "elena", "elena_pass")
        page = client.get("/inventory/items/new")
        assert page.status_code == 200
        for name in (
            "inv_number", "serial_number", "name", "category_id", "model",
            "year", "commissioned_at", "location_id", "note",
        ):
            assert f'name="{name}"' in page.text, name

    def test_invalid_form_keeps_values_and_shows_error(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/inventory/items",
            data=_item_form(client, serial_number="", inv_number="777-SAVED"),
        )
        assert r.status_code == 400
        assert "Заполните поле «Заводской номер»" in r.text
        assert "777-SAVED" in r.text
        assert _service(client).list_items(q="777-SAVED") == []

    def test_duplicate_inventory_number_is_shown(self, client):
        _login(client, "elena", "elena_pass")
        _create_item(client, inv_number="DUP-1", serial_number="SN-A")
        r = client.post(
            "/inventory/items",
            data=_item_form(client, inv_number="dup-1", serial_number="SN-B"),
        )
        assert r.status_code == 400
        assert "уже есть" in r.text
        assert len(_service(client).list_items()) == 1

    def test_edit_item_and_history(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        room = client.post(
            "/inventory/locations",
            data={
                "kind": "or", "number": "14", "base": "Таймырская",
                "building": "экстренное крыло", "floor": "2", "profile": "Травма 1",
                "name": "",
            },
        )
        assert room.status_code == 303
        location = next(
            loc for loc in _service(client).list_locations() if loc.number == "14"
        )
        form = _item_form(
            client, model="Prima Plus", location_id=str(location.id)
        )
        r = client.post(f"/inventory/items/{item_id}/edit", data=form)
        assert r.status_code == 303
        assert r.headers["location"] == f"/inventory/items/{item_id}"
        card = client.get(f"/inventory/items/{item_id}")
        assert "Prima Plus" in card.text
        assert "Таймырская · №14 · Травма 1 (экстренное крыло, 2 этаж)" in card.text
        assert "Изменён: модель" in card.text
        assert "Перемещён: Склад → Таймырская · №14 · Травма 1" in card.text

    def test_edit_errors_rerender(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        r = client.post(
            f"/inventory/items/{item_id}/edit",
            data=_item_form(client, year="1500"),
        )
        assert r.status_code == 400
        assert "Год выпуска" in r.text

    def test_token_redirects_to_card(self, client):
        _login(client, "anna", "anna_pass")
        # Создаём аппарат через сервис от имени старшей (как если бы он был заведён).
        service = _service(client)
        ids = _defaults(client)
        item = service.create_item(
            3,
            inv_number="TOK-1", serial_number="SN-T", name="Инфузомат",
            category_id=int(ids["category_id"]), location_id=int(ids["location_id"]),
        )
        r = client.get(f"/inventory/i/{item.token}")
        assert r.status_code == 303
        assert r.headers["location"] == f"/inventory/items/{item.id}"

    def test_unknown_token_redirects_with_flash(self, client):
        _login(client, "anna", "anna_pass")
        r = client.get("/inventory/i/NOSUCHTOKEN")
        assert r.status_code == 303
        assert r.headers["location"] == "/inventory/items"
        page = client.get("/inventory/items")
        assert "Аппарат с таким кодом не найден" in page.text


class TestListAndFilters:
    def test_search_and_filters(self, client):
        _login(client, "elena", "elena_pass")
        first = _create_item(client, inv_number="100", serial_number="SN-AAA", name="Инфузомат", model="Fresenius")
        _create_item(
            client, inv_number="200", serial_number="SN-BBB",
            name="Дефибриллятор", model="Cardiolife",
            category_id=str(next(c.id for c in _service(client).list_categories() if c.name == "Дефибриллятор")),
        )
        page = client.get("/inventory/items", params={"q": "дефибр"})
        assert "№ 200" in page.text
        assert "№ 100" not in page.text
        page = client.get("/inventory/items", params={"q": "sn-aaa"})
        assert "№ 100" in page.text
        assert "№ 200" not in page.text
        page = client.get("/inventory/items", params={"status": "repair"})
        assert "Аппаратов не найдено" in page.text
        room = _service(client).add_location(kind="or", number="1", base="Ленская")
        client.post(
            f"/inventory/items/{first}/edit",
            data=_item_form(client, inv_number="100", serial_number="SN-AAA",
                            name="Инфузомат", location_id=str(room.id)),
        )
        page = client.get("/inventory/items", params={"location": room.id})
        assert "№ 100" in page.text
        assert "№ 200" not in page.text


class TestLocationsApi:
    def test_add_edit_archive_restore(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "number": "14", "base": "Таймырская",
                  "building": "экстренное крыло", "floor": "2",
                  "profile": "Травма 1", "name": ""},
        )
        assert r.status_code == 303
        page = client.get("/inventory/locations")
        assert "Таймырская · №14 · Травма 1 (экстренное крыло, 2 этаж)" in page.text
        location = next(loc for loc in _service(client).list_locations() if loc.number == "14")

        # Дубль той же операционной — ошибка формы.
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "number": "14", "base": "Таймырская", "name": ""},
        )
        assert r.status_code == 400
        assert "уже есть в справочнике" in r.text

        r = client.post(
            f"/inventory/locations/{location.id}/edit",
            data={"kind": "or", "number": "14", "base": "Таймырская",
                  "building": "экстренное крыло", "floor": "2",
                  "profile": "Урология 1", "name": ""},
        )
        assert r.status_code == 303
        assert "Таймырская · №14 · Урология 1" in client.get("/inventory/locations").text

        r = client.post(f"/inventory/locations/{location.id}/archive")
        assert r.status_code == 303
        page = client.get("/inventory/locations")
        assert "в архиве" in page.text
        assert _service(client).get_location(location.id).active is False

        r = client.post(f"/inventory/locations/{location.id}/restore")
        assert r.status_code == 303
        assert "в архиве" not in client.get("/inventory/locations").text

    def test_add_non_room_location(self, client):
        _login(client, "petrov", "pass123")
        r = client.post(
            "/inventory/locations",
            data={"kind": "storage", "name": "Склад расходников", "number": "",
                  "base": "", "building": "", "floor": "", "profile": ""},
        )
        assert r.status_code == 303
        assert "Склад расходников" in client.get("/inventory/locations").text

    def test_archive_blocked_while_items_here(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        room = _service(client).add_location(kind="or", number="7", base="Ленская")
        client.post(
            f"/inventory/items/{item_id}/edit",
            data=_item_form(client, location_id=str(room.id)),
        )
        r = client.post(f"/inventory/locations/{room.id}/archive")
        assert r.status_code == 303
        page = client.get("/inventory/locations")
        assert "числится аппаратов: 1" in page.text
        assert _service(client).get_location(room.id).active is True

    def test_invalid_location_form(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "number": "", "base": "Ленская", "name": ""},
        )
        assert r.status_code == 400
        assert "Укажите номер операционной" in r.text


class TestCategoriesApi:
    def test_add_rename_hide_restore(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post("/inventory/categories", data={"name": "УЗИ"})
        assert r.status_code == 303
        page = client.get("/inventory/categories")
        assert "УЗИ" in page.text
        category = next(c for c in _service(client).list_categories() if c.name == "УЗИ")

        r = client.post("/inventory/categories", data={"name": "узи"})
        assert r.status_code == 400
        assert "уже есть" in r.text

        r = client.post(f"/inventory/categories/{category.id}", data={"name": "УЗИ-аппараты"})
        assert r.status_code == 303
        assert "УЗИ-аппараты" in client.get("/inventory/categories").text

        r = client.post(f"/inventory/categories/{category.id}/toggle")
        assert r.status_code == 303
        page = client.get("/inventory/categories")
        assert "скрыта" in page.text
        assert all(c.id != category.id for c in _service(client).list_categories())

        r = client.post(f"/inventory/categories/{category.id}/toggle")
        assert r.status_code == 303
        assert any(c.id == category.id for c in _service(client).list_categories())

    def test_hidden_category_not_in_new_item_form(self, client):
        _login(client, "elena", "elena_pass")
        category = _service(client).add_category("УЗИ")
        client.post(f"/inventory/categories/{category.id}/toggle")
        # Забираем flash-сообщение о скрытии, чтобы не искать «УЗИ» в нём.
        client.get("/inventory/categories")
        page = client.get("/inventory/items/new")
        assert "УЗИ" not in page.text
        assert f'value="{category.id}"' not in page.text


class TestOverview:
    def test_overview_shows_counts(self, client):
        _login(client, "elena", "elena_pass")
        _create_item(client)
        page = client.get("/inventory")
        assert "Инвентаризация" in page.text
        assert "Картотека" in page.text
        assert "Добавить аппарат" in page.text
        assert "В работе" in page.text
