"""Тесты правил модуля «Инвентаризация»: картотека, справочники, метки (ADR-0041, ADR-0042)."""

import sqlite3

import pytest

from docapp.core.db import open_db
from docapp.inventory import labels
from docapp.inventory.service import (
    DEFAULT_CATEGORIES,
    LABEL_COLUMNS,
    TOKEN_ALPHABET,
    TOKEN_LENGTH,
    InventoryError,
    InventoryService,
)
from docapp.inventory.store import SCHEMA, SqliteInventoryStore
from factories import make_db


@pytest.fixture
def store(tmp_path):
    database = make_db(tmp_path)
    value = SqliteInventoryStore(database)
    yield value
    value.close_conn()


@pytest.fixture
def service(store):
    value = InventoryService(store)
    value.ensure_defaults()
    return value


def _category_id(service, name="ИВЛ"):
    category = next(c for c in service.list_categories() if c.name == name)
    assert category.id is not None
    return category.id


def _storage_id(service):
    location = next(l for l in service.list_locations() if l.kind == labels.LOCATION_STORAGE)
    assert location.id is not None
    return location.id


def _or_location(service, name="Урология левая", number="49", **extra):
    return service.add_location(kind="or", name=name, number=number, **extra)


def _create(service, **overrides):
    data = {
        "inv_number": "0012345",
        "serial_number": "SN-100",
        "name": "Аппарат наркозно-дыхательный",
        "category_id": _category_id(service),
        "location_id": _storage_id(service),
        "model": "Prima",
        "year": "2020",
        "commissioned_at": "2021-03-15",
        "note": "",
    }
    data.update(overrides)
    return service.create_item(1, **data)


def _batch(service, count=2, copies=2):
    batch = service.create_label_batch(1, count, copies)
    assert batch.id is not None
    return batch, service.labels_for_batch(batch.id)


class TestDefaults:
    def test_starts_with_storage_and_outside(self, service):
        locations = service.list_locations()
        assert [loc.label for loc in locations] == ["Склад", "Вне отделения"]
        assert [loc.kind for loc in locations] == ["storage", "outside"]

    def test_starts_with_default_categories(self, service):
        names = [category.name for category in service.list_categories()]
        assert names == list(DEFAULT_CATEGORIES)

    def test_defaults_are_idempotent(self, service):
        service.ensure_defaults()
        assert len(service.list_locations()) == 2
        assert len(service.list_categories()) == len(DEFAULT_CATEGORIES)


class TestItems:
    def test_create_item_without_numbers(self, service):
        item = _create(service, inv_number="", serial_number="")
        assert item.id is not None
        assert item.inv_number == "" and item.serial_number == ""
        assert item.status == labels.STATUS_IN_USE
        assert [e.kind for e in service.list_events(item.id)] == [labels.EVENT_CREATED]
        assert service.item_label(item.id) is None

    def test_two_items_without_inventory_number(self, service):
        first = _create(service, inv_number="", serial_number="")
        second = _create(service, inv_number="", serial_number="")
        assert first.id != second.id

    def test_required_fields_name_and_category(self, service):
        with pytest.raises(InventoryError, match="Заполните поле «Наименование»"):
            _create(service, name="")
        with pytest.raises(InventoryError, match="Категория не найдена"):
            _create(service, category_id=999)
        with pytest.raises(InventoryError, match="Выберите категорию"):
            _create(service, category_id="")
        with pytest.raises(InventoryError, match="Локация не найдена"):
            _create(service, location_id=999)

    def test_invalid_year_and_date(self, service):
        with pytest.raises(InventoryError, match="Год выпуска"):
            _create(service, year="1700")
        with pytest.raises(InventoryError, match="Год выпуска"):
            _create(service, year="двадцать")
        with pytest.raises(InventoryError, match="ГГГГ-ММ-ДД"):
            _create(service, commissioned_at="15.03.2021")

    def test_duplicate_inventory_number_case_insensitive(self, service):
        _create(service, inv_number="ABC-001")
        with pytest.raises(InventoryError, match="уже есть"):
            _create(service, inv_number="abc-001", serial_number="SN-2")

    def test_update_records_changed_fields_and_move(self, service):
        item = _create(service)
        room = _or_location(service)
        updated = service.update_item(
            2, item.id, inv_number=item.inv_number, serial_number=item.serial_number,
            name=item.name, category_id=item.category_id, model="Prima Plus",
            year="2021", commissioned_at=item.commissioned_at, location_id=room.id,
            note="после ремонта",
        )
        assert updated.model == "Prima Plus" and updated.year == 2021
        events = service.list_events(item.id)
        assert events[0].kind == labels.EVENT_MOVED
        assert events[0].from_location_id == item.location_id
        assert events[0].to_location_id == room.id
        assert "Склад" in events[0].note and "Урология левая" in events[0].note
        edited = [e for e in events if e.kind == labels.EVENT_EDITED]
        assert edited and "модель" in edited[0].note and "год выпуска" in edited[0].note

    def test_duplicate_inventory_number_on_update(self, service):
        _create(service, inv_number="A-1", serial_number="SN-1")
        second = _create(service, inv_number="A-2", serial_number="SN-2")
        with pytest.raises(InventoryError, match="уже есть"):
            service.update_item(
                1, second.id, inv_number="A-1", serial_number=second.serial_number,
                name=second.name, category_id=second.category_id, model=second.model,
                year=second.year, commissioned_at=second.commissioned_at,
                location_id=second.location_id, note=second.note,
            )

    def test_empty_inventory_number_can_be_cleared(self, service):
        item = _create(service, inv_number="X-1")
        updated = service.update_item(
            1, item.id, inv_number="", serial_number=item.serial_number,
            name=item.name, category_id=item.category_id, model=item.model,
            year=item.year, commissioned_at=item.commissioned_at,
            location_id=item.location_id, note=item.note,
        )
        assert updated.inv_number == ""

    def test_long_name_from_accounting_is_accepted(self, service):
        name = "Модуль многопараметрический измерительный " * 6
        item = _create(service, name=name)
        assert item.name == name.strip()

    def test_status_kept_on_update(self, service):
        item = _create(service)
        updated = service.update_item(
            1, item.id, inv_number=item.inv_number, serial_number=item.serial_number,
            name=item.name, category_id=item.category_id, model="Другая",
            year=item.year, commissioned_at=item.commissioned_at,
            location_id=item.location_id, note=item.note,
        )
        assert updated.status == labels.STATUS_IN_USE


