"""Настройки модуля «Приказы»: каталог корпуса и модель ответов."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from docapp.config import BASE_DIR, DATA_DIR

DEFAULT_ORDERS_DIR = DATA_DIR / "orders"
#: Полный идентификатор RouterAI: провайдер/модель обязательны.
DEFAULT_ORDERS_MODEL = "qwen/qwen4-35b-a3b"
#: Закреплённый провайдер: provider.only не даёт RouterAI уйти на BytePlus.
DEFAULT_ORDERS_PROVIDER = "venice"


@dataclass(frozen=True)
class OrdersConfig:
    """Корпус читается файлами; своей таблицы у модуля нет (ADR-0043)."""

    corpus_dir: Path = DEFAULT_ORDERS_DIR
    llm_model: str = DEFAULT_ORDERS_MODEL
    llm_provider: str = DEFAULT_ORDERS_PROVIDER
    top_k: int = 6
    fragment_chars: int = 2500


def load_orders_config() -> OrdersConfig:
    """Прочитать DOCAPP_ORDERS_DIR и ORDERS_LLM_MODEL из окружения."""
    override = os.environ.get("DOCAPP_ORDERS_DIR")
    corpus_dir = Path(override) if override else DEFAULT_ORDERS_DIR
    if not corpus_dir.is_absolute():
        corpus_dir = BASE_DIR / corpus_dir
    return OrdersConfig(
        corpus_dir=corpus_dir,
        llm_model=os.environ.get("ORDERS_LLM_MODEL") or DEFAULT_ORDERS_MODEL,
        llm_provider=(
            os.environ.get("ORDERS_LLM_PROVIDER") or DEFAULT_ORDERS_PROVIDER
        ),
    )
