"""HTTP-тесты модуля «Инвентаризация»: права, картотека, метки, регистрация, импорт."""

import re
from datetime import date
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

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
    return int(r.headers["location"].rstrip("/").split("/")[-1])


def _make_batch(client, count=2, copies=2) -> tuple[int, list[str]]:
    r = client.post(
        "/inventory/labels/batches",
        data={"count": str(count), "copies": str(copies)},
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"].startswith("/inventory/labels/batches/")
    batch_id = int(r.headers["location"].rsplit("/", 1)[-1])
    labels_list = _service(client).labels_for_batch(batch_id)
    return batch_id, [label.token for label in labels_list]


def _add_room(client, name="Урология левая", number="49") -> int:
    r = client.post(
        "/inventory/register/locations",
        data={"kind": "or", "name": name, "number": number, "base": ""},
    )
    assert r.status_code == 303, r.text
    location = next(
        loc for loc in _service(client).list_locations()
        if loc.kind == "or" and loc.name == name
    )
    assert location.id is not None
    return location.id


# ── Excel-файл для импорта ────────────────────────────────────────────

XLSX_HEADERS = (
    "Счет (для бухгалтерии)", "Заводской номер", "Инвентарный номер",
    "Номенклатура (наименование)", "Дата поступления:", "Цена",
    "Остаточная стоимость", "Аналитика 4", "Поставщик (наименование)",
    "Номер госконтракта", ".", "", "Примечание",
)

XLSX_ROWS = (
    ("", "SN-1", "710124-6777", "Аппарат наркозно-дыхательный Aisys CS2",
     date(2020, 5, 1), 100, 0, "мед. Оборуд", "", "", ".", "", "Экстренная"),
    ("", "бн", "710124-6778", "Монитор пациента Efficia CM 12",
     date(2021, 6, 2), 200, 0, "мед. Оборуд", "", "", ".", "", ""),
    ("", "", "410136-10674", "Стол анестезиолога",
     date(2022, 1, 1), 50, 0, "мед. Мебель", "", "", ".", "", ""),
    ("", "", "999", "Ноутбук Clevo",
     date(2022, 1, 1), 50, 0, "орг.техника", "", "", ".", "", ""),
)


def _xlsx_bytes(rows=XLSX_ROWS, headers=XLSX_HEADERS) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Картотека"
    sheet.append(list(headers))
    for row in rows:
        sheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _preview(client, data=None, name="k.xlsx"):
    return client.post(
        "/inventory/import/preview",
        files={
            "file": (
                name,
                _xlsx_bytes() if data is None else data,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


def _file_id(html: str) -> str:
    match = re.search(r'name="file_id" value="([0-9a-f]{32})"', html)
    assert match, "в странице предпросмотра нет file_id"
    return match.group(1)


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
        overview = client.get("/inventory")
        assert overview.status_code == 200
        assert "Регистрация оборудования" not in overview.text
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
        assert client.get("/inventory/register").status_code == 403
        assert client.post("/inventory/register/locations", data={"name": "X"}).status_code == 403
        assert client.get("/inventory/labels").status_code == 403
        assert client.post("/inventory/labels/batches", data={"count": "2"}).status_code == 403
        assert client.get("/inventory/import").status_code == 403
        assert _preview(client).status_code == 403

    def test_head_nurse_and_head_can_manage(self, client):
        for login, password in (("elena", "elena_pass"), ("petrov", "pass123")):
            client.cookies.clear()
            _login(client, login, password)
            overview = client.get("/")
            assert "Инвентаризация" in overview.text
            page = client.get("/inventory")
            for text in ("Регистрация оборудования", "Печать QR-меток", "Импорт Excel"):
                assert text in page.text, text
            assert client.get("/inventory/items/new").status_code == 200
            assert client.get("/inventory/register").status_code == 200
            assert client.get("/inventory/labels").status_code == 200
            assert client.get("/inventory/import").status_code == 200


class TestCreateAndCard:
    def test_create_item_and_see_card(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        card = client.get(f"/inventory/items/{item_id}")
        assert card.status_code == 200
        for text in (
            "Аппарат наркозно-дыхательный", "0012345", "SN-100", "ИВЛ", "Prima",
            "2020", "15.03.2021", "Склад", "В работе", "Аппарат заведён",
            "не привязана", "Привязать метку",
        ):
            assert text in card.text, text

    def test_create_item_without_numbers(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client, inv_number="", serial_number="")
        card = client.get(f"/inventory/items/{item_id}")
        assert card.status_code == 200
        assert "Аппарат наркозно-дыхательный" in card.text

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
            data=_item_form(client, name="", inv_number="777-SAVED"),
        )
        assert r.status_code == 400
        assert "Заполните поле «Наименование»" in r.text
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
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "name": "Урология левая", "number": "49",
                  "base": "Таймырская", "building": "экстренное крыло", "floor": "2"},
        )
        assert r.status_code == 303
        location = next(loc for loc in _service(client).list_locations() if loc.number == "49")
        r = client.post(
            f"/inventory/items/{item_id}/edit",
            data=_item_form(client, model="Prima Plus", location_id=str(location.id)),
        )
        assert r.status_code == 303
        assert r.headers["location"] == f"/inventory/items/{item_id}"
        card = client.get(f"/inventory/items/{item_id}")
        assert "Prima Plus" in card.text
        assert "Урология левая · №49 (Таймырская, экстренное крыло, 2 этаж)" in card.text
        assert "Изменён: модель" in card.text
        assert "Перемещён: Склад → Урология левая · №49" in card.text

    def test_edit_errors_rerender(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        r = client.post(
            f"/inventory/items/{item_id}/edit",
            data=_item_form(client, year="1500"),
        )
        assert r.status_code == 400
        assert "Год выпуска" in r.text


class TestListAndFilters:
    def test_search_and_filters(self, client):
        _login(client, "elena", "elena_pass")
        first = _create_item(client, inv_number="100", serial_number="SN-AAA",
                             name="Инфузомат", model="Fresenius")
        _create_item(
            client, inv_number="200", serial_number="SN-BBB",
            name="Дефибриллятор", model="Cardiolife",
            category_id=str(next(c.id for c in _service(client).list_categories()
                                 if c.name == "Дефибриллятор")),
        )
        page = client.get("/inventory/items", params={"q": "дефибр"})
        assert "№ 200" in page.text and "№ 100" not in page.text
        page = client.get("/inventory/items", params={"q": "sn-aaa"})
        assert "№ 100" in page.text and "№ 200" not in page.text
        page = client.get("/inventory/items", params={"status": "repair"})
        assert "Аппаратов не найдено" in page.text
        room = _service(client).add_location(kind="or", name="Урология левая", number="49")
        client.post(
            f"/inventory/items/{first}/edit",
            data=_item_form(client, inv_number="100", serial_number="SN-100",
                            name="Инфузомат", location_id=str(room.id)),
        )
        page = client.get("/inventory/items", params={"location": room.id})
        assert "№ 100" in page.text and "№ 200" not in page.text

    def test_label_filter(self, client):
        _login(client, "elena", "elena_pass")
        labelled = _create_item(client, inv_number="LBL-1", serial_number="S1")
        _create_item(client, inv_number="LBL-2", serial_number="S2")
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, labelled, tokens[0], int(_defaults(client)["location_id"]))
        page = client.get("/inventory/items", params={"label": "bound"})
        assert "LBL-1" in page.text and "LBL-2" not in page.text
        page = client.get("/inventory/items", params={"label": "missing"})
        assert "LBL-2" in page.text and "LBL-1" not in page.text
        page = client.get("/inventory/items")
        assert "без метки" in page.text


class TestLocationsApi:
    def test_add_edit_archive_restore(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "name": "Урология левая", "number": "49",
                  "base": "Таймырская", "building": "экстренное крыло", "floor": "2"},
        )
        assert r.status_code == 303
        page = client.get("/inventory/locations")
        assert "Урология левая · №49 (Таймырская, экстренное крыло, 2 этаж)" in page.text
        location = next(loc for loc in _service(client).list_locations() if loc.number == "49")

        # Дубль номера — ошибка формы.
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "name": "Другая", "number": "49", "base": ""},
        )
        assert r.status_code == 400
        assert "с номером №49 уже есть" in r.text

        r = client.post(
            f"/inventory/locations/{location.id}/edit",
            data={"kind": "or", "name": "Урология правая", "number": "50",
                  "base": "", "building": "", "floor": ""},
        )
        assert r.status_code == 303
        assert "Урология правая · №50" in client.get("/inventory/locations").text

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
                  "base": "", "building": "", "floor": ""},
        )
        assert r.status_code == 303
        assert "Склад расходников" in client.get("/inventory/locations").text

    def test_archive_blocked_while_items_here(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        room = _service(client).add_location(kind="or", name="Травма 1", number="14")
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
            data={"kind": "or", "name": "Урология левая", "number": "", "base": ""},
        )
        assert r.status_code == 400
        assert "Укажите номер операционной" in r.text
        r = client.post(
            "/inventory/locations",
            data={"kind": "or", "name": "", "number": "1", "base": ""},
        )
        assert r.status_code == 400
        assert "Укажите название операционной" in r.text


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


