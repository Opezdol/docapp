"""Поиск по корпусу: карточки/паспорта, отменённые, фильтры и падение на md."""

from pathlib import Path
import shutil

from docapp.orders.config import OrdersConfig
from docapp.orders.models import SearchDoc
from docapp.orders.search import BM25Index, title_words
from docapp.orders.service import OrdersService


FIXTURE = Path(__file__).parent / "fixtures" / "orders"


def service() -> OrdersService:
    return OrdersService(OrdersConfig(corpus_dir=FIXTURE))


def test_search_returns_sections_of_cards_and_passports():
    hits = service().search("целевой гемоглобин")

    assert hits
    assert {hit["kind"] for hit in hits} <= {"topic", "passport"}
    assert any(hit["order_slug"] == "2025-101" for hit in hits if hit["kind"] == "passport")


def test_cancelled_order_is_found_and_marked():
    hits = service().search("утилизация отходов")

    assert hits
    cancelled = [hit for hit in hits if hit.get("order_slug") == "2025-102"]
    assert cancelled
    assert all(hit["cancelled"] is True for hit in cancelled)


def test_only_active_excludes_cancelled_search_results():
    hits = service().search("утилизация отходов", only_active=True)

    assert all(hit.get("order_slug") != "2025-102" for hit in hits)
    assert all(hit["cancelled"] is False for hit in hits)


def test_filters_by_year_number_and_topic():
    hits = service().search("антибиотикопрофилактика", year=2026, number="201")

    assert hits
    assert all(
        any(order["slug"] == "2026-201" for order in hit["orders"])
        for hit in hits
    )

    by_topic = service().search("гемоглобин", topic="perelivanie")
    assert by_topic
    assert all(
        hit.get("topic_slug") == "perelivanie"
        or any(order["slug"] == "2025-101" for order in hit.get("orders", []))
        or hit.get("order_slug") == "2025-101"
        for hit in by_topic
    )


def test_number_filter_finds_cancelled_without_text_query():
    hits = service().search("", number="102")

    assert hits
    assert any(hit.get("order_slug") == "2025-102" and hit["cancelled"] for hit in hits)


def test_order_number_is_searchable_by_text():
    hits = service().search("102")
    assert any(hit.get("order_slug") == "2025-102" for hit in hits)


def test_word_endings_are_matched_by_prefix():
    hits = service().search("переливания")
    assert any(hit.get("order_slug") == "2025-101" for hit in hits)


def test_year_and_number_must_match_same_order(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    (root / "topics" / "mixed.md").write_text(
        "---\nтема: \"Смешанная\"\nприказы: [\"2025-101\", \"2026-201\"]\n"
        "статус: черновик\n---\n\n## Уникальный раздел\n\nуникальныймаркер\n",
        encoding="utf-8",
    )
    svc = OrdersService(OrdersConfig(corpus_dir=root))

    assert svc.search("уникальныймаркер", year=2026, number="101") == []


def test_topic_card_stays_in_active_search_with_cancelled_order(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    (root / "topics" / "mixed.md").write_text(
        "---\nтема: \"Смешанная\"\nприказы: [\"2025-101\", \"2025-102\"]\n"
        "статус: черновик\n---\n\n## Уникальный раздел\n\nуникальныймаркер\n",
        encoding="utf-8",
    )
    svc = OrdersService(OrdersConfig(corpus_dir=root))

    hits = svc.search("уникальныймаркер", only_active=True)
    assert hits
    assert all(hit["kind"] == "topic" for hit in hits)


def test_search_falls_back_to_md_pages():
    hits = service().search("гепарин 5000")

    assert hits
    page_hit = next(hit for hit in hits if hit["kind"] == "page")
    assert page_hit["order_slug"] == "2025-101"
    assert page_hit["page"] == 2
    assert "гепарин" in page_hit["text"].lower()


def test_search_without_matches_is_empty():
    assert service().search("совершенно неизвестный термин") == []
    assert service().search("") == []


def test_title_boost_ignores_service_words():
    assert title_words("Числа и объёмы") == {"числа", "объёмы"}
    docs = [
        SearchDoc("topic", "a", "A", "Числа и объёмы", "длинный текст про отделение", ("a",), "a"),
        SearchDoc("topic", "a", "A", "Условия", "длинный текст про отделение", ("a",), "a"),
    ]
    hits = BM25Index(docs).search("условия для отделения", n=2)
    assert hits[0][0].section == "Условия"
