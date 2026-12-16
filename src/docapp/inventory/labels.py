"""Подписи и справочные строки модуля «Инвентаризация» (ADM-0041).

Одно место, где живут русские названия статусов, видов локаций и полей —
чтобы шаблоны, сервис и события не расходились в словах.
"""

from __future__ import annotations

#: Статус аппарата. Локация и статус независимы (ТЗ-инвентаризация §4.4).
STATUS_IN_USE = "in_use"
STATUS_REPAIR = "repair"
STATUS_STORAGE_TEMP = "storage_temp"
STATUS_WRITTEN_OFF = "written_off"
STATUS_LOST = "lost"

STATUS_ORDER: tuple[str, ...] = (
    STATUS_IN_USE,
    STATUS_REPAIR,
    STATUS_STORAGE_TEMP,
    STATUS_WRITTEN_OFF,
    STATUS_LOST,
)

STATUS_LABELS: dict[str, str] = {
    STATUS_IN_USE: "В работе",
    STATUS_REPAIR: "В ремонте",
    STATUS_STORAGE_TEMP: "Передан на временное хранение",
    STATUS_WRITTEN_OFF: "Списан",
    STATUS_LOST: "Утерян",
}

#: Вид локации.
LOCATION_OR = "or"
LOCATION_STORAGE = "storage"
LOCATION_OUTSIDE = "outside"

LOCATION_KINDS: tuple[str, ...] = (LOCATION_OR, LOCATION_STORAGE, LOCATION_OUTSIDE)

LOCATION_KIND_LABELS: dict[str, str] = {
    LOCATION_OR: "Операционная",
    LOCATION_STORAGE: "Склад",
    LOCATION_OUTSIDE: "Вне отделения",
}

#: Названия полей карточки — для сообщений об ошибках и события «изменено».
FIELD_LABELS: dict[str, str] = {
    "inv_number": "инв. номер",
    "serial_number": "заводской номер",
    "name": "наименование",
    "category_id": "категория",
    "model": "модель",
    "year": "год выпуска",
    "commissioned_at": "дата ввода в эксплуатацию",
    "location_id": "локация",
    "note": "примечание",
    "status": "статус",
}

#: Виды событий истории аппарата.
EVENT_CREATED = "created"
EVENT_EDITED = "edited"
EVENT_MOVED = "moved"
EVENT_STATUS = "status"
EVENT_SCAN = "scan"
EVENT_LABEL_BOUND = "label_bound"
EVENT_LABEL_UNBOUND = "label_unbound"

EVENT_LABELS: dict[str, str] = {
    EVENT_CREATED: "Аппарат заведён",
    EVENT_EDITED: "Изменён",
    EVENT_MOVED: "Перемещён",
    EVENT_STATUS: "Статус изменён",
    EVENT_SCAN: "Отсканирован",
    EVENT_LABEL_BOUND: "Метка привязана",
    EVENT_LABEL_UNBOUND: "Метка отвязана",
}