class TestListSearchStats:
    def test_search_is_case_insensitive_for_cyrillic(self, service):
        _create(service, inv_number="100", serial_number="SN-AAA", name="Инфузомат",
                category_id=_category_id(service, "Инфузомат"))
        _create(service, inv_number="200", serial_number="SN-BBB", name="Дефибриллятор",
                category_id=_category_id(service, "Дефибриллятор"))
        assert [i.inv_number for i in service.list_items(q="дефибр")] == ["200"]
        assert [i.inv_number for i in service.list_items(q="sn-aaa")] == ["100"]
        assert service.list_items(q="нет такого") == []

    def test_find_items_by_inv_and_serial(self, service):
        _create(service, inv_number="710124-6777", serial_number="ASSK-0024")
        _create(service, inv_number="710124-6778", serial_number="бн")
        assert [i.inv_number for i in service.find_items(inv="6777")] == ["710124-6777"]
        assert [i.inv_number for i in service.find_items(serial="assk")] == ["710124-6777"]
        assert [i.inv_number for i in service.find_items(inv="710124", serial="0024")] == [
            "710124-6777"
        ]
        assert service.find_items(inv="", serial="") == []
        assert service.find_items(inv="нет") == []

    def test_find_items_any_merges_inv_and_serial(self, service):
        _create(service, inv_number="710124-6777", serial_number="ASSK-0024")
        _create(service, inv_number="A-1", serial_number="271")
        _create(service, inv_number="A-2", serial_number="271")
        assert [i.inv_number for i in service.find_items_any("6777")] == ["710124-6777"]
        assert sorted(i.inv_number for i in service.find_items_any("271")) == ["A-1", "A-2"]
        assert [i.inv_number for i in service.find_items_any("assk")] == ["710124-6777"]
        assert service.find_items_any("") == []
        assert service.find_items_any("нет") == []

    def test_filter_by_label_and_stats(self, service):
        item = _create(service, inv_number="1", serial_number="S1")
        _create(service, inv_number="2", serial_number="S2")
        _, labels_list = _batch(service, count=1, copies=2)
        service.bind_label(1, item.id, labels_list[0].token, _storage_id(service))
        assert [i.inv_number for i in service.list_items(has_label=True)] == ["1"]
        assert [i.inv_number for i in service.list_items(has_label=False)] == ["2"]
        stats = service.stats()
        assert stats["total"] == 2
        assert stats["with_label"] == 1 and stats["without_label"] == 1
        assert stats["free_labels"] == 0
        assert service.label_stats() == {"total": 1, "free": 0, "bound": 1}

    def test_label_columns_by_copies(self):
        assert LABEL_COLUMNS == {1: 5, 2: 4, 3: 3}


