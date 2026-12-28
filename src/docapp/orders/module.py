"""Модуль «Приказы» для реестра приложения (ADR-0017, ADR-0043, ADR-0047).

Источник правды о приказах — файлы корпуса в `DOCAPP_ORDERS_DIR` (по умолчанию
`data/orders`): индекс строится в памяти при сборке и перечитывается по
`POST /orders/api/reload`. Своя схема `orders` v1 хранит только журнал
вопросов-ответов и комментариев редакторов.
"""

from __future__ import annotations

from dataclasses import replace
import logging

from docapp.ai.config import load_ai_config
from docapp.ai.llm import LLMClient
from docapp.core.registry import AppContext, Module
from docapp.orders.config import load_orders_config
from docapp.orders.container import OrdersContainer
from docapp.orders.router import router
from docapp.orders.service import OrdersService
from docapp.orders.store import SCHEMA, OrdersStore

logger = logging.getLogger(__name__)


def build(context: AppContext) -> OrdersContainer:
    """Собрать сервис: конфиг корпуса и отдельная модель для ответов."""
    config = load_orders_config()
    ai_config = load_ai_config()
    if not ai_config.api_key:
        logger.warning(
            "AI_API_KEY не задан: «Приказы» ответят ошибкой до настройки .env"
        )
    # Qwen4/Venice закреплены настройками Orders, не меняя AI_LLM_MODEL «Чата».
    llm = LLMClient(replace(ai_config, llm_model=config.llm_model))
    # Справочник сотрудников — у владельца people (ADR-0017); панели/истории
    # нужны только имя и список, поэтому берём его интерфейс, а не таблицу.
    people = context.containers.get("people")
    employees = getattr(people, "employees", None)
    return OrdersContainer(
        service=OrdersService(
            config,
            llm,
            store=OrdersStore(context.db_path),
            employees=employees,
        )
    )


MODULE = Module(name="orders", schema=SCHEMA, build=build, router=router)
