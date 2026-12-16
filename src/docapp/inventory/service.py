"""Правила модуля «Инвентаризация» (ADR-0041, ADR-0042).

Проверки полей, уникальность инвентарного номера (когда он заполнен), пул
заранее напечатанных QR-меток и их привязка к аппарату, стартовые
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
    Label,
    LabelBatch,
    Location,
    SqliteInventoryStore,
)

#: Алфавит токена: 32 знака без 0/O/1/I — чтобы код с наклейки не читался неверно.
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

#: Сколько меток можно напечатать одной партией и копий на метку.
MAX_LABELS_PER_BATCH = 500
ALLOWED_COPIES = (1, 2, 3)

#: Сетка печати наклеек 35×35 мм на A4: колонок × LABEL_ROWS = наклеек на лист.
#: Колонок выбираем столько, чтобы копии одной метки стояли в одном ряду:
#: 1 копия → 5×7 = 35, 2 копии → 4×7 = 28, 3 копии → 3×7 = 21.
LABEL_ROWS = 7
LABEL_COLUMNS: dict[int, int] = {1: 5, 2: 4, 3: 3}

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
    """Правила картотеки, справочников, меток и истории аппаратуры."""

    def __init__(self, store: SqliteInventoryStore) -> None:
        self._store = store

    # ── стартовые справочники ──────────────────────────────────────────

    def ensure_defaults(self) -> None:
        """Первые локации и категории: только если таблицы ещё пусты."""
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

    def default_storage_location(self) -> Location | None:
        """Локация «Склад» по умолчанию (первая из вида «склад»)."""
        for location in self._store.list_locations():
            if location.kind == labels.LOCATION_STORAGE:
                return location
        return None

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

    def resolve_category(self, name: object) -> Category:
        """Найти категорию по названию или завести новую (для формы и импорта)."""
        clean = self._clean(name, "название категории", max_len=80, required=True)
        existing = self._store.get_category_by_name(clean)
        if existing is not None:
            if not existing.active:
                raise InventoryError(f"Категория «{existing.name}» скрыта — выберите другую")
            return existing
        try:
            return self._store.add_category(clean)
        except sqlite3.IntegrityError:
            again = self._store.get_category_by_name(clean)
            if again is not None:
                return again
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
                         building: object = "", floor: object = "",
                         name: object = "") -> tuple[str, dict[str, str]]:
        """Проверить поля локации и вернуть вид и набор полей.

        У операционной обязательны название и номер (два имени, как в
        отделении: «Урология левая» и «49»); база, корпус и этаж —
        необязательные уточнения. У склада и внешней локации — название.
        """
        kind_text = ("" if kind is None else str(kind)).strip()
        if kind_text not in labels.LOCATION_KINDS:
            raise InventoryError("Выберите вид локации")
        fields = {
            "number": self._clean(number, "номер операционной", max_len=20),
            "base": self._clean(base, "база", max_len=60),
            "building": self._clean(building, "корпус", max_len=80),
            "floor": self._clean(floor, "этаж", max_len=20),
            "name": self._clean(name, "название локации", max_len=120),
        }
        if kind_text == labels.LOCATION_OR:
            if not fields["name"]:
                raise InventoryError("Укажите название операционной")
            if not fields["number"]:
                raise InventoryError("Укажите номер операционной")
        else:
            if not fields["name"]:
                raise InventoryError("Укажите название локации")
            for key in ("number", "base", "building", "floor"):
                fields[key] = ""
        return kind_text, fields

    def _check_location_unique(self, kind: str, name: str, number: str,
                               exclude_id: int | None = None) -> None:
        """Операционная уникальна по названию и по номеру (без учёта регистра)."""
        if kind != labels.LOCATION_OR:
            return
        for location in self._store.list_locations(include_inactive=True):
            if location.id == exclude_id or location.kind != labels.LOCATION_OR:
                continue
            if location.number.casefold() == number.casefold():
                raise InventoryError(
                    f"Операционная с номером №{number} уже есть: {location.label}"
                )
            if location.name.casefold() == name.casefold():
                raise InventoryError(
                    f"Операционная «{location.name}» уже есть: {location.label}"
                )

    def add_location(self, *, kind: object, number: object = "", base: object = "",
                     building: object = "", floor: object = "",
                     name: object = "") -> Location:
        """Добавить локацию в справочник."""
        kind_text, fields = self._location_fields(
            kind=kind, number=number, base=base, building=building,
            floor=floor, name=name,
        )
        self._check_location_unique(kind_text, fields["name"], fields["number"])
        return self._store.add_location(
            Location(id=None, kind=kind_text, **fields)
        )

    def update_location(self, location_id: int, *, kind: object, number: object = "",
                        base: object = "", building: object = "", floor: object = "",
                        name: object = "") -> Location:
        """Сохранить поля локации; архив/возврат — отдельным действием."""
        location = self._store.get_location(location_id)
        if location is None:
            raise InventoryError("Локация не найдена")
        kind_text, fields = self._location_fields(
            kind=kind, number=number, base=base, building=building,
            floor=floor, name=name,
        )
        self._check_location_unique(
            kind_text, fields["name"], fields["number"], exclude_id=location.id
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
        has_label: bool | None = None,
    ) -> list[Item]:
        """Картотека с фильтрами и поиском по номеру/названию/модели."""
        items = self._store.list_items(
            location_id=location_id,
            category_id=category_id,
            status=status,
            has_label=has_label,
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

    def find_items(self, inv: str = "", serial: str = "") -> list[Item]:
        """Поиск для регистрации: по инвентарному и/или заводскому номеру.

        Возвращает все совпадения (заводской «271» может встретиться трижды);
        поиск — по вхождению без учёта регистра, поэтому «бн» и пустые не
        мешают. Оба поля пустые — пустой список.
        """
        inv_needle = (inv or "").strip().casefold()
        serial_needle = (serial or "").strip().casefold()
        if not inv_needle and not serial_needle:
            return []
        result: list[Item] = []
        for item in self._store.list_items():
            if inv_needle and inv_needle not in item.inv_number.casefold():
                continue
            if serial_needle and serial_needle not in item.serial_number.casefold():
                continue
            result.append(item)
        return result

    def find_items_any(self, query: str = "") -> list[Item]:
        """Поиск для регистрации одним полем: совпадение в инв. или заводском.

        По вхождению без учёта регистра, возвращаются все совпадения.
        Пустой запрос — пустой список.
        """
        needle = (query or "").strip().casefold()
        if not needle:
            return []
        return [
            item
            for item in self._store.list_items()
            if needle in item.inv_number.casefold()
            or needle in item.serial_number.casefold()
        ]

    def get_item(self, item_id: int) -> Item | None:
        """Аппарат по id или None."""
        return self._store.get_item(item_id)

    def item_label(self, item_id: int) -> Label | None:
        """Метка, привязанная к аппарату, или None."""
        return self._store.get_bound_label(item_id)

    def label_map(self) -> dict[int, Label]:
        """Карта «id аппарата → привязанная метка» для списков."""
        return {
            label.item_id: label
            for label in self._store.list_bound_labels()
            if label.item_id is not None
        }

    @staticmethod
    def _normalize_token(token: object) -> str:
        """Токен из поля или QR-ссылки: последний сегмент в верхнем регистре."""
        text = ("" if token is None else str(token)).strip()
        if not text:
            return ""
        if "/" in text:
            text = text.rstrip("/").rsplit("/", 1)[-1]
        return text.upper()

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
        """Проверить поля карточки и вернуть набор для записи.

        Обязательны наименование, категория и локация; инвентарный и заводской
        номера — нет (решение владельца 16.12.2026). Инвентарный номер, если
        заполнен, уникален без учёта регистра.
        """
        inv = self._clean(inv_number, "Инв. номер", max_len=50)
        serial = self._clean(serial_number, "Заводской номер", max_len=100)
        item_name = self._clean(name, "Наименование", max_len=400, required=True)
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

        if inv:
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

    def create_item(self, by_id: int, *, inv_number: object = "",
                    serial_number: object = "", name: object, category_id: object,
                    location_id: object, model: object = "", year: object = None,
                    commissioned_at: object = "", note: object = "",
                    origin: str = "") -> Item:
        """Завести аппарат (без QR-метки — её привязывают отдельно)."""
        fields = self._item_fields(
            inv_number=inv_number, serial_number=serial_number, name=name,
            category_id=category_id, location_id=location_id, model=model,
            year=year, commissioned_at=commissioned_at, note=note,
        )
        now = _now()
        item = Item(
            id=None, status=labels.STATUS_IN_USE,
            created_at=now, created_by=by_id, updated_at=now, **fields,
        )
        try:
            stored = self._store.add_item(item)
        except sqlite3.IntegrityError:
            raise InventoryError(
                "Аппарат с инв. номером "
                f"«{fields['inv_number']}» уже есть"
            ) from None
        assert stored.id is not None
        self._store.add_event(
            Event(id=None, item_id=stored.id, at=now, by_id=by_id,
                  kind=labels.EVENT_CREATED, note=origin)
        )
        return stored

    def update_item(self, by_id: int, item_id: int, *, inv_number: object = "",
                    serial_number: object = "", name: object, category_id: object,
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

    # ── метки QR ────────────────────────────────────────────────────────

    def create_label_batch(self, by_id: int, count: object, copies: object = 2,
                           note: str = "") -> LabelBatch:
        """Напечатать партию заранее: N меток, у каждой `copies` копий.

        В базе хранится одна метка = один токен; копии — тот же токен на
        печати (решение владельца 16.12.2026). Метки свободны до привязки.
        """
        try:
            count_value = int(str(count).strip())
        except ValueError:
            raise InventoryError("Сколько меток — целое число") from None
        if count_value < 1 or count_value > MAX_LABELS_PER_BATCH:
            raise InventoryError(
                f"Меток за раз — от 1 до {MAX_LABELS_PER_BATCH}"
            )
        try:
            copies_value = int(str(copies).strip())
        except ValueError:
            raise InventoryError("Копий на метку — 1, 2 или 3") from None
        if copies_value not in ALLOWED_COPIES:
            raise InventoryError("Копий на метку — 1, 2 или 3")
        now = _now()
        batch = self._store.create_label_batch(now, by_id, copies_value, note)
        assert batch.id is not None
        tokens = [self._new_token() for _ in range(count_value)]
        self._store.add_labels(batch.id, tokens, now)
        return batch

    def label_stats(self) -> dict:
        """Сколько меток всего, свободно и привязано."""
        return self._store.label_stats()

    def list_label_batches(self, limit: int = 30) -> list[LabelBatch]:
        """Последние партии печати."""
        return self._store.list_label_batches(limit)

    def get_label_batch(self, batch_id: int) -> LabelBatch | None:
        """Партия по id или None."""
        return self._store.get_label_batch(batch_id)

    def labels_for_batch(self, batch_id: int) -> list[Label]:
        """Метки партии по порядку."""
        return self._store.list_labels(batch_id=batch_id)

    def lookup_label(self, token: str) -> tuple[Label | None, Item | None]:
        """Метка по токену и аппарат, к которому она привязана (или None)."""
        clean = self._normalize_token(token)
        if not clean:
            return None, None
        label = self._store.get_label_by_token(clean)
        if label is None:
            return None, None
        item = (
            self._store.get_item(label.item_id)
            if label.item_id is not None
            else None
        )
        return label, item

    def _registration_location(self, location_id: object) -> Location:
        """Проверить локацию для привязки метки."""
        location = self._store.get_location(
            self._parse_id(location_id, "Выберите локацию")
        )
        if location is None:
            raise InventoryError("Локация не найдена")
        if not location.active:
            raise InventoryError("Локация в архиве — выберите другую")
        return location

    def _validate_label(self, token: object, item_id: int | None) -> Label:
        """Проверить метку перед привязкой; вернуть её или понятную ошибку."""
        clean = self._normalize_token(token)
        if not clean:
            raise InventoryError("Отсканируйте QR-метку или введите код с наклейки")
        label = self._store.get_label_by_token(clean)
        if label is None:
            raise InventoryError("Метка не найдена — проверьте код")
        if label.item_id is not None:
            if item_id is not None and label.item_id == item_id:
                raise InventoryError("Эта метка уже привязана к этому оборудованию")
            other = self._store.get_item(label.item_id)
            description = ""
            if other is not None:
                description = f"«{other.name}»"
                if other.inv_number:
                    description += f", инв. № {other.inv_number}"
            raise InventoryError(
                "Метка привязана к другому оборудованию"
                + (f": {description}" if description else "")
            )
        return label

    def _bind_label_record(self, label: Label, item: Item, by_id: int,
                           location: Location, now: str) -> Item:
        """Записать привязку метки и (если нужно) переезд аппарата."""
        assert label.id is not None
        assert item.id is not None
        self._store.bind_label(label.id, item.id, now, by_id)
        updated = item
        if item.location_id != location.id:
            old_location = self._store.get_location(item.location_id)
            updated = self._store.update_item(
                replace(item, location_id=location.id, updated_at=now)
            )
            self._store.add_event(
                Event(
                    id=None, item_id=item.id, at=now, by_id=by_id,
                    kind=labels.EVENT_MOVED,
                    note=f"{old_location.label if old_location else item.location_id} → "
                         f"{location.label}",
                    from_location_id=item.location_id,
                    to_location_id=location.id,
                )
            )
        self._store.add_event(
            Event(
                id=None, item_id=item.id, at=now, by_id=by_id,
                kind=labels.EVENT_LABEL_BOUND,
                note=f"{label.token} · {location.label}",
                to_location_id=location.id,
            )
        )
        return updated

    def bind_label(self, by_id: int, item_id: int, token: object,
                   location_id: object) -> Item:
        """Привязать свободную метку к существующему аппарату и задать локацию."""
        item = self._store.get_item(item_id)
        if item is None:
            raise InventoryError("Аппарат не найден")
        existing = self._store.get_bound_label(item_id)
        if existing is not None:
            raise InventoryError(
                f"У аппарата уже есть метка {existing.token} — одна метка на единицу"
            )
        label = self._validate_label(token, item_id)
        location = self._registration_location(location_id)
        now = _now()
        self._bind_label_record(label, item, by_id, location, now)
        stored = self._store.get_item(item_id)
        assert stored is not None
        return stored

    def register_new_item(self, by_id: int, *, inv_number: object = "",
                          serial_number: object = "", name: object,
                          category_id: object, location_id: object,
                          model: object = "", year: object = None,
                          commissioned_at: object = "", note: object = "",
                          token: object) -> Item:
        """Завести новый аппарат и сразу привязать к нему метку.

        Метка проверяется до создания карточки: если код занят другим
        оборудованием, аппарат не появится.
        """
        location = self._registration_location(location_id)
        label = self._validate_label(token, None)
        fields = self._item_fields(
            inv_number=inv_number, serial_number=serial_number, name=name,
            category_id=category_id, location_id=location.id, model=model,
            year=year, commissioned_at=commissioned_at, note=note,
        )
        now = _now()
        item = Item(
            id=None, status=labels.STATUS_IN_USE,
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
                  kind=labels.EVENT_CREATED, note="регистрация на обходе")
        )
        self._bind_label_record(label, stored, by_id, location, now)
        result = self._store.get_item(stored.id)
        assert result is not None
        return result

    def unbind_label(self, by_id: int, item_id: int) -> Item:
        """Освободить метку аппарата (исправление ошибки привязки)."""
        item = self._store.get_item(item_id)
        if item is None:
            raise InventoryError("Аппарат не найден")
        label = self._store.get_bound_label(item_id)
        if label is None:
            raise InventoryError("У аппарата нет привязанной метки")
        assert label.id is not None
        self._store.unbind_label(label.id)
        self._store.add_event(
            Event(id=None, item_id=item_id, at=_now(), by_id=by_id,
                  kind=labels.EVENT_LABEL_UNBOUND, note=label.token)
        )
        return item

    # ── импорт картотеки ───────────────────────────────────────────────

    def import_items(self, by_id: int, rows, location_id: int,
                     origin: str = "импорт из Excel") -> dict:
        """Залить строки Excel в картотеку; дубли по инв. номеру пропускаются.

        `rows` — объекты с полями inv_number, serial_number, name, category,
        commissioned_at, note (см. `import_xls.ImportRow`).
        """
        location = self._registration_location(location_id)
        result = {"imported": 0, "skipped": 0, "errors": []}
        for row in rows:
            raw_name = str(getattr(row, "name", "") or "")
            try:
                item_name = self._clean(
                    raw_name, "Наименование", max_len=400, required=True
                )
                inv = self._clean(
                    getattr(row, "inv_number", ""), "Инв. номер", max_len=50
                )
                if inv and self._store.get_item_by_inv(inv) is not None:
                    result["skipped"] += 1
                    continue
                category = self.resolve_category(
                    getattr(row, "category", "") or "Прочее"
                )
                self.create_item(
                    by_id,
                    inv_number=inv,
                    serial_number=getattr(row, "serial_number", ""),
                    name=item_name,
                    category_id=category.id,
                    location_id=location.id,
                    commissioned_at=getattr(row, "commissioned_at", ""),
                    note=getattr(row, "note", "") or "",
                    origin=origin,
                )
                result["imported"] += 1
            except InventoryError as exc:
                result["errors"].append(f"{raw_name[:60]}: {exc}")
        return result

    # ── история и сводка ───────────────────────────────────────────────

    def list_events(self, item_id: int, limit: int = 20) -> list[Event]:
        """Последние события аппарата."""
        return self._store.list_events(item_id, limit)

    def stats(self) -> dict:
        """Сводка для обзора раздела."""
        return self._store.stats()
