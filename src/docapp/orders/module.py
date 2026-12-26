"""Модуль «Приказы» для реестра приложения (ADR-0017, ADR-0043).

Своей схемы и миграций нет: источник правды — файлы корпуса в
`DOCAPP_ORDERS_DIR` (по умолчанию `data/orders`). Индекс строится в памяти
при сборке и перечитывается по `POST /orders/api/reload`.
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
    return OrdersContainer(service=OrdersService(config, llm))


MODULE = Module(name="orders", build=build, router=router)
