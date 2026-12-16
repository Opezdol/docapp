"""Импорт картотеки оборудования из Excel (.xls) и .xlsx (ADR-0042).

Файл бухгалтерии — старый `.xls` (BIFF, WPS): читаем `xlrd`. Новый `.xlsx`
читаем `openpyxl`. Колонки ищем по заголовкам: «Инвентарный номер»,
«Заводской номер», «Номенклатура (наименование)», «Дата поступления»,
«Аналитика 4»; примечание — колонка с заголовком «Примечание» или последняя
безымянная колонка с данными.

Категория проставляется автоматически по наименованию (решение владельца
16.12.2026); всё, что не подошло под правила, попадает в «Прочее».
«Забаланс» не читаем — только лист «Картотека».
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path

#: Что импортируем по умолчанию: только медицинское оборудование.
SCOPE_MED = "мед. Оборуд"

#: Порядок правил важен: особые слова раньше общих.
CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    # Штатив тоже содержит «монитор» — поэтому особая строка раньше «Монитора».
    ("Прочее", ("штатив", "блок с тремя")),
    ("Испаритель анестетиков", ("испаритель",)),
    # Потолочная консоль бывает «анестезиологическая» — раньше наркозных.
    ("Консоли и газоснабжение", ("консоль", "газоснабжен", "газораспредел")),
    (
        "Наркозный аппарат",
        (
            "наркозн",
            "анестезиологическ",
            "carestation",
            "aisys",
            "aises",
            "avance",
            "flow-i",
            "fabius",
            "фабиус",
            "intellisave",
            "perseus",
        ),
    ),
    (
        "ИВЛ",
        (
            "искусственной вентиляции",
            "иск.вент",
            "иск вент",
            "а-ивл",
            "oxylog",
            "newport",
        ),
    ),
    (
        "Инфузомат",
        ("шприцев", "помпа", "насос", "инфузионн", "перфузор"),
    ),
    ("Дефибриллятор", ("дефибриллятор",)),
    (
        "Монитор",
        (
            "монитор",
            "benevision",
            "intellivue",
            "модуль многопараметрический",
            "cms 200",
            "мониторинг",
        ),
    ),
    ("Отсос", ("отсасывающ", "аспиратор", "отсос")),
    (
        "Видеоларингоскоп",
        ("видеоларингоскоп", "ларингоскоп", "c-mac", "эндоскоп медицинский гибкий"),
    ),
    (
        "Термооборудование",
        (
            "подогрев",
            "обогрев",
            "теплов",
            "гипотерми",
            "разморажив",
            "лидмелт",
            "barkey",
            "plasmatherm",
            "kanmed",
            "level 1",
        ),
    ),
    ("Холодильное оборудование", ("холодильник", "морозильник", "haier")),
    ("Анализатор", ("анализатор",)),
    (
        "Аутотрансфузия",
        ("аутотрансфуз", "cell saver", "селлсейвер", "autolog"),
    ),
    ("Электронейростимулятор", ("электронейростимулятор", "стимуплекс")),
)

DEFAULT_CATEGORY = "Прочее"


class ImportXlsError(ValueError):
    """Ошибка чтения файла: показывается человеку текстом."""


@dataclass(frozen=True)
class ImportRow:
    """Строка картотеки из Excel (после чистки и классификации)."""

    inv_number: str
    serial_number: str
    name: str
    commissioned_at: str
    analytics: str
    note: str
    category: str


@dataclass(frozen=True)
class ParsedTable:
    """Разобранный лист «Картотека»."""

    sheet: str
    headers: tuple[str, ...]
    rows: tuple[ImportRow, ...]


def classify(name: str) -> str:
    """Категория по наименованию: правила по ключевым словам."""
    low = (name or "").lower().replace("ё", "е")
    for category, words in CATEGORY_RULES:
        if any(word in low for word in words):
            return category
    return DEFAULT_CATEGORY


def _normalize_space(value: object) -> str:
    """Убрать двойные пробелы и переводы строк."""
    return " ".join(("" if value is None else str(value)).split())


def _clean_inv(value: object) -> str:
    """Инвентарный номер: строка как есть, без ведущих/хвостовых пробелов."""
    return ("" if value is None else str(value)).strip()


def _clean_serial(value: object) -> str:
    """Заводской номер; «бн» и «не уст» — это отсутствие номера."""
    text = _normalize_space(value)
    if text.casefold() in {"бн", "б/н", "б н", "нет"}:
        return ""
    return text


def _text(value: object) -> str:
    """Ячейка в строку; целые числа — без «.0»."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_iso_date(value: object) -> str:
    """Дата из ячейки: datetime/date, серийное число Excel или строка."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and value:
        try:
            return (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()
        except (OverflowError, ValueError):
            return ""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%d.%m.%Y").date().isoformat()
    except ValueError:
        return ""


def _find_column(headers: list[str], *needles: str) -> int | None:
    """Индекс первой колонки, заголовок которой содержит одно из слов."""
    for index, header in enumerate(headers):
        low = header.lower()
        if any(needle in low for needle in needles):
            return index
    return None


def _read_xls(data: bytes) -> tuple[str, list[str], list[list[object]]]:
    """Прочитать .xls через xlrd; лист «Картотека», иначе первый."""
    try:
        import xlrd
    except ImportError:  # pragma: no cover — зависимость обязательная
        raise ImportXlsError("Для .xls нужна библиотека xlrd") from None
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception as exc:  # noqa: BLE001 — файл пришёл снаружи
        raise ImportXlsError(f"Не удалось открыть .xls: {exc}") from None
    names = book.sheet_names()
    sheet_name = "Картотека" if "Картотека" in names else names[0]
    sheet = book.sheet_by_name(sheet_name)
    if sheet.nrows == 0:
        raise ImportXlsError("Лист пуст")
    headers = [_text(sheet.cell_value(0, c)) for c in range(sheet.ncols)]
    raw_rows: list[list[object]] = []
    for r in range(1, sheet.nrows):
        row: list[object] = []
        for c in range(sheet.ncols):
            cell = sheet.cell(r, c)
            if cell.ctype == xlrd.XL_CELL_DATE:
                row.append(
                    xlrd.xldate_as_datetime(cell.value, book.datemode).date()
                )
            elif cell.ctype == xlrd.XL_CELL_NUMBER:
                number = cell.value
                row.append(int(number) if float(number).is_integer() else number)
            elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                row.append("")
            else:
                row.append(cell.value)
        raw_rows.append(row)
    return sheet_name, headers, raw_rows


def _read_xlsx(data: bytes) -> tuple[str, list[str], list[list[object]]]:
    """Прочитать .xlsx через openpyxl; лист «Картотека», иначе первый."""
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover — зависимость обязательная
        raise ImportXlsError("Для .xlsx нужна библиотека openpyxl") from None
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ImportXlsError(f"Не удалось открыть .xlsx: {exc}") from None
    try:
        sheet_name = "Картотека" if "Картотека" in book.sheetnames else book.sheetnames[0]
        sheet = book[sheet_name]
        iterator = sheet.iter_rows(values_only=True)
        try:
            first = next(iterator)
        except StopIteration:
            raise ImportXlsError("Лист пуст") from None
        headers = ["" if value is None else str(value).strip() for value in first]
        raw_rows = [list(row) for row in iterator]
        return sheet_name, headers, raw_rows
    finally:
        book.close()


def parse_excel(data: bytes, filename: str) -> ParsedTable:
    """Разобрать файл по расширению и вернуть строки с категориями."""
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".xls":
        sheet_name, headers, raw_rows = _read_xls(data)
    elif suffix in {".xlsx", ".xlsm"}:
        sheet_name, headers, raw_rows = _read_xlsx(data)
    else:
        raise ImportXlsError("Нужен файл .xls или .xlsx")

    inv_col = _find_column(headers, "инвентарный")
    serial_col = _find_column(headers, "заводской")
    name_col = _find_column(headers, "номенклатура", "наименование")
    date_col = _find_column(headers, "дата поступления", "дата")
    analytics_col = _find_column(headers, "аналитика")
    if any(x is None for x in (inv_col, serial_col, name_col, date_col, analytics_col)):
        raise ImportXlsError(
            "В файле не найдены нужные колонки: ожидаются «Инвентарный номер», "
            "«Заводской номер», «Номенклатура (наименование)», "
            "«Дата поступления», «Аналитика 4»"
        )
    assert inv_col is not None and serial_col is not None and name_col is not None
    assert date_col is not None and analytics_col is not None

    mapped = {inv_col, serial_col, name_col, date_col, analytics_col}
    note_col = _find_column(headers, "примечан")
    if note_col is None:
        # Последняя безымянная колонка, в которой есть хоть одно значение.
        for index in range(len(headers) - 1, -1, -1):
            if index in mapped or headers[index].strip():
                continue
            if any(index < len(row) and _text(row[index]) for row in raw_rows):
                note_col = index
                break

    rows: list[ImportRow] = []
    for raw in raw_rows:
        def cell(index: int | None) -> object:
            if index is None or index >= len(raw):
                return ""
            return raw[index]

        inv = _clean_inv(cell(inv_col))
        serial = _clean_serial(cell(serial_col))
        name = _normalize_space(cell(name_col))
        analytics = _normalize_space(cell(analytics_col))
        if not (inv or serial or name):
            continue  # пустая строка
        rows.append(
            ImportRow(
                inv_number=inv,
                serial_number=serial,
                name=name,
                commissioned_at=_to_iso_date(cell(date_col)),
                analytics=analytics,
                note=_normalize_space(cell(note_col)),
                category=classify(name),
            )
        )
    return ParsedTable(sheet=sheet_name, headers=tuple(headers), rows=tuple(rows))


def analytics_options(parsed: ParsedTable) -> list[tuple[str, int]]:
    """Значения «Аналитики 4» по убыванию количества строк."""
    counts: dict[str, int] = {}
    for row in parsed.rows:
        key = row.analytics or "—"
        counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))


def rows_for_scope(parsed: ParsedTable, scope: str) -> list[ImportRow]:
    """Строки выбранной аналитики (без учёта регистра)."""
    needle = (scope or "").strip().casefold()
    return [row for row in parsed.rows if row.analytics.casefold() == needle]


def summarize(parsed: ParsedTable, scope: str = SCOPE_MED) -> dict:
    """Сводка для предпросмотра: сколько строк, какие категории, что пустое."""
    selected = rows_for_scope(parsed, scope)
    categories: dict[str, int] = {}
    for row in selected:
        categories[row.category] = categories.get(row.category, 0) + 1
    dates = [row.commissioned_at for row in selected if row.commissioned_at]
    return {
        "sheet": parsed.sheet,
        "total": len(parsed.rows),
        "analytics": analytics_options(parsed),
        "scope": scope,
        "selected": len(selected),
        "categories": sorted(categories.items(), key=lambda pair: (-pair[1], pair[0])),
        "no_inv": sum(1 for row in selected if not row.inv_number),
        "no_serial": sum(1 for row in selected if not row.serial_number),
        "empty_name": sum(1 for row in selected if not row.name),
        "date_from": min(dates) if dates else "",
        "date_to": max(dates) if dates else "",
    }
