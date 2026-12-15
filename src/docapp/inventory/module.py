"""Модуль «Инвентаризация» для реестра приложения (ADR-0017, ADR-0041).

Своя схема `inventory_*` в единой БД, контейнер с сервисом и HTTP-адаптер.
Стартовые справочники (склад, «Вне отделения», категории) заполняются один
раз, пока таблицы пусты.
"""

from __future__ import annotations

from docapp.core.registry import AppContext, Module
from docapp.inventory.container import InventoryContainer
from docapp.inventory.router import router
from docapp.inventory.service import InventoryService
from docapp.inventory.store import SCHEMA, SqliteInventoryStore


def build(context: AppContext) -> InventoryContainer:
    """Собрать контейнер: хранилище и сервис; дополнить пустые справочники."""
    store = SqliteInventoryStore(context.db_path)
    service = InventoryService(store)
    service.ensure_defaults()
    return InventoryContainer(store=store, service=service)


MODULE = Module(
    name="inventory",
    schema=SCHEMA,
    build=build,
    router=router,
)