class TestLabels:
    def test_labels_page_and_batch_print(self, client):
        _login(client, "elena", "elena_pass")
        page = client.get("/inventory/labels")
        assert page.status_code == 200
        assert "QR-метки" in page.text
        batch_id, tokens = _make_batch(client, count=3, copies=2)
        assert len(tokens) == 3 and len(set(tokens)) == 3
        batch = _service(client).get_label_batch(batch_id)
        assert batch.copies == 2
        print_page = client.get(f"/inventory/labels/batches/{batch_id}")
        assert print_page.status_code == 200
        html = print_page.text
        assert "QR-метки · партия №" in html
        assert "лист 1 из 1" in html
        assert "<svg" in html and "viewBox=" in html
        for token in tokens:
            assert html.count(token) == 2
        page = client.get("/inventory/labels")
        assert "Партия №" in page.text

    def test_batch_pagination_single_copy(self, client):
        _login(client, "elena", "elena_pass")
        batch_id, tokens = _make_batch(client, count=40, copies=1)
        html = client.get(f"/inventory/labels/batches/{batch_id}").text
        assert "лист 1 из 2" in html and "лист 2 из 2" in html
        assert html.count(tokens[0]) == 1

    def test_invalid_batch(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post("/inventory/labels/batches", data={"count": "0", "copies": "2"})
        assert r.status_code == 303
        assert r.headers["location"] == "/inventory/labels"
        assert "от 1 до 500" in client.get("/inventory/labels").text
        r = client.post("/inventory/labels/batches", data={"count": "5", "copies": "5"})
        assert r.status_code == 303
        assert "Копий на метку" in client.get("/inventory/labels").text

    def test_print_item_label_and_reprint_copies(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        storage = int(_defaults(client)["location_id"])
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, item_id, tokens[0], storage)
        page = client.get(f"/inventory/items/{item_id}/label")
        assert page.status_code == 200
        assert "Метка: Аппарат наркозно-дыхательный" in page.text
        assert page.text.count(tokens[0]) >= 3  # код в подписи и две наклейки
        one = client.get(f"/inventory/items/{item_id}/label", params={"copies": 1})
        assert one.status_code == 200
        assert "копий: 1" in one.text

    def test_print_label_of_unbound_item_redirects(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        r = client.get(f"/inventory/items/{item_id}/label")
        assert r.status_code == 303
        assert r.headers["location"] == f"/inventory/items/{item_id}"
        assert "нет привязанной метки" in client.get(f"/inventory/items/{item_id}").text

    def test_qr_token_routes(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        storage = int(_defaults(client)["location_id"])
        _, tokens = _make_batch(client, count=1, copies=2)
        # Свободная метка: страница «ещё не привязана».
        free = client.get(f"/inventory/i/{tokens[0]}")
        assert free.status_code == 200
        assert "Метка ещё не привязана" in free.text
        assert tokens[0] in free.text
        # Неизвестный код — 404.
        unknown = client.get("/inventory/i/NOSUCH88")
        assert unknown.status_code == 404
        assert "Код не найден" in unknown.text
        # Привязанная метка ведёт в карточку.
        _service(client).bind_label(3, item_id, tokens[0], storage)
        bound = client.get(f"/inventory/i/{tokens[0]}")
        assert bound.status_code == 303
        assert bound.headers["location"] == f"/inventory/items/{item_id}"
        # Медсестра тоже видит карточку по метке.
        client.cookies.clear()
        _login(client, "anna", "anna_pass")
        assert client.get(f"/inventory/i/{tokens[0]}").status_code == 303

    def test_unbind_label_via_card(self, client):
        _login(client, "elena", "elena_pass")
        item_id = _create_item(client)
        storage = int(_defaults(client)["location_id"])
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, item_id, tokens[0], storage)
        r = client.post(f"/inventory/items/{item_id}/unbind-label")
        assert r.status_code == 303
        card = client.get(f"/inventory/items/{item_id}")
        assert "не привязана" in card.text
        assert "Метка отвязана" in card.text
        assert _service(client).lookup_label(tokens[0])[1] is None


class TestRegistration:
    def test_register_page_and_add_location_on_the_fly(self, client):
        _login(client, "elena", "elena_pass")
        page = client.get("/inventory/register")
        assert page.status_code == 200
        assert "Регистрация оборудования" in page.text
        assert "Без выбранной локации" not in page.text
        assert "Выбрать" not in page.text  # выбор локации — клик по ссылке
        assert 'class="inv-loc-link"' in page.text
        assert "Склад" in page.text
        assert "inv-register-search" not in page.text
        room_id = _add_room(client, "Урология левая", "49")
        page = client.get("/inventory/register", params={"location": room_id})
        assert page.status_code == 200
        assert "Урология левая · №49" in page.text
        assert 'href="/inventory/register"' in page.text  # «Сменить»
        assert 'id="inv-register-search"' in page.text
        assert 'name="q"' in page.text
        assert 'name="inv"' not in page.text and 'name="serial"' not in page.text
        assert 'action="/inventory/register/search"' not in page.text
        assert "Найти</button>" in page.text  # только noscript-фолбэк
        assert '<noscript>' in page.text
        # Дубль — flash и возврат.
        r = client.post(
            "/inventory/register/locations",
            data={"kind": "or", "name": "Урология правая", "number": "49", "base": ""},
        )
        assert r.status_code == 303
        page = client.get("/inventory/register")
        assert "уже есть" in page.text

    def test_search_found_and_no_match(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        item_id = _create_item(client, inv_number="710124-6777", serial_number="ASSK-0024")
        page = client.get("/inventory/register", params={"location": room_id, "q": "6777"})
        assert page.status_code == 200
        assert "Найдено: 1" in page.text
        assert f"/inventory/register/{item_id}?location={room_id}" in page.text
        assert "без метки" in page.text
        assert 'id="inv-register-results"' in page.text
        assert 'id="inv-register-create"' in page.text
        page = client.get("/inventory/register", params={"location": room_id, "q": "нет такого"})
        assert "Найдено: 0" in page.text
        assert "Ничего не найдено" in page.text
        assert "Создать новый аппарат" in page.text

    def test_search_by_serial_returns_all_matches(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        _create_item(client, inv_number="A-1", serial_number="271")
        _create_item(client, inv_number="A-2", serial_number="271")
        # Новое объединённое поле и старая ссылка с serial= — оба находят.
        for params in ({"location": room_id, "q": "271"},
                       {"location": room_id, "serial": "271"}):
            page = client.get("/inventory/register", params=params)
            assert "Найдено: 2" in page.text
            assert "A-1" in page.text and "A-2" in page.text

    def test_search_json_requires_manage(self, client):
        r = client.get("/inventory/register/search", params={"location": 1, "q": "1"})
        assert r.status_code == 401
        _login(client, "anna", "anna_pass")
        r = client.get("/inventory/register/search", params={"location": 1, "q": "1"})
        assert r.status_code == 403

    def test_search_json_matches_inv_and_serial(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        first = _create_item(client, inv_number="710124-6777", serial_number="ASSK-0024",
                             name="Первый аппарат")
        second = _create_item(client, inv_number="A-1", serial_number="271")
        _create_item(client, inv_number="A-2", serial_number="271")

        r = client.get("/inventory/register/search", params={"location": room_id, "q": "6777"})
        assert r.status_code == 200
        data = r.json()
        assert data["count"] == 1
        row = data["results"][0]
        assert row["name"] == "Первый аппарат"
        assert row["inv_number"] == "710124-6777"
        assert row["has_label"] is False
        assert row["bind_url"] == f"/inventory/register/{first}?location={room_id}"
        assert row["card_url"] == f"/inventory/items/{first}"
        assert f"/inventory/register/new?location={room_id}&inv=6777" in data["create_url"]

        r = client.get("/inventory/register/search", params={"location": room_id, "q": "271"})
        data = r.json()
        assert data["count"] == 2
        assert sorted(row["serial_number"] for row in data["results"]) == ["271", "271"]

        r = client.get("/inventory/register/search", params={"location": room_id, "q": "assk"})
        assert r.json()["count"] == 1

        r = client.get("/inventory/register/search", params={"location": room_id, "q": ""})
        assert r.status_code == 200 and r.json()["count"] == 0

        r = client.get("/inventory/register/search", params={"location": 9999, "q": "271"})
        assert r.status_code == 400

        # После привязки метки в выдаче — «есть метка» и код.
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, first, tokens[0], int(_defaults(client)["location_id"]))
        r = client.get("/inventory/register/search", params={"location": room_id, "q": "6777"})
        row = r.json()["results"][0]
        assert row["has_label"] is True and row["label_token"] == tokens[0]
        assert row["card_url"] == f"/inventory/items/{first}"
        assert second != first

    def test_bind_label_to_existing_item(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        item_id = _create_item(client, inv_number="710124-6777", serial_number="ASSK-0024")
        _, tokens = _make_batch(client, count=2, copies=2)
        page = client.get(f"/inventory/register/{item_id}", params={"location": room_id})
        assert page.status_code == 200
        assert "Привязать метку" in page.text
        assert "ASSK-0024" in page.text
        assert "data-inv-scan-start" in page.text
        assert 'id="inv-bind-form"' in page.text
        assert 'id="inv-scan-overlay"' in page.text
        assert 'id="inv-scan-confirm-stage"' in page.text
        assert 'form="inv-bind-form"' in page.text
        assert "<select name=\"location_id\"" not in page.text
        assert f'name="location_id" value="{room_id}"' in page.text
        r = client.post(
            f"/inventory/register/{item_id}/bind",
            data={"location_id": str(room_id), "token": tokens[0]},
        )
        assert r.status_code == 303
        assert r.headers["location"] == f"/inventory/register?location={room_id}"
        service = _service(client)
        assert service.item_label(item_id).token == tokens[0]
        assert service.get_item(item_id).location_id == room_id
        card = client.get(f"/inventory/items/{item_id}")
        assert tokens[0] in card.text
        assert "Метка привязана" in card.text
        # Повторно та же страница — уже зарегистрирован, формы нет.
        again = client.get(f"/inventory/register/{item_id}", params={"location": room_id})
        assert "Аппарат уже зарегистрирован" in again.text
        assert f'value="{tokens[0]}"' not in again.text

    def test_bind_token_of_another_item_is_reported(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        first = _create_item(client, inv_number="1", serial_number="S1", name="Первый")
        second = _create_item(client, inv_number="2", serial_number="S2", name="Второй")
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, first, tokens[0], int(_defaults(client)["location_id"]))
        r = client.post(
            f"/inventory/register/{second}/bind",
            data={"location_id": str(room_id), "token": tokens[0]},
        )
        assert r.status_code == 400
        assert "Метка привязана к другому оборудованию" in r.text
        assert "Первый" in r.text
        assert _service(client).item_label(second) is None

    def test_bind_unknown_token_and_wrong_location(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        item_id = _create_item(client)
        r = client.post(
            f"/inventory/register/{item_id}/bind",
            data={"location_id": str(room_id), "token": "NOSUCH88"},
        )
        assert r.status_code == 400
        assert "Метка не найдена" in r.text
        _, tokens = _make_batch(client, count=1, copies=2)
        r = client.post(
            f"/inventory/register/{item_id}/bind",
            data={"location_id": "9999", "token": tokens[0]},
        )
        assert r.status_code == 400
        assert "Локация не найдена" in r.text
        assert _service(client).item_label(item_id) is None

    def test_register_new_item_with_new_category(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        _, tokens = _make_batch(client, count=1, copies=2)
        form = client.get(
            "/inventory/register/new",
            params={"location": room_id, "inv": "NEW-1", "serial": "SN-9"},
        )
        assert form.status_code == 200
        assert 'value="NEW-1"' in form.text and 'value="SN-9"' in form.text
        assert 'id="inv-new-form"' in form.text
        assert "data-inv-scan-start" in form.text
        assert 'id="inv-scan-overlay"' in form.text
        assert 'form="inv-new-form"' in form.text
        r = client.post(
            "/inventory/register/new",
            data={
                "location_id": str(room_id),
                "name": "Новый УЗИ-аппарат",
                "category_id": "",
                "new_category": "УЗИ",
                "inv_number": "NEW-1",
                "serial_number": "SN-9",
                "model": "",
                "year": "",
                "commissioned_at": "",
                "note": "",
                "token": tokens[0],
            },
        )
        assert r.status_code == 303, r.text
        service = _service(client)
        item = next(i for i in service.list_items() if i.inv_number == "NEW-1")
        assert item.location_id == room_id
        category = service.get_category(item.category_id)
        assert category is not None and category.name == "УЗИ"
        assert service.item_label(item.id).token == tokens[0]

    def test_register_new_with_taken_token_creates_nothing(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        first = _create_item(client, inv_number="OLD-1", serial_number="S1", name="Первый")
        _, tokens = _make_batch(client, count=1, copies=2)
        _service(client).bind_label(3, first, tokens[0], int(_defaults(client)["location_id"]))
        before = len(_service(client).list_items())
        r = client.post(
            "/inventory/register/new",
            data={
                "location_id": str(room_id), "name": "Дубль", "category_id": _defaults(client)["category_id"],
                "new_category": "", "inv_number": "", "serial_number": "",
                "model": "", "year": "", "commissioned_at": "", "note": "",
                "token": tokens[0],
            },
        )
        assert r.status_code == 400
        assert "Метка привязана к другому оборудованию" in r.text
        assert "Первый" in r.text
        assert len(_service(client).list_items()) == before

    def test_register_new_validation(self, client):
        _login(client, "elena", "elena_pass")
        room_id = _add_room(client)
        _, tokens = _make_batch(client, count=2, copies=2)
        base = {
            "location_id": str(room_id), "name": "", "category_id": _defaults(client)["category_id"],
            "new_category": "", "inv_number": "", "serial_number": "", "model": "",
            "year": "", "commissioned_at": "", "note": "", "token": tokens[0],
        }
        r = client.post("/inventory/register/new", data=base)
        assert r.status_code == 400
        assert "Заполните поле «Наименование»" in r.text
        r = client.post("/inventory/register/new", data={**base, "name": "Без категории", "category_id": ""})
        assert r.status_code == 400
        assert "Выберите категорию" in r.text
        r = client.post("/inventory/register/new", data={**base, "name": "Без метки", "token": ""})
        assert r.status_code == 400
        assert "Отсканируйте QR-метку" in r.text
        assert len(_service(client).list_items()) == 0

    def test_register_new_requires_location(self, client):
        _login(client, "elena", "elena_pass")
        r = client.get("/inventory/register/new")
        assert r.status_code == 303
        assert r.headers["location"] == "/inventory/register"


class TestImportExcel:
    def test_preview_and_commit_only_med_equipment(self, client):
        _login(client, "elena", "elena_pass")
        preview = _preview(client)
        assert preview.status_code == 200, preview.text
        for text in ("Лист «Картотека»", "всего строк: 4", "выбрано «мед. Оборуд»: 2",
                     "Наркозный аппарат", "Монитор"):
            assert text in preview.text, text
        file_id = _file_id(preview.text)
        commit = client.post(
            "/inventory/import/commit",
            data={"file_id": file_id, "scope": "мед. Оборуд"},
        )
        assert commit.status_code == 200
        assert "заведено 2" in commit.text
        assert "пропущено (уже были) 0" in commit.text
        service = _service(client)
        items = service.list_items()
        assert len(items) == 2
        assert all(i.name not in ("Стол анестезиолога", "Ноутбук Clevo") for i in items)
        apparatus = next(i for i in items if i.inv_number == "710124-6777")
        assert apparatus.serial_number == "SN-1"
        assert apparatus.commissioned_at == "2020-05-01"
        assert apparatus.note == "Экстренная"
        assert service.get_category(apparatus.category_id).name == "Наркозный аппарат"
        monitor = next(i for i in items if i.inv_number == "710124-6778")
        assert monitor.serial_number == ""  # «бн» — без номера
        assert monitor.commissioned_at == "2021-06-02"
        assert service.get_category(monitor.category_id).name == "Монитор"
        assert service.get_location(apparatus.location_id).kind == "storage"
        kinds = [e.kind for e in service.list_events(apparatus.id)]
        assert kinds == ["created"]
        assert service.list_events(apparatus.id)[0].note == "импорт из Excel"

    def test_file_deleted_after_commit_and_repeat_is_idempotent(self, client):
        _login(client, "elena", "elena_pass")
        file_id = _file_id(_preview(client).text)
        assert client.post(
            "/inventory/import/commit", data={"file_id": file_id, "scope": "мед. Оборуд"}
        ).status_code == 200
        second = client.post(
            "/inventory/import/commit", data={"file_id": file_id, "scope": "мед. Оборуд"}
        )
        assert second.status_code == 303
        assert second.headers["location"] == "/inventory/import"
        page = client.get("/inventory/import")
        assert "Файл не найден" in page.text
        # Повторная загрузка того же файла: все строки уже есть.
        file_id = _file_id(_preview(client).text)
        again = client.post(
            "/inventory/import/commit", data={"file_id": file_id, "scope": "мед. Оборуд"}
        )
        assert "заведено 0" in again.text
        assert "пропущено (уже были) 2" in again.text
        assert len(_service(client).list_items()) == 2

    def test_scope_can_be_chosen(self, client):
        _login(client, "elena", "elena_pass")
        file_id = _file_id(_preview(client).text)
        result = client.post(
            "/inventory/import/commit", data={"file_id": file_id, "scope": "мед. Мебель"}
        )
        assert result.status_code == 200
        assert "заведено 1" in result.text
        items = _service(client).list_items()
        assert [i.name for i in items] == ["Стол анестезиолога"]

    def test_bad_files(self, client):
        _login(client, "elena", "elena_pass")
        wrong = _preview(client, data=b"hello", name="spisok.txt")
        assert wrong.status_code == 400
        assert "Нужен файл Excel" in wrong.text
        empty = _preview(client, data=b"", name="empty.xlsx")
        assert empty.status_code == 400
        assert "Файл пуст" in empty.text
        broken = _preview(client, data=b"not an excel", name="broken.xlsx")
        assert broken.status_code == 400
        assert "Не удалось открыть" in broken.text
        no_columns = _preview(
            client,
            data=_xlsx_bytes(rows=(("a", "b"),), headers=("A", "B")),
        )
        assert no_columns.status_code == 400
        assert "не найдены нужные колонки" in no_columns.text

    def test_commit_unknown_file_id(self, client):
        _login(client, "elena", "elena_pass")
        r = client.post(
            "/inventory/import/commit",
            data={"file_id": "0" * 32, "scope": "мед. Оборуд"},
        )
        assert r.status_code == 303
        assert "Файл не найден" in client.get("/inventory/import").text


class TestOverview:
    def test_overview_shows_counts(self, client):
        _login(client, "elena", "elena_pass")
        _create_item(client)
        page = client.get("/inventory")
        assert "Инвентаризация" in page.text
        assert "Картотека" in page.text
        assert "Добавить аппарат" in page.text
        assert "В работе" in page.text
        assert "без метки" in page.text
        assert "свободных меток" in page.text and "операционных" in page.text

    def test_overview_has_two_main_buttons_and_reference_links(self, client):
        _login(client, "elena", "elena_pass")
        page = client.get("/inventory")
        assert "Аппаратура отделения" not in page.text  # пояснение убрано
        main, reference = page.text.split("Справочник", 1)
        assert main.count("Регистрация оборудования") == 1
        assert main.count("Добавить аппарат") == 1
        assert 'href="/inventory/labels"' not in main
        assert 'href="/inventory/import"' not in main
        for href in ("/inventory/items", "/inventory/labels", "/inventory/import",
                     "/inventory/locations", "/inventory/categories"):
            assert f'href="{href}"' in reference, href

    def test_nurse_overview_has_cartoteka_in_reference(self, client):
        _login(client, "anna", "anna_pass")
        page = client.get("/inventory")
        assert "Регистрация оборудования" not in page.text
        assert "Добавить аппарат" not in page.text
        reference = page.text.split("Справочник", 1)[1]
        assert 'href="/inventory/items"' in reference
        assert 'href="/inventory/labels"' not in reference
        assert 'href="/inventory/import"' not in reference
