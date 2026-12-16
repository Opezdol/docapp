"""Хранилище модуля «Инвентаризация» на общей БД (ADR-0016, ADR-0041, ADR-0042).

Свои таблицы — с префиксом `inventory_`: локации, категории, аппараты,
история и пул QR-меток. Метка печатается заранее (партией), привязывается к
одному аппарату один раз; копии метки — это тот же токен, напечатанный дважды.

Схема v2 (15–16.12.2026): предаторские метки, необязательные инвентарный и
заводской номера, у операционной название и номер (без профиля).
Правил здесь нет: проверки и тексты ошибок — в `service.py`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from docapp.core.db import Schema, SqliteStore

_LOCATIONS_SQL = """
CREATE TABLE IF NOT EXISTS inventory_locations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL DEFAULT 'or',
    number     TEXT NOT NULL DEFAULT '',
    base       TEXT NOT NULL DEFAULT '',
    building   TEXT NOT NULL DEFAULT '',
    floor      TEXT NOT NULL DEFAULT '',
    name       TEXT NOT NULL DEFAULT '',
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
"""

_ITEMS_SQL = """
CREATE TABLE IF NOT EXISTS inventory_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    inv_number      TEXT NOT NULL DEFAULT '',
    serial_number   TEXT NOT NULL DEFAULT '',
    name            TEXT NOT NULL,
    category_id     INTEGER REFERENCES inventory_categories(id),
    model           TEXT NOT NULL DEFAULT '',
    year            INTEGER,
    commissioned_at TEXT NOT NULL DEFAULT '',
    location_id     INTEGER NOT NULL REFERENCES inventory_locations(id),
    status          TEXT NOT NULL DEFAULT 'in_use',
    note            TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    created_by      INTEGER NOT NULL REFERENCES employees(id),
    updated_at      TEXT NOT NULL
);
"""

_LABEL_BATCHES_SQL = """
CREATE TABLE IF NOT EXISTS inventory_label_batches (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES employees(id),
    copies     INTEGER NOT NULL DEFAULT 2,
    note       TEXT NOT NULL DEFAULT ''
);
"""

_LABELS_SQL = """
CREATE TABLE IF NOT EXISTS inventory_labels (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    token      TEXT NOT NULL UNIQUE,
    batch_id   INTEGER NOT NULL REFERENCES inventory_label_batches(id),
    item_id    INTEGER REFERENCES inventory_items(id),
    bound_at   TEXT,
    bound_by   INTEGER REFERENCES employees(id),
    created_at TEXT NOT NULL
);
"""

_SCHEMA = (
    _LOCATIONS_SQL
    + """
CREATE TABLE IF NOT EXISTS inventory_categories (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    name   TEXT NOT NULL COLLATE NOCASE UNIQUE,
    sort   INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1
);
"""
    + _ITEMS_SQL
    + """
CREATE UNIQUE INDEX IF NOT EXISTS idx_inventory_items_inv
    ON inventory_items (inv_number COLLATE NOCASE) WHERE inv_number <> '';
CREATE TABLE IF NOT EXISTS inventory_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id          INTEGER NOT NULL REFERENCES inventory_items(id),
    at               TEXT NOT NULL,
    by_id            INTEGER REFERENCES employees(id),
    kind             TEXT NOT NULL,
    note             TEXT NOT NULL DEFAULT '',
    from_location_id INTEGER REFERENCES inventory_locations(id),
    to_location_id   INTEGER REFERENCES inventory_locations(id)
);
CREATE INDEX IF NOT EXISTS idx_inventory_events_item
    ON inventory_events (item_id, id);
"""
    + _LABEL_BATCHES_SQL
    + _LABELS_SQL
    + """
CREATE INDEX IF NOT EXISTS idx_inventory_labels_item
    ON inventory_labels (item_id);
CREATE INDEX IF NOT EXISTS idx_inventory_labels_batch
    ON inventory_labels (batch_id, id);
