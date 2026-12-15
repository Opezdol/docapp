"""Контейнер модуля «Инвентаризация» (ADR-0017, ADR-0041).

Отдельно от `module.py`, чтобы роутер импортировал тип контейнера без цикла.
"""

from __future__ import annotations

from dataclasses import dataclass

from docapp.inventory.service import InventoryService
from docapp.inventory.store import SqliteInventoryStore


@dataclass(frozen=True)
class InventoryContainer:
    """Хранилище и сервис картотеки аппаратуры."""

    store: SqliteInventoryStore
    service: InventoryService
