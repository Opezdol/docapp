"""Чтение файлового корпуса приказов: состав, статусы, перечитывание."""

from pathlib import Path
import shutil
import json

from docapp.orders.config import (
    DEFAULT_ORDERS_MODEL,
    OrdersConfig,
    load_orders_config,
)
from docapp.orders.service import OrdersService


FIXTURE = Path(__file__).parent / "fixtures" / "orders"


def make_service(root: Path = FIXTURE) -> OrdersService:
    return OrdersService(OrdersConfig(corpus_dir=root))


def test_reads_only_included_orders_and_marks_cancelled():
    service = make_service()
    stats = service.stats()

    assert stats["available"] is True
    assert stats["orders"] == 3
    assert stats["active"] == 2
    assert stats["cancelled"] == 1
    assert stats["topics"] == 2
    assert stats["sections"] > 0

    active = service.order("2025-101")
    assert active is not None
    assert active.number == "101"
    assert active.date == "2025-03-10"
    assert active.label == "№ 101 от 10.03.2025"
    assert active.cancelled is False
    assert active.dsp is True

    cancelled = service.order("2025-102")
    assert cancelled is not None
    assert cancelled.cancelled is True
    assert "отменён" in cancelled.cancelled_note

    assert service.order("2025-103") is None  # решение «нет»
    assert service.order("2026-202") is None  # решение «позже»


def test_missing_corpus_is_empty_and_does_not_raise(tmp_path):
    service = make_service(tmp_path / "нет-корпуса")
    stats = service.stats()

    assert stats["available"] is False
    assert stats["orders"] == 0
    assert stats["topics"] == 0
    assert service.search("что угодно") == []
    assert service.topics() == []


def test_topics_have_statuses_and_links_to_orders():
    topics = {row["slug"]: row for row in make_service().topics()}

    assert topics["perelivanie"]["title"] == "Переливание крови"
    assert topics["perelivanie"]["status"] == "черновик"
    assert topics["perelivanie"]["orders"][0]["slug"] == "2025-101"
    assert "Короткий ответ" in [s["section"] for s in topics["perelivanie"]["sections"]]


def test_reload_replaces_in_memory_snapshot(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    service = make_service(root)
    assert service.stats()["topics"] == 2

    extra = root / "topics" / "новое-направление.md"
    extra.write_text(
        "---\nтема: \"Новое направление\"\nприказы: [\"2026-201\"]\n"
        "статус: черновик\n---\n\n## Короткий ответ\n\nНовый текст.\n",
        encoding="utf-8",
    )

    assert service.stats()["topics"] == 2
    result = service.reload()
    assert result["topics"] == 3
    assert service.stats()["topics"] == 3


def test_bad_encoding_is_reported_and_does_not_crash(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    (root / "passports" / "2025-101.md").write_bytes(b"\xff\xfe broken")

    service = make_service(root)
    stats = service.stats()
    assert stats["available"] is True
    assert stats["orders"] == 2
    assert stats["errors"]
    assert service.order("2025-101") is None


def test_decision_slug_cannot_escape_corpus_root(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    (tmp_path / "secret.md").write_text("# Секрет\n\nНе читать.\n", encoding="utf-8")
    decisions = root / "decisions" / "decisions.json"
    data = json.loads(decisions.read_text(encoding="utf-8"))
    data["../../secret"] = {"решение": "вкл"}
    decisions.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    service = make_service(root)
    assert service.order("../../secret") is None
    assert service.stats()["errors"]


def test_meta_has_filter_values():
    meta = make_service().meta()

    assert meta["years"] == ["2025", "2026"]
    assert [t["slug"] for t in meta["topics"]] == ["antibiotiki", "perelivanie"]


def test_config_defaults_and_env_override(monkeypatch):
    monkeypatch.delenv("ORDERS_LLM_MODEL", raising=False)
    monkeypatch.setenv("DOCAPP_ORDERS_DIR", "data/orders")
    config = load_orders_config()
    assert config.llm_model == DEFAULT_ORDERS_MODEL == "deepseek/deepseek-v4.1-flash-1214"
    assert config.corpus_dir.name == "orders"
    assert config.corpus_dir.is_absolute()

    monkeypatch.setenv("ORDERS_LLM_MODEL", "provider/model-test")
    assert load_orders_config().llm_model == "provider/model-test"
