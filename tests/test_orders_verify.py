"""Проверка цитат: страница → карточка/паспорт → числа; нормализация."""

from pathlib import Path
import json
import shutil

from docapp.orders.config import OrdersConfig
from docapp.orders.service import OrdersService
from docapp.orders.verify import normalize, normalize_hard, parse_reference


FIXTURE = Path(__file__).parent / "fixtures" / "orders"


def service() -> OrdersService:
    return OrdersService(OrdersConfig(corpus_dir=FIXTURE))


def item(quote: str, order: str = "101 от 10.03.2025", page=1) -> dict:
    return {
        "утверждение": "Тезис для проверки",
        "цитата": quote,
        "приказ": order,
        "страница": page,
    }


def only(service_obj: OrdersService, value: dict) -> dict:
    return service_obj.verify([value])[0]


def test_exact_quote_is_found_on_cited_page():
    result = only(
        service(),
        item("Переливание компонентов крови проводят только после двукратной проверки."),
    )
    assert result["цитата_проверена"] is True
    assert result["источник_проверки"] == "страница"
    assert result["страница"] == 1


def test_normalization_joins_hyphenated_line_break_and_lowercases():
    quote = "при развитии посттрансфузионной реакции прекратить переливание"
    result = only(service(), item(quote))
    assert result["цитата_проверена"] is True
    assert normalize("Ёлка -\nветка") == "елка ветка"


def test_hard_normalization_accepts_latin_homoglyphs():
    quote = "Цeлевой урoвeнь гeмоглобина при массивной кровопотере — 80 г/л."
    result = only(service(), item(quote))
    assert result["цитата_проверена"] is True
    assert normalize("abc") == "abc"  # обычный уровень латиницу не подменяет
    assert normalize_hard("abc") == "авс"


def test_quote_from_topic_card_or_passport_is_verified():
    quote = "Порядок переливания компонентов крови."
    result = only(service(), item(quote))
    assert result["цитата_проверена"] is True
    assert result["источник_проверки"] == "карточка"


def test_page_number_is_corrected_when_quote_is_on_another_page():
    quote = "Температура хранения компонентов крови"
    result = only(service(), item(quote, page=1))
    assert result["цитата_проверена"] is True
    assert result["страница"] == 2


def test_table_row_can_be_verified_by_all_values_on_page():
    quote = "хранение при +2 ... +6"
    result = only(service(), item(quote, page=2))
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is True
    assert result["источник_проверки"] == "значения"


def test_numbers_in_prose_do_not_enable_table_value_level():
    result = only(service(), item("купить 2 кг хлеба, 6 литров воды и 5000 рублей", page=2))
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is False


def test_values_are_not_enough_when_any_number_is_missing():
    result = only(service(), item("хранение при +2 ... +40", page=2))
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is False


def test_single_number_does_not_enable_value_level():
    result = only(service(), item("хранение при +2", page=2))
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is False


def test_cancelled_order_cannot_confirm_a_quote():
    result = only(
        service(),
        item(
            "Утилизация медицинских отходов класса Г осуществляется по договору.",
            order="102 от 11.04.2025",
        ),
    )
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is False
    assert "отмен" in result["предупреждение"].lower()


def test_passport_of_another_order_does_not_confirm_a_quote():
    # Это строка паспорта № 201, но ссылка утверждает, что это № 101.
    result = only(service(), item("Порядок периоперационной антибиотикопрофилактики."))
    assert result["цитата_проверена"] is False
    assert result["проверена_по_значениям"] is False


def test_unknown_order_and_wrong_date_are_not_verified():
    unknown = only(service(), item("Переливание", order="999 от 10.03.2025"))
    wrong_date = only(service(), item("Переливание", order="101 от 11.03.2025"))

    assert unknown["цитата_проверена"] is False
    assert wrong_date["цитата_проверена"] is False


def test_hallucinated_or_empty_quote_is_not_verified():
    hallucinated = only(service(), item("Вводить препарат каждые 15 минут внутривенно."))
    empty = only(service(), item(""))

    assert hallucinated["цитата_проверена"] is False
    assert hallucinated["проверена_по_значениям"] is False
    assert empty["цитата_проверена"] is False


def test_tiny_quote_is_not_a_citation():
    for quote in ("1", "а", "1 2 3"):
        result = only(service(), item(quote, page=1))
        assert result["цитата_проверена"] is False, quote
        assert result["проверена_по_значениям"] is False, quote


def test_hard_normalization_does_not_merge_decimal_and_integer():
    assert normalize_hard("1,5") != normalize_hard("15")


def test_ocr_warning_in_page_heading_does_not_merge_pages(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    page_file = root / "md" / "2025" / "prikaz-101.md"
    page_file.write_text(
        page_file.read_text(encoding="utf-8").replace(
            "## Стр. 2",
            "## Стр. 2 ⚠ распознано с повторами, проверь по PDF",
        ),
        encoding="utf-8",
    )
    svc = OrdersService(OrdersConfig(corpus_dir=root))
    result = only(svc, item("Профилактика тромбоза: гепарин 5000 ЕД подкожно.", page=2))

    assert result["цитата_проверена"] is True
    assert result["страница"] == 2


def test_reference_with_unrecognized_date_still_has_a_number():
    assert parse_reference("334 от дата не указана") == {
        "number": "334",
        "date": None,
        "year": None,
    }


def test_duplicate_passports_do_not_block_verification(tmp_path):
    root = tmp_path / "orders"
    shutil.copytree(FIXTURE, root)
    shutil.copy(
        root / "passports" / "2025-101.md",
        root / "passports" / "2025-101-2.md",
    )
    decisions = root / "decisions" / "decisions.json"
    data = json.loads(decisions.read_text(encoding="utf-8"))
    data["2025-101-2"] = {"решение": "вкл"}
    decisions.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    svc = OrdersService(OrdersConfig(corpus_dir=root))

    result = only(
        svc,
        item("Переливание компонентов крови проводят только после двукратной проверки."),
    )
    assert result["цитата_проверена"] is True
