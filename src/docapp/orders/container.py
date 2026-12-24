"""Контейнер модуля «Приказы»: один сервис с файловым индексом."""

from __future__ import annotations

from dataclasses import dataclass

from docapp.orders.service import OrdersService


@dataclass(frozen=True)
class OrdersContainer:
    service: OrdersService
