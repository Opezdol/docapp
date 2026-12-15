"""Правила модуля «Инвентаризация» (ADR-0041).

Проверки полей, уникальность инвентарного номера, токен QR, стартовые
справочники и события истории. Доступа здесь нет — его проверяет роутер по
таблице `core/access`; сотрудников сервис не читает (их имена подставляет
роутер через интерфейс `people`).
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import replace
from datetime import date, datetime

from docapp.inventory import labels
from docapp.inventory.store import (
    Category,
    Event,
    Item,
    Location,
    SqliteInventoryStore,
)

#: Алфавит токена: 32 знака без 0/O/1/I — чтобы код из QR не читался неверно.
TOKEN_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
TOKEN_LENGTH = 8

#: Стартовые категории: заполняются, только пока таблица категорий пуста.
DEFAULT_CATEGORIES: tuple[str, ...] = (
    "Наркозный аппарат",
    "ИВЛ",
    "Инфузомат",
    "Дефибриллятор",
    "Монитор",
    "Отсос",
)

#: Поля карточки, правка которых попадает в событие «изменён» (локация — отдельно).
_EDITED_FIELDS: tuple[str, ...] = (
    "inv_number",
    "serial_number",
    "name",
    "category_id",
    "model",
    "year",
    "commissioned_at",
    "note",
)


class InventoryError(ValueError):
    """Ошибка правил инвентаризации: показывается человеку текстом."""


def _now() -> str:
    """Текущее время ISO-строкой — как у остальных хранилищ."""
    return datetime.now().isoformat(timespec="seconds")


class InventoryService:
    """Правила картотеки, справочников и истории аппаратуры."""

    def __init__(self, store: SqliteInventoryStore) -> None:
        self._store = store

    # ── стартовые справочники ──────────────────────────────────────────

    def ensure_defaults(self) -> None:
        """Первые локации и категории: только если таблицы ещё пусты.

        Дальше источник правды — БД: старшая/заведующий правят справочники
        сами, и удалённое не возвращается при следующем старте приложения.
        """
        if self._store.count_locations() == 0:
            self._store.add_location(
                Location(id=None, kind=labels.LOCATION_STORAGE, name="Склад")
            )
            self._store.add_location(
                Location(id=None, kind=labels.LOCATION_OUTSIDE, name="Вне отделения")
            )
        if self._store.count_categories() == 0:
            for name in DEFAULT_CATEGORIES:
                self._store.add_category(name)

    # ── общие проверки ────────────────────────────────────────────────

    @staticmethod
    def _clean(value: object, label: str, *, max_len: int, required: bool = False) -> str:
        """Обрезать пробелы и проверить длину поля."""
        text = ("" if value is None else str(value)).strip()
        if required and not text:
            raise InventoryError(f"Заполните поле «{label}»")
        if len(text) > max_len:
            raise InventoryError(f"Поле «{label}» — не длиннее {max_len} символов")
        return text

    @staticmethod
    def _parse_id(value: object, message: str) -> int:
        """Числовой id из формы; пустое или мусор — понятная ошибка."""
        if value is None or value == "":
            raise InventoryError(message)
        try:
            return int(value)
        except (TypeError, ValueError):
            raise InventoryError(message) from None

    @staticmethod
    def _parse_year(value: object) -> int | None:
        """Год выпуска: пусто — None, иначе число в разумных пределах."""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        try:
            year = int(text)
        except ValueError:
            raise InventoryError("Год выпуска — целое число, например 2021") from None
        upper = datetime.now().year + 1
        if year < 1980 or year > upper:
            raise InventoryError(f"Год выпуска — от 1980 до {upper}")
        return year

    @staticmethod
    def _parse_date(value: object) -> str:
        """Дата ввода в эксплуатацию: пусто или ГГГГ-ММ-ДД."""
        text = ("" if value is None else str(value)).strip()
        if not text:
            return ""
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise InventoryError(
                "Дата ввода в эксплуатацию — в формате ГГГГ-ММ-ДД"
            ) from None

    # ── категории ──────────────────────────────────────────────────────

    def list_categories(self, include_inactive: bool = False) -> list[Category]:
        """Категории по порядку."""
        return self._store.list_categories(include_inactive)

    def get_category(self, category_id: int) -> Category | None:
        """Категория по id или None."""
        return self._store.get_category(category_id)

    def add_category(self, name: object) -> Category:
        """Добавить категорию; повтор названия (без учёта регистра) — ошибка."""
        clean = self._clean(name, "название категории", max_len=80, required=True)
        if self._store.get_category_by_name(clean) is not None:
            raise InventoryError(f"Категория «{clean}» уже есть")
        try:
            return self._store.add_category(clean)
        except sqlite3.IntegrityError:
            raise InventoryError(f"Категория «{clean}» уже есть") from None

    def rename_category(self, category_id: int, name: object) -> Category:
        """Переименовать категорию."""
        category = self._store.get_category(category_id)
        if category is None:
            raise InventoryError("Категория не найдена")
        clean = self._clean(name, "название категории", max_len=80, required=True)
        existing = self._store.get_category_by_name(clean)
        if existing is not None and existing.id != category.id:
            raise InventoryError(f"Категория «{clean}» уже есть")
        try:
            return self._store.update_category(replace(category, name=clean))
        except sqlite3.IntegrityError:
            raise InventoryError(f"Категория «{clean}» уже есть") from None

    def set_category_active(self, category_id: int, active: bool) -> Category:
        """Скрыть категорию или вернуть в список."""
        category = self._store.get_category(category_id)
        if category is None:
            raise InventoryError("Категория не найдена")
        return self._store.update_category(replace(category, active=bool(active)))

    # ── локации ────────────────────────────────────────────────────────

    def list_locations(self, include_inactive: bool = False) -> list[Location]:
        """Локации: операционные, склад, внешние."""
        return self._store.list_locations(include_inactive)

    def get_location(self, location_id: int) -> Location | None:
        """Локация по id или None."""
        return self._store.get_location(location_id)

    def _location_fields(self, *, kind: object, number: object = "", base: object = "",
                         building: object = "", floor: object = "", profile: object = "",
                         name: object = "") -> tuple[str, dict[str, str]]:
        """Проверить поля локации и вернуть вид и набор полей.

        У операционной обязательны номер и база, у склада и внешней локации —
        название; прочие поля у не-операционных очищаются.
        """
        kind_text = ("" if kind is None else str(kind)).strip()
        if kind_text not in labels.LOCATION_KINDS:
            raise InventoryError("Выберите вид локации")
        fields = {
            "number": self._clean(number, "номер операционной", max_len=20),
            "base": self._clean(base, "база", max_len=60),
            "building": self._clean(building, "корпус", max_len=80),
            "floor": self._clean(floor, "этаж", max_len=20),
            "profile": self._clean(profile, "профиль", max_len=120),
            "name": self._clean(name, "название локации", max_len=120),
        }
        if kind_text == labels.LOCATION_OR:
            if not fields["number"]:
                raise InventoryError("Укажите номер операционной")
            if not fields["base"]:
                raise InventoryError("Укажите базу операционной")
        else:
            if not fields["name"]:
                raise InventoryError("Укажите название локации")
            for key in ("number", "base", "building", "floor", "profile"):
                fields[key] = ""
        return kind_text, fields

    def _check_location_unique(self, kind: str, base: str, number: str,
                               exclude_id: int | None = None) -> None:
        """Операционная уникальна по паре (база, номер)."""
        if kind != labels.LOCATION_OR:
            return
        for location in self._store.list_locations(include_inactive=True):
            if location.id == exclude_id or location.kind != labels.LOCATION_OR:
                continue
            if (
                location.base.casefold() == base.casefold()
                and location.number.casefold() == number.casefold()
            ):
                raise InventoryError(
                    f"Операционная {base} №{number} уже есть в справочнике"
                )

    def add_location(self, *, kind: object, number: object = "", base: object = "",
                     building: object = "", floor: object = "", profile: object = "",
                     name: object = "") -> Location:
        """Добавить локацию в справочник."""
        kind_text, fields = self._location_fields(
            kind=kind, number=number, base=base, building=building,
            floor=floor, profile=profile, name=name,
        )
        self._check_location_unique(kind_text, fields["base"], fields["number"])
        return self._store.add_location(
            Location(id=None, kind=kind_text, **fields)
        )

    def update_location(self, location_id: int, *, kind: object, number: object = "",
                        base: object = "", building: object = "", floor: object = "",
                        profile: object = "", name: object = "") -> Location:
        """Сохранить поля локации; архив/возврат — отдельным действием."""
        location = self._store.get_location(location_id)
        if location is None:
            raise InventoryError("Локация не найдена")
        kind_text, fields = self._location_fields(
            kind=kind, number=number, base=base, building=building,
            floor=floor, profile=profile, name=name,
        )
        self._check_location_unique(
            kind_text, fields["base"], fields["number"], exclude_id=location.id
        )
        return self._store.update_location(
            replace(location, kind=kind_text, **fields)
        )

    def set_location_active(self, location_id: int, active: bool) -> Location:
        """Убрать локацию в архив (только если она пуста) или вернуть."""
        location = self._store.get_location(location_id)
        if location is None:
            raise InventoryError("Локация не найдена")
        if not active:
            assert location.id is not None
            count = self._store.count_items_at_location(location.id)
            if count:
                raise InventoryError(
                    f"В локации «{location.label}» числится аппаратов: {count} — "
                    "сначала переместите их"
                )
        self._store.set_location_active(location_id, bool(active))
        updated = self._store.get_location(location_id)
        assert updated is not None
        return updated

    # ── аппараты ───────────────────────────────────────────────────────

    def list_items(
        self,
        *,
        q: str = "",
        location_id: int | None = None,
        category_id: int | None = None,
        status: str | None = None,
    ) -> list[Item]:
        """Картотека с фильтрами и поиском по номеру/названию/модели."""
        items = self._store.list_items(
            location_id=location_id, category_id=category_id, status=status
        )
        needle = (q or "").strip().casefold()
        if not needle:
            return items
        return [
            item
            for item in items
            if needle
            in " ".join(
                (item.inv_number, item.serial_number, item.name, item.model)
            ).casefold()
        ]

    def get_item(self, item_id: int) -> Item | None:
        """Аппарат по id или None."""
        return self._store.get_item(item_id)

    def get_item_by_token(self, token: str) -> Item | None:
        """Аппарат по токену QR или None."""
        return self._store.get_item_by_token((token or "").strip())

    def _new_token(self) -> str:
        """Свободный токен QR: 8 знаков из алфавита без похожих символов."""
        for _ in range(100):
            token = "".join(
                secrets.choice(TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH)
            )
            if not self._store.token_exists(token):
                return token
        raise RuntimeError("Не удалось подобрать свободный токен QR")

    def _item_fields(self, *, inv_number: object, serial_number: object, name: object,
                     category_id: object, location_id: object, model: object = "",
                     year: object = None, commissioned_at: object = "",
                     note: object = "", current: Item | None = None) -> dict:
        """Проверить поля карточки и вернуть набор для записи."""
        inv = self._clean(inv_number, "Инв. номер", max_len=50, required=True)
        serial = self._clean(serial_number, "Заводской номер", max_len=100, required=True)
        item_name = self._clean(name, "Наименование", max_len=200, required=True)
        model_text = self._clean(model, "Модель", max_len=120)
        note_text = self._clean(note, "Примечание", max_len=1000)
        year_value = self._parse_year(year)
        date_value = self._parse_date(commissioned_at)

        category = self._store.get_category(
            self._parse_id(category_id, "Выберите категорию")
        )
        if category is None:
            raise InventoryError("Категория не найдена")
        if not category.active and (
            current is None or category.id != current.category_id
        ):
            raise InventoryError("Категория скрыта — выберите другую")

        location = self._store.get_location(
            self._parse_id(location_id, "Выберите локацию")
        )
        if location is None:
            raise InventoryError("Локация не найдена")
        if not location.active and (
            current is None or location.id != current.location_id
        ):
            raise InventoryError("Локация в архиве — выберите другую")

        existing = self._store.get_item_by_inv(inv)
        if existing is not None and (current is None or existing.id != current.id):
            raise InventoryError(
                f"Аппарат с инв. номером «{inv}» уже есть: {existing.name}"
            )

        return {
            "inv_number": inv,
            "serial_number": serial,
            "name": item_name,
            "category_id": category.id,
            "model": model_text,
            "year": year_value,
            "commissioned_at": date_value,
            "location_id": location.id,
            "note": note_text,
        }

    def create_item(self, by_id: int, *, inv_number: object, serial_number: object,
                    name: object, category_id: object, location_id: object,
                    model: object = "", year: object = None,
                    commissioned_at: object = "", note: object = "") -> Item:
        """Завести аппарат: токен QR, статус «в работе», событие «создан»."""
        fields = self._item_fields(
            inv_number=inv_number, serial_number=serial_number, name=name,
            category_id=category_id, location_id=location_id, model=model,
            year=year, commissioned_at=commissioned_at, note=note,
        )
        now = _now()
        item = Item(
            id=None, token=self._new_token(), status=labels.STATUS_IN_USE,
            created_at=now, created_by=by_id, updated_at=now, **fields,
        )
        try:
            stored = self._store.add_item(item)
        except sqlite3.IntegrityError:
            raise InventoryError(
                f"Аппарат с инв. номером «{fields['inv_number']}» уже есть"
            ) from None
        assert stored.id is not None
        self._store.add_event(
            Event(id=None, item_id=stored.id, at=now, by_id=by_id,
                  kind=labels.EVENT_CREATED)
        )
        return stored

    def update_item(self, by_id: int, item_id: int, *, inv_number: object,
                    serial_number: object, name: object, category_id: object,
                    location_id: object, model: object = "", year: object = None,
                    commissioned_at: object = "", note: object = "") -> Item:
        """Сохранить карточку; в историю — какие поля изменены и переезд."""
        item = self._store.get_item(item_id)
        if item is None:
            raise InventoryError("Аппарат не найден")
        fields = self._item_fields(
            inv_number=inv_number, serial_number=serial_number, name=name,
            category_id=category_id, location_id=location_id, model=model,
            year=year, commissioned_at=commissioned_at, note=note, current=item,
        )
        now = _now()
        updated = replace(item, updated_at=now, **fields)
        if updated == item:
            return item
        try:
            stored = self._store.update_item(updated)
        except sqlite3.IntegrityError:
            raise InventoryError(
                f"Аппарат с инв. номером «{fields['inv_number']}» уже есть"
            ) from None
        assert stored.id is not None
        changed = [
            labels.FIELD_LABELS[field]
            for field in _EDITED_FIELDS
            if getattr(item, field) != getattr(stored, field)
        ]
        if changed:
            self._store.add_event(
                Event(id=None, item_id=stored.id, at=now, by_id=by_id,
                      kind=labels.EVENT_EDITED, note=", ".join(changed))
            )
        if item.location_id != stored.location_id:
            old_location = self._store.get_location(item.location_id)
            new_location = self._store.get_location(stored.location_id)
            self._store.add_event(
                Event(
                    id=None, item_id=stored.id, at=now, by_id=by_id,
                    kind=labels.EVENT_MOVED,
                    note=f"{old_location.label if old_location else item.location_id} → "
                         f"{new_location.label if new_location else stored.location_id}",
                    from_location_id=item.location_id,
                    to_location_id=stored.location_id,
                )
            )
        return stored

    def list_events(self, item_id: int, limit: int = 20) -> list[Event]:
        """Последние события аппарата."""
        return self._store.list_events(item_id, limit)

    def stats(self) -> dict:
        """Сводка для обзора раздела."""
        return self._store.stats()