class TestLocations:
    def test_label_of_operating_room(self, service):
        room = _or_location(
            service, name="Урология левая", number="49",
            base="Таймырская", building="экстренное крыло", floor="2",
        )
        assert room.label == "Урология левая · №49 (Таймырская, экстренное крыло, 2 этаж)"

    def test_operating_room_requires_name_and_number(self, service):
        with pytest.raises(InventoryError, match="название операционной"):
            service.add_location(kind="or", number="1")
        with pytest.raises(InventoryError, match="номер операционной"):
            service.add_location(kind="or", name="Урология левая")

    def test_duplicate_operating_room_by_number_or_name(self, service):
        _or_location(service, name="Урология левая", number="49")
        with pytest.raises(InventoryError, match="с номером №49 уже есть"):
            _or_location(service, name="Урология правая", number="49")
        with pytest.raises(InventoryError, match="«Урология левая» уже есть"):
            _or_location(service, name="урология левая", number="50")

    def test_non_room_requires_name_and_clears_fields(self, service):
        with pytest.raises(InventoryError, match="название локации"):
            service.add_location(kind="storage")
        pantry = service.add_location(
            kind="storage", name="Склад расходников", number="1", base="Ленская"
        )
        assert pantry.label == "Склад расходников"
        assert pantry.number == "" and pantry.base == ""

    def test_invalid_kind(self, service):
        with pytest.raises(InventoryError, match="вид локации"):
            service.add_location(kind="garage", name="Гараж")

    def test_update_location(self, service):
        room = _or_location(service)
        updated = service.update_location(
            room.id, kind="or", name="Урология правая", number="50"
        )
        assert updated.label == "Урология правая · №50"

    def test_archive_only_empty_location(self, service):
        room = _or_location(service)
        item = _create(service, location_id=room.id)
        with pytest.raises(InventoryError, match="числится аппаратов: 1"):
            service.set_location_active(room.id, False)
        service.update_item(
            1, item.id, inv_number=item.inv_number, serial_number=item.serial_number,
            name=item.name, category_id=item.category_id, model=item.model,
            year=item.year, commissioned_at=item.commissioned_at,
            location_id=_storage_id(service), note=item.note,
        )
        archived = service.set_location_active(room.id, False)
        assert archived.active is False
        assert all(loc.id != room.id for loc in service.list_locations())
        restored = service.set_location_active(room.id, True)
        assert restored.active is True


class TestCategories:
    def test_add_and_duplicate(self, service):
        added = service.add_category("УЗИ")
        assert added.id is not None
        with pytest.raises(InventoryError, match="уже есть"):
            service.add_category("узи")
        with pytest.raises(InventoryError, match="название категории"):
            service.add_category("  ")

    def test_rename_and_hide(self, service):
        category = service.add_category("УЗИ")
        renamed = service.rename_category(category.id, "УЗИ-аппараты")
        assert renamed.name == "УЗИ-аппараты"
        with pytest.raises(InventoryError, match="уже есть"):
            service.rename_category(category.id, "ИВЛ")
        hidden = service.set_category_active(category.id, False)
        assert hidden.active is False
        assert all(c.id != category.id for c in service.list_categories())

    def test_resolve_category_creates_or_returns_existing(self, service):
        created = service.resolve_category("Термооборудование")
        assert created.id is not None
        assert service.resolve_category("термооборудование").id == created.id
        service.set_category_active(created.id, False)
        with pytest.raises(InventoryError, match="скрыта"):
            service.resolve_category("Термооборудование")

    def test_hidden_category_not_usable_for_new_item(self, service):
        category = service.add_category("УЗИ")
        service.set_category_active(category.id, False)
        with pytest.raises(InventoryError, match="Категория скрыта"):
            _create(service, category_id=category.id)

    def test_hidden_category_kept_when_editing_item(self, service):
        category = service.add_category("УЗИ")
        item = _create(service, category_id=category.id)
        service.set_category_active(category.id, False)
        updated = service.update_item(
            1, item.id, inv_number=item.inv_number, serial_number=item.serial_number,
            name=item.name, category_id=category.id, model="Новая модель",
            year=item.year, commissioned_at=item.commissioned_at,
            location_id=item.location_id, note=item.note,
        )
        assert updated.model == "Новая модель"


