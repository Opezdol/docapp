"""Реестр модулей приложения: что подключено и чем владеет (ADR-0017).

Единственное место, где перечислены модули приложения. Добавить раздел — добавить
сюда одну строку и файл `module.py` в его пакете.

Порядок значим: модуль может взять интерфейс соседа, объявленного раньше
(`context.containers`). Поэтому `people` (справочник сотрудников) идёт первым,
`records` (записи анестезий) — до «Распределения», которое их читает.
`signatures` (подписи сотрудников) идёт вторым: подпись ссылается на сотрудника,
а раздел «Кровь» возьмёт её интерфейс позже.

База данных одна на все модули (ADR-0016): путь приходит из AppContext, ни один
модуль его не ищет сам. Версия схемы ведётся на модуль — у каждого владельца своя.
"""

from __future__ import annotations

from docapp.admin.module import MODULE as ADMIN
from docapp.core.registry import Module
from docapp.distribution.module import MODULE as DISTRIBUTION
from docapp.duty.module import MODULE as DUTY
from docapp.inventory.module import MODULE as INVENTORY
from docapp.needs.module import MODULE as NEEDS
from docapp.orders.module import MODULE as ORDERS
from docapp.people.module import MODULE as PEOPLE
from docapp.records.module import MODULE as RECORDS
from docapp.scales.module import MODULE as SCALES
from docapp.signatures.module import MODULE as SIGNATURES
from docapp.wiki.module import MODULE as COMPENDIUM

#: Модули приложения в порядке подключения (порядок = порядок сборки).
MODULES: tuple[Module, ...] = (
    PEOPLE,
    ADMIN,
    SIGNATURES,
    RECORDS,
    SCALES,
    COMPENDIUM,
    ORDERS,
    NEEDS,
    DUTY,
    DISTRIBUTION,
    INVENTORY,
)