"""
)

SCHEMA_VERSION = 2

#: Переходы со старых версий: (версия после, название, [SQL…]).
#: v2 — шаг 1 (v1) не выкладывался, но локальные базы переводим честно:
#: токены из items переносим в метки, пересобираем items и locations.
_MIGRATIONS: list[tuple[int, str, list[str]]] = [
    (
        2,
        "метки QR, необязательные номера, локации по названию",
        [
            "PRAGMA foreign_keys = OFF",
            _LABEL_BATCHES_SQL,
            _LABELS_SQL,
            "CREATE INDEX IF NOT EXISTS idx_inventory_labels_item "
            "ON inventory_labels (item_id)",
            "CREATE INDEX IF NOT EXISTS idx_inventory_labels_batch "
            "ON inventory_labels (batch_id, id)",
            # Метки, уже созданные шагом 1, переносим как привязанные.
            "INSERT INTO inventory_label_batches (created_at, created_by, copies, note) "
            "SELECT MIN(created_at), MIN(created_by), 2, 'перенос из схемы v1' "
            "FROM inventory_items WHERE token IS NOT NULL AND token <> ''",
            "INSERT INTO inventory_labels "
            "(token, batch_id, item_id, bound_at, bound_by, created_at) "
            "SELECT token, "
            "(SELECT MAX(id) FROM inventory_label_batches "
            " WHERE note = 'перенос из схемы v1'), "
            "id, created_at, created_by, created_at "
            "FROM inventory_items WHERE token IS NOT NULL AND token <> ''",
            # Локации: профиль становится названием операционной.
            "CREATE TABLE inventory_locations_new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "kind TEXT NOT NULL DEFAULT 'or', "
            "number TEXT NOT NULL DEFAULT '', "
            "base TEXT NOT NULL DEFAULT '', "
            "building TEXT NOT NULL DEFAULT '', "
            "floor TEXT NOT NULL DEFAULT '', "
            "name TEXT NOT NULL DEFAULT '', "
            "active INTEGER NOT NULL DEFAULT 1, "
            "created_at TEXT NOT NULL)",
            "INSERT INTO inventory_locations_new "
            "(id, kind, number, base, building, floor, name, active, created_at) "
            "SELECT id, kind, number, base, building, floor, "
            "CASE WHEN kind = 'or' AND name = '' THEN profile ELSE name END, "
            "active, created_at FROM inventory_locations",
            "DROP TABLE inventory_locations",
            "ALTER TABLE inventory_locations_new RENAME TO inventory_locations",
            # Аппараты: без токена, необязательные номера.
            "CREATE TABLE inventory_items_new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "inv_number TEXT NOT NULL DEFAULT '', "
            "serial_number TEXT NOT NULL DEFAULT '', "
            "name TEXT NOT NULL, "
            "category_id INTEGER REFERENCES inventory_categories(id), "
            "model TEXT NOT NULL DEFAULT '', "
            "year INTEGER, "
            "commissioned_at TEXT NOT NULL DEFAULT '', "
            "location_id INTEGER NOT NULL REFERENCES inventory_locations(id), "
            "status TEXT NOT NULL DEFAULT 'in_use', "
            "note TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL, "
            "created_by INTEGER NOT NULL REFERENCES employees(id), "
            "updated_at TEXT NOT NULL)",
            "INSERT INTO inventory_items_new "
            "(id, inv_number, serial_number, name, category_id, model, year, "
            "commissioned_at, location_id, status, note, created_at, created_by, "
            "updated_at) "
            "SELECT id, inv_number, serial_number, name, category_id, model, year, "
            "commissioned_at, location_id, status, note, created_at, created_by, "
            "updated_at FROM inventory_items",
            "DROP TABLE inventory_items",
            "ALTER TABLE inventory_items_new RENAME TO inventory_items",
            "PRAGMA foreign_keys = ON",
        ],
    ),
]

#: Схема модуля для общего механизма БД (core.db).
SCHEMA = Schema(
    module="inventory",
    sql=_SCHEMA,
    version=SCHEMA_VERSION,
    migrations=_MIGRATIONS,
)


def _now() -> str:
    """Текущее время ISO-строкой — как таймстемпы остальных хранилищ."""
    return datetime.now().isoformat(timespec="seconds")


@dataclass(frozen=True)
class Location:
    """Локация: операционная, склад или «Вне отделения».

    У операционной два имени: `name` («Урология левая») и `number` («49»);
    база, корпус и этаж — необязательные уточнения. У склада и внешней
    локации — только название.
    """

    id: int | None
    kind: str
    number: str = ""
    base: str = ""
    building: str = ""
    floor: str = ""
    name: str = ""
    active: bool = True
    created_at: str = ""

    @property
    def label(self) -> str:
        """Как локация называется на странице."""
        if self.kind == "or":
            main = f"{self.name} · №{self.number}" if self.number else self.name
            main = main.strip(" ·") or "Операционная"
            details = ", ".join(
                part
                for part in (
                    self.base,
                    self.building,
                    f"{self.floor} этаж" if self.floor else "",
                )
                if part
            )
            return f"{main} ({details})" if details else main
        return self.name or {"storage": "Склад", "outside": "Вне отделения"}.get(
            self.kind, "Локация"
        )


@dataclass(frozen=True)
class Category:
    """Категория аппарата: ИВЛ, инфузомат, дефибриллятор и т. п."""

    id: int | None
    name: str
    sort: int = 0
    active: bool = True


@dataclass(frozen=True)
class Item:
    """Аппарат — единица учёта."""

    id: int | None
    inv_number: str
    serial_number: str
    name: str
    category_id: int | None
    model: str
    year: int | None
    commissioned_at: str
    location_id: int
    status: str
    note: str
    created_at: str
    created_by: int
    updated_at: str


@dataclass(frozen=True)
class Event:
    """Событие истории аппарата."""

    id: int | None
    item_id: int
    at: str
    by_id: int | None
    kind: str
    note: str = ""
    from_location_id: int | None = None
    to_location_id: int | None = None


@dataclass(frozen=True)
class LabelBatch:
    """Партия заранее напечатанных QR-меток."""

    id: int | None
    created_at: str
    created_by: int
    copies: int
    note: str = ""


@dataclass(frozen=True)
class Label:
    """QR-метка: токен один, копий на печати — сколько указано в партии."""

    id: int | None
    token: str
    batch_id: int
    item_id: int | None
    bound_at: str | None
    bound_by: int | None
    created_at: str


class SqliteInventoryStore(SqliteStore):
    """Локации, категории, аппараты, история и метки в единой БД приложения."""

    schema = SCHEMA

    # ── локации ────────────────────────────────────────────────────────

    @staticmethod
    def _row_to_location(row: sqlite3.Row) -> Location:
        return Location(
            id=row["id"],
            kind=row["kind"],
            number=row["number"],
            base=row["base"],
            building=row["building"],
            floor=row["floor"],
            name=row["name"],
            active=bool(row["active"]),
            created_at=row["created_at"],
        )

    def list_locations(self, include_inactive: bool = False) -> list[Location]:
        """Локации: операционные по номеру, потом склад и внешние."""
        sql = "SELECT * FROM inventory_locations"
        if not include_inactive:
            sql += " WHERE active = 1"
        sql += (
            " ORDER BY CASE kind WHEN 'or' THEN 0 WHEN 'storage' THEN 1 ELSE 2 END,"
            " CAST(number AS INTEGER), number COLLATE NOCASE, name COLLATE NOCASE"
        )
        return [self._row_to_location(row) for row in self._conn.execute(sql).fetchall()]

    def get_location(self, location_id: int) -> Location | None:
        """Локация по id или None."""
        row = self._conn.execute(
            "SELECT * FROM inventory_locations WHERE id = ?", (location_id,)
        ).fetchone()
        return self._row_to_location(row) if row else None

    def count_locations(self) -> int:
        """Сколько локаций вообще (для стартового наполнения)."""
        return int(
            self._conn.execute("SELECT COUNT(*) FROM inventory_locations").fetchone()[0]
        )

    def add_location(self, location: Location) -> Location:
        """Добавить локацию и вернуть её с id и временем создания."""
        created_at = location.created_at or _now()
        cursor = self._conn.execute(
            "INSERT INTO inventory_locations "
            "(kind, number, base, building, floor, name, active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                location.kind,
                location.number,
                location.base,
                location.building,
                location.floor,
                location.name,
                1 if location.active else 0,
                created_at,
            ),
        )
        self._conn.commit()
        assert cursor.lastrowid is not None
        stored = self.get_location(int(cursor.lastrowid))
        assert stored is not None
        return stored

    def update_location(self, location: Location) -> Location:
        """Сохранить поля локации (активность — отдельным методом)."""
        assert location.id is not None
        self._conn.execute(
            "UPDATE inventory_locations SET kind = ?, number = ?, base = ?, "
            "building = ?, floor = ?, name = ? WHERE id = ?",
            (
                location.kind,
                location.number,
                location.base,
                location.building,
                location.floor,
                location.name,
                location.id,
            ),
        )
        self._conn.commit()
        stored = self.get_location(int(location.id))
        assert stored is not None
        return stored

    def set_location_active(self, location_id: int, active: bool) -> None:
        """Убрать локацию в архив или вернуть из архива."""
        self._conn.execute(
            "UPDATE inventory_locations SET active = ? WHERE id = ?",
            (1 if active else 0, location_id),
        )
        self._conn.commit()

    def count_items_at_location(self, location_id: int) -> int:
        """Сколько аппаратов числится за локацией (любой статус)."""
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_items WHERE location_id = ?",
                (location_id,),
            ).fetchone()[0]
        )

    # ── категории ──────────────────────────────────────────────────────

    @staticmethod
    def _row_to_category(row: sqlite3.Row) -> Category:
        return Category(
            id=row["id"], name=row["name"], sort=row["sort"], active=bool(row["active"])
        )

    def list_categories(self, include_inactive: bool = False) -> list[Category]:
        """Категории по порядку сортировки, затем по названию."""
        sql = "SELECT * FROM inventory_categories"
        if not include_inactive:
            sql += " WHERE active = 1"
        sql += " ORDER BY sort, name COLLATE NOCASE"
        return [self._row_to_category(row) for row in self._conn.execute(sql).fetchall()]

    def get_category(self, category_id: int) -> Category | None:
        """Категория по id или None."""
        row = self._conn.execute(
            "SELECT * FROM inventory_categories WHERE id = ?", (category_id,)
        ).fetchone()
        return self._row_to_category(row) if row else None

    def get_category_by_name(self, name: str) -> Category | None:
        """Категория по названию без учёта регистра (кириллица — в Python)."""
        needle = name.strip().casefold()
        for row in self._conn.execute("SELECT * FROM inventory_categories").fetchall():
            if row["name"].casefold() == needle:
                return self._row_to_category(row)
        return None

    def count_categories(self) -> int:
        """Сколько категорий вообще (для стартового наполнения)."""
        return int(
            self._conn.execute("SELECT COUNT(*) FROM inventory_categories").fetchone()[0]
        )

    def next_category_sort(self) -> int:
        """Следующий номер порядка для новой категории."""
        row = self._conn.execute(
            "SELECT COALESCE(MAX(sort), 0) + 1 AS n FROM inventory_categories"
        ).fetchone()
        return int(row["n"])

    def add_category(self, name: str, sort: int | None = None) -> Category:
        """Добавить категорию; дубль по имени ловит вызывающий сервис."""
        if sort is None:
            sort = self.next_category_sort()
        cursor = self._conn.execute(
            "INSERT INTO inventory_categories (name, sort, active) VALUES (?, ?, 1)",
            (name, sort),
        )
        self._conn.commit()
        assert cursor.lastrowid is not None
        stored = self.get_category(int(cursor.lastrowid))
        assert stored is not None
        return stored

    def update_category(self, category: Category) -> Category:
        """Сохранить название/порядок/активность категории."""
        assert category.id is not None
        self._conn.execute(
            "UPDATE inventory_categories SET name = ?, sort = ?, active = ? WHERE id = ?",
            (category.name, category.sort, 1 if category.active else 0, category.id),
        )
        self._conn.commit()
        stored = self.get_category(int(category.id))
        assert stored is not None
        return stored

    # ── аппараты ───────────────────────────────────────────────────────

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> Item:
        return Item(
            id=row["id"],
            inv_number=row["inv_number"],
            serial_number=row["serial_number"],
            name=row["name"],
            category_id=row["category_id"],
            model=row["model"],
            year=row["year"],
            commissioned_at=row["commissioned_at"],
            location_id=row["location_id"],
            status=row["status"],
            note=row["note"],
            created_at=row["created_at"],
            created_by=row["created_by"],
            updated_at=row["updated_at"],
        )

    def get_item(self, item_id: int) -> Item | None:
        """Аппарат по id или None."""
        row = self._conn.execute(
            "SELECT * FROM inventory_items WHERE id = ?", (item_id,)
        ).fetchone()
        return self._row_to_item(row) if row else None

    def get_item_by_inv(self, inv_number: str) -> Item | None:
        """Аппарат по инвентарному номеру (без учёта регистра, и кириллица тоже)."""
        needle = inv_number.strip().casefold()
        if not needle:
            return None
        for row in self._conn.execute("SELECT * FROM inventory_items").fetchall():
            if row["inv_number"].strip().casefold() == needle:
                return self._row_to_item(row)
        return None

    def list_items(
        self,
        *,
        location_id: int | None = None,
        category_id: int | None = None,
        status: str | None = None,
        has_label: bool | None = None,
    ) -> list[Item]:
        """Аппараты с фильтрами; текстовый поиск — в сервисе."""
        where: list[str] = []
        params: list[object] = []
        if location_id is not None:
            where.append("location_id = ?")
            params.append(location_id)
        if category_id is not None:
            where.append("category_id = ?")
            params.append(category_id)
        if status is not None:
            where.append("status = ?")
            params.append(status)
        if has_label is True:
            where.append(
                "EXISTS (SELECT 1 FROM inventory_labels l "
                "WHERE l.item_id = inventory_items.id)"
            )
        elif has_label is False:
            where.append(
                "NOT EXISTS (SELECT 1 FROM inventory_labels l "
                "WHERE l.item_id = inventory_items.id)"
            )
        sql = "SELECT * FROM inventory_items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY inv_number COLLATE NOCASE, id"
        return [
            self._row_to_item(row) for row in self._conn.execute(sql, params).fetchall()
        ]

    def count_items(self) -> int:
        """Сколько аппаратов в базе."""
        return int(
            self._conn.execute("SELECT COUNT(*) FROM inventory_items").fetchone()[0]
        )

    def add_item(self, item: Item) -> Item:
        """Добавить аппарат; наружу отдаётся запись из БД."""
        cursor = self._conn.execute(
            "INSERT INTO inventory_items "
            "(inv_number, serial_number, name, category_id, model, year, "
            "commissioned_at, location_id, status, note, created_at, created_by, "
            "updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item.inv_number,
                item.serial_number,
                item.name,
                item.category_id,
                item.model,
                item.year,
                item.commissioned_at,
                item.location_id,
                item.status,
                item.note,
                item.created_at,
                item.created_by,
                item.updated_at,
            ),
        )
        self._conn.commit()
        assert cursor.lastrowid is not None
        stored = self.get_item(int(cursor.lastrowid))
        assert stored is not None
        return stored

    def update_item(self, item: Item) -> Item:
        """Сохранить поля аппарата (автор создания не меняется)."""
        assert item.id is not None
        self._conn.execute(
            "UPDATE inventory_items SET inv_number = ?, serial_number = ?, name = ?, "
            "category_id = ?, model = ?, year = ?, commissioned_at = ?, location_id = ?, "
            "status = ?, note = ?, updated_at = ? WHERE id = ?",
            (
                item.inv_number,
                item.serial_number,
                item.name,
                item.category_id,
                item.model,
                item.year,
                item.commissioned_at,
                item.location_id,
                item.status,
                item.note,
                item.updated_at,
                item.id,
            ),
        )
        self._conn.commit()
        stored = self.get_item(int(item.id))
        assert stored is not None
        return stored

    def stats(self) -> dict:
        """Сводка для обзорной страницы."""
        total = self.count_items()
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM inventory_items GROUP BY status"
        ).fetchall()
        by_status = {row["status"]: int(row["n"]) for row in rows}
        locations = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_locations WHERE active = 1"
            ).fetchone()[0]
        )
        operating_rooms = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_locations WHERE active = 1 AND kind = 'or'"
            ).fetchone()[0]
        )
        categories = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_categories WHERE active = 1"
            ).fetchone()[0]
        )
        with_label = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_items i "
                "WHERE EXISTS (SELECT 1 FROM inventory_labels l WHERE l.item_id = i.id)"
            ).fetchone()[0]
        )
        free_labels = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM inventory_labels WHERE item_id IS NULL"
            ).fetchone()[0]
        )
        return {
            "total": total,
            "by_status": by_status,
            "locations": locations,
            "operating_rooms": operating_rooms,
            "categories": categories,
            "with_label": with_label,
            "without_label": total - with_label,
            "free_labels": free_labels,
        }

    # ── события ────────────────────────────────────────────────────────

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            id=row["id"],
            item_id=row["item_id"],
            at=row["at"],
            by_id=row["by_id"],
            kind=row["kind"],
            note=row["note"],
            from_location_id=row["from_location_id"],
            to_location_id=row["to_location_id"],
        )

    def add_event(self, event: Event) -> Event:
        """Записать событие истории."""
        cursor = self._conn.execute(
            "INSERT INTO inventory_events "
            "(item_id, at, by_id, kind, note, from_location_id, to_location_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                event.item_id,
                event.at,
                event.by_id,
                event.kind,
                event.note,
                event.from_location_id,
                event.to_location_id,
            ),
        )
        self._conn.commit()
        assert cursor.lastrowid is not None
        row = self._conn.execute(
            "SELECT * FROM inventory_events WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
        assert row is not None
        return self._row_to_event(row)

    def list_events(self, item_id: int, limit: int = 20) -> list[Event]:
        """Последние события аппарата — новые первыми."""
        rows = self._conn.execute(
            "SELECT * FROM inventory_events WHERE item_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (item_id, limit),
        ).fetchall()
        return [self._row_to_event(row) for row in rows]

    # ── метки и партии ─────────────────────────────────────────────────

    @staticmethod
    def _row_to_batch(row: sqlite3.Row) -> LabelBatch:
        return LabelBatch(
            id=row["id"],
            created_at=row["created_at"],
            created_by=row["created_by"],
            copies=row["copies"],
            note=row["note"],
        )

    @staticmethod
    def _row_to_label(row: sqlite3.Row) -> Label:
        return Label(
            id=row["id"],
            token=row["token"],
            batch_id=row["batch_id"],
            item_id=row["item_id"],
            bound_at=row["bound_at"],
            bound_by=row["bound_by"],
            created_at=row["created_at"],
        )

    def create_label_batch(
        self, created_at: str, created_by: int, copies: int, note: str = ""
    ) -> LabelBatch:
        """Создать партию печати меток."""
        cursor = self._conn.execute(
            "INSERT INTO inventory_label_batches (created_at, created_by, copies, note) "
            "VALUES (?, ?, ?, ?)",
            (created_at, created_by, copies, note),
        )
        self._conn.commit()
        assert cursor.lastrowid is not None
        stored = self.get_label_batch(int(cursor.lastrowid))
        assert stored is not None
        return stored

    def get_label_batch(self, batch_id: int) -> LabelBatch | None:
        """Партия по id или None."""
        row = self._conn.execute(
            "SELECT * FROM inventory_label_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        return self._row_to_batch(row) if row else None

    def list_label_batches(self, limit: int = 30) -> list[LabelBatch]:
        """Последние партии — новые первыми."""
        rows = self._conn.execute(
            "SELECT * FROM inventory_label_batches ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._row_to_batch(row) for row in rows]

    def add_labels(self, batch_id: int, tokens: list[str], created_at: str) -> None:
        """Записать метки партии (токены уникальны по построению)."""
        self._conn.executemany(
            "INSERT INTO inventory_labels (token, batch_id, created_at) "
            "VALUES (?, ?, ?)",
            [(token, batch_id, created_at) for token in tokens],
        )
        self._conn.commit()

    def get_label_by_token(self, token: str) -> Label | None:
        """Метка по токену (токен хранится в верхнем регистре)."""
        row = self._conn.execute(
            "SELECT * FROM inventory_labels WHERE token = ?", (token,)
        ).fetchone()
        return self._row_to_label(row) if row else None

    def token_exists(self, token: str) -> bool:
        """Занят ли токен в пуле меток."""
        return (
            self._conn.execute(
                "SELECT 1 FROM inventory_labels WHERE token = ?", (token,)
            ).fetchone()
            is not None
        )

    def get_bound_label(self, item_id: int) -> Label | None:
        """Метка, привязанная к аппарату, или None."""
        row = self._conn.execute(
            "SELECT * FROM inventory_labels WHERE item_id = ? ORDER BY id LIMIT 1",
            (item_id,),
        ).fetchone()
        return self._row_to_label(row) if row else None

    def list_labels(
        self,
        *,
        batch_id: int | None = None,
        item_id: int | None = None,
        only_free: bool = False,
    ) -> list[Label]:
        """Метки с фильтрами: по партии, по аппарату или только свободные."""
        where: list[str] = []
        params: list[object] = []
        if batch_id is not None:
            where.append("batch_id = ?")
            params.append(batch_id)
        if item_id is not None:
            where.append("item_id = ?")
            params.append(item_id)
        if only_free:
            where.append("item_id IS NULL")
        sql = "SELECT * FROM inventory_labels"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id"
        return [
            self._row_to_label(row) for row in self._conn.execute(sql, params).fetchall()
        ]

    def list_bound_labels(self) -> list[Label]:
        """Все привязанные метки — для карты «аппарат → метка»."""
        rows = self._conn.execute(
            "SELECT * FROM inventory_labels WHERE item_id IS NOT NULL ORDER BY id"
        ).fetchall()
        return [self._row_to_label(row) for row in rows]

    def label_stats(self) -> dict:
        """Сколько меток всего, свободно и привязано."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN item_id IS NULL THEN 1 ELSE 0 END) AS free, "
            "SUM(CASE WHEN item_id IS NOT NULL THEN 1 ELSE 0 END) AS bound "
            "FROM inventory_labels"
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "free": int(row["free"] or 0),
            "bound": int(row["bound"] or 0),
        }

    def bind_label(
        self, label_id: int, item_id: int, bound_at: str, bound_by: int
    ) -> Label:
        """Привязать метку к аппарату."""
        self._conn.execute(
            "UPDATE inventory_labels "
            "SET item_id = ?, bound_at = ?, bound_by = ? WHERE id = ?",
            (item_id, bound_at, bound_by, label_id),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM inventory_labels WHERE id = ?", (label_id,)
        ).fetchone()
        assert row is not None
        return self._row_to_label(row)

    def unbind_label(self, label_id: int) -> None:
        """Освободить метку (исправление ошибки привязки)."""
        self._conn.execute(
            "UPDATE inventory_labels SET item_id = NULL, bound_at = NULL, "
            "bound_by = NULL WHERE id = ?",
            (label_id,),
        )
        self._conn.commit()