class TestLabels:
    def test_batch_creates_free_labels_with_valid_tokens(self, service):
        batch, labels_list = _batch(service, count=5, copies=2)
        assert batch.copies == 2 and len(labels_list) == 5
        tokens = [label.token for label in labels_list]
        assert len(set(tokens)) == 5
        for token in tokens:
            assert len(token) == TOKEN_LENGTH and set(token) <= set(TOKEN_ALPHABET)
        label, item = service.lookup_label(tokens[0])
        assert label is not None and label.token == tokens[0] and item is None
        assert service.label_stats() == {"total": 5, "free": 5, "bound": 0}

    def test_batch_validation(self, service):
        with pytest.raises(InventoryError, match="от 1 до 500"):
            service.create_label_batch(1, 0, 2)
        with pytest.raises(InventoryError, match="от 1 до 500"):
            service.create_label_batch(1, 501, 2)
        with pytest.raises(InventoryError, match="Копий на метку"):
            service.create_label_batch(1, 5, 4)
        with pytest.raises(InventoryError, match="целое число"):
            service.create_label_batch(1, "abc", 2)

    def test_bind_label_to_item(self, service):
        item = _create(service)
        room = _or_location(service)
        _, labels_list = _batch(service, count=1, copies=2)
        bound = service.bind_label(2, item.id, labels_list[0].token, room.id)
        assert bound.location_id == room.id
        assert service.item_label(item.id).token == labels_list[0].token
        events = service.list_events(item.id)
        assert events[0].kind == labels.EVENT_LABEL_BOUND
        assert labels_list[0].token in events[0].note
        assert labels.EVENT_MOVED in [e.kind for e in events]
        assert service.label_stats()["bound"] == 1

    def test_bind_token_accepts_lowercase_and_url(self, service):
        item = _create(service)
        _, labels_list = _batch(service, count=1, copies=2)
        token = labels_list[0].token
        service.bind_label(
            1, item.id, f"https://phhmn.ru/inventory/i/{token.lower()}", _storage_id(service)
        )
        assert service.item_label(item.id).token == token

    def test_bind_label_of_another_item_is_rejected(self, service):
        first = _create(service, inv_number="1", serial_number="S1", name="Первый")
        second = _create(service, inv_number="2", serial_number="S2", name="Второй")
        _, labels_list = _batch(service, count=1, copies=2)
        service.bind_label(1, first.id, labels_list[0].token, _storage_id(service))
        with pytest.raises(InventoryError, match="привязана к другому оборудованию"):
            service.bind_label(1, second.id, labels_list[0].token, _storage_id(service))
        with pytest.raises(InventoryError, match="Первый"):
            service.bind_label(1, second.id, labels_list[0].token, _storage_id(service))
        assert service.item_label(second.id) is None

    def test_one_label_per_item(self, service):
        item = _create(service)
        _, labels_list = _batch(service, count=2, copies=2)
        service.bind_label(1, item.id, labels_list[0].token, _storage_id(service))
        with pytest.raises(InventoryError, match="уже есть метка"):
            service.bind_label(1, item.id, labels_list[1].token, _storage_id(service))

    def test_unknown_and_empty_token(self, service):
        item = _create(service)
        with pytest.raises(InventoryError, match="Метка не найдена"):
            service.bind_label(1, item.id, "ZZZZZZZZ", _storage_id(service))
        with pytest.raises(InventoryError, match="Отсканируйте QR-метку"):
            service.bind_label(1, item.id, "  ", _storage_id(service))

    def test_unbind_frees_label_for_another_item(self, service):
        first = _create(service, inv_number="1", serial_number="S1")
        second = _create(service, inv_number="2", serial_number="S2")
        _, labels_list = _batch(service, count=1, copies=2)
        service.bind_label(1, first.id, labels_list[0].token, _storage_id(service))
        service.unbind_label(1, first.id)
        assert service.item_label(first.id) is None
        assert service.lookup_label(labels_list[0].token)[1] is None
        service.bind_label(1, second.id, labels_list[0].token, _storage_id(service))
        assert service.item_label(second.id).token == labels_list[0].token

    def test_register_new_item_creates_and_binds(self, service):
        room = _or_location(service)
        _, labels_list = _batch(service, count=1, copies=2)
        item = service.register_new_item(
            2, inv_number="", serial_number="бн",
            name="Новый монитор", category_id=_category_id(service, "Монитор"),
            location_id=room.id, token=labels_list[0].token,
        )
        assert item.location_id == room.id and item.serial_number == "бн"
        assert service.item_label(item.id).token == labels_list[0].token
        kinds = [e.kind for e in service.list_events(item.id)]
        assert labels.EVENT_CREATED in kinds and labels.EVENT_LABEL_BOUND in kinds

    def test_register_new_with_bound_label_does_not_create_item(self, service):
        first = _create(service)
        room = _or_location(service)
        _, labels_list = _batch(service, count=1, copies=2)
        service.bind_label(1, first.id, labels_list[0].token, _storage_id(service))
        before = len(service.list_items())
        with pytest.raises(InventoryError, match="привязана к другому оборудованию"):
            service.register_new_item(
                1, name="Дубль", category_id=_category_id(service),
                location_id=room.id, token=labels_list[0].token,
            )
        assert len(service.list_items()) == before

    def test_register_new_with_bad_token_does_not_create_item(self, service):
        room = _or_location(service)
        before = len(service.list_items())
        with pytest.raises(InventoryError, match="Метка не найдена"):
            service.register_new_item(
                1, name="Дубль", category_id=_category_id(service),
                location_id=room.id, token="NOSUCH00",
            )
        assert len(service.list_items()) == before


class TestMigrationV1:
    """Переход со схемы шага 1 (v1) на v2: токены → метки, профиль → название."""

    def test_v1_database_migrates(self, tmp_path):
        path = tmp_path / "v1.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE employees (
                id INTEGER PRIMARY KEY, last_name TEXT, first_name TEXT,
                role TEXT, login TEXT, password_hash TEXT, active INTEGER DEFAULT 1
            );
            INSERT INTO employees (id, last_name, first_name, role)
            VALUES (1, 'Тестов', 'Тест', 'nurse');
            CREATE TABLE schema_migrations (
                module TEXT NOT NULL, version INTEGER NOT NULL,
                applied_at TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (module, version)
            );
            INSERT INTO schema_migrations
            VALUES ('inventory', 1, '2026-12-15', 'initial schema');
            CREATE TABLE inventory_locations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL DEFAULT 'or',
                number TEXT NOT NULL DEFAULT '', base TEXT NOT NULL DEFAULT '',
                building TEXT NOT NULL DEFAULT '', floor TEXT NOT NULL DEFAULT '',
                profile TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
                active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
            );
            INSERT INTO inventory_locations
                (id, kind, number, base, building, floor, profile, name, active, created_at)
            VALUES (1, 'or', '14', 'Таймырская', 'экстренное крыло', '2',
                    'Травма 1', '', 1, '2026-12-15');
            CREATE TABLE inventory_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                sort INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1
            );
            INSERT INTO inventory_categories (id, name, sort, active)
            VALUES (1, 'ИВЛ', 1, 1);
            CREATE TABLE inventory_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE,
                inv_number TEXT NOT NULL COLLATE NOCASE UNIQUE,
                serial_number TEXT NOT NULL, name TEXT NOT NULL,
                category_id INTEGER REFERENCES inventory_categories(id),
                model TEXT NOT NULL DEFAULT '', year INTEGER,
                commissioned_at TEXT NOT NULL DEFAULT '',
                location_id INTEGER NOT NULL REFERENCES inventory_locations(id),
                status TEXT NOT NULL DEFAULT 'in_use', note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, created_by INTEGER NOT NULL REFERENCES employees(id),
                updated_at TEXT NOT NULL
            );
            INSERT INTO inventory_items
                (id, token, inv_number, serial_number, name, category_id, model, year,
                 commissioned_at, location_id, status, note, created_at, created_by, updated_at)
            VALUES (1, 'ABCD2345', '123', 'SN-1', 'Аппарат ИВЛ', 1, '', NULL, '',
                    1, 'in_use', '', '2026-12-15T10:00:00', 1, '2026-12-15T10:00:00');
            CREATE TABLE inventory_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL REFERENCES inventory_items(id),
                at TEXT NOT NULL, by_id INTEGER REFERENCES employees(id),
                kind TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                from_location_id INTEGER REFERENCES inventory_locations(id),
                to_location_id INTEGER REFERENCES inventory_locations(id)
            );
            """
        )
        conn.commit()
        conn.close()

        opening = open_db(path, SCHEMA)
        try:
            version = opening.execute(
                "SELECT MAX(version) FROM schema_migrations WHERE module = 'inventory'"
            ).fetchone()[0]
            assert version == 2
            assert "token" not in [
                row[1] for row in opening.execute("PRAGMA table_info(inventory_items)")
            ]
            assert "profile" not in [
                row[1] for row in opening.execute("PRAGMA table_info(inventory_locations)")
            ]
            place = opening.execute(
                "SELECT name, number FROM inventory_locations WHERE id = 1"
            ).fetchone()
            assert (place["name"], place["number"]) == ("Травма 1", "14")
            label = opening.execute(
                "SELECT token, item_id FROM inventory_labels"
            ).fetchone()
            assert (label["token"], label["item_id"]) == ("ABCD2345", 1)
        finally:
            opening.close()
