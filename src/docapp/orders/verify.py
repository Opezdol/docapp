"""Проверка цитат ответа по корпусу приказов.

Уровни:
1) дословно в тексте указанной страницы `md/` (при промахе — поиск по другим
   страницам приказа с исправлением номера страницы);
2) дословно в паспорте этого приказа или карточке темы, где он указан;
3) для табличных строк — все числа цитаты (минимум два) есть в таблице страницы.

Нормализация мягкая (регистр, ё, переносы, пунктуация) и жёсткая (латинские
двойники, 0→о, 3→з). Ни один уровень не доверяет модели: без совпадения
цитата помечается как неподтверждённая.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date

from docapp.orders.models import Order

_SOFT_HYPHEN = "\u00ad"
_HOMOGLYPHS = str.maketrans(
    {
        "c": "с",
        "a": "а",
        "e": "е",
        "o": "о",
        "p": "р",
        "x": "х",
        "y": "у",
        "k": "к",
        "m": "м",
        "t": "т",
        "h": "н",
        "b": "в",
        "0": "о",
        "3": "з",
    }
)


def normalize(text: str) -> str:
    """Мягкая нормализация: регистр, ё→е, склейка переносов, пунктуация."""
    value = str(text or "").replace(_SOFT_HYPHEN, "")
    value = re.sub(r"-\s*\n\s*", "", value)
    value = value.lower().replace("ё", "е")
    value = re.sub(r"[^0-9a-zа-я]+", " ", value)
    return value.strip()


def normalize_hard(text: str) -> str:
    """Жёсткая нормализация: двойники и 0/3 → о/з без склейки слов и чисел."""
    return " ".join(
        token.translate(_HOMOGLYPHS) for token in normalize(text).split()
    )


def parse_reference(reference: str) -> dict[str, str | None] | None:
    """Разобрать «№ N от DD.MM.YYYY» (или год/один номер) без доверия модели."""
    text = str(reference or "").strip()
    if not text:
        return None
    match = re.search(
        r"(?:№\s*)?(\d+)\s+от\s+(\d{1,2})\.(\d{1,2})\.(\d{4})", text
    )
    if match:
        number, day, month, year = match.groups()
        try:
            iso = date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            return None
        return {"number": str(int(number)), "date": iso, "year": year}
    match = re.search(r"(?:№\s*)?(\d+)\s+от\s+(\d{4})", text)
    if match:
        number, year = match.groups()
        return {"number": str(int(number)), "date": None, "year": year}
    # В корпусе встречается паспорт с нераспознанной датой: «№ 334 от дата не
    # указана». Дата не выдумывается, но номер всё равно позволяет проверить
    # цитату, если такой номер в корпусе один.
    match = re.match(r"\s*(?:№\s*)?(\d+)\s+от\b", text)
    if match:
        return {"number": str(int(match.group(1))), "date": None, "year": None}
    match = re.fullmatch(r"\s*(?:№\s*)?(\d+)\s*", text)
    if match:
        return {"number": str(int(match.group(1))), "date": None, "year": None}
    return None


def _numbers(text: str) -> list[str]:
    return [value.replace(",", ".") for value in re.findall(r"\d+(?:[.,]\d+)?", text)]


def _quote_in(quote: str, text: str) -> bool:
    """Совпадение на мягком или жёстком уровне; пустая строка не совпадает."""
    soft = normalize(quote)
    if not soft:
        return False
    if soft in normalize(text):
        return True
    hard = normalize_hard(quote)
    return bool(hard and hard in normalize_hard(text))


def _substantial_quote(quote: str) -> bool:
    """Одна буква или число — не цитата, даже если строка где-то встречается."""
    soft = normalize(quote)
    if not re.search(r"[a-zа-я]{2,}", soft):
        return False
    return len(soft) >= 15 or len(soft.split()) >= 3


def _table_numbers(text: str) -> set[str]:
    """Числа только из строк Markdown-таблиц (есть разделитель `|`)."""
    table = "\n".join(line for line in text.splitlines() if "|" in line)
    return set(_numbers(table))


def _page_number(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def verify_citations(
    items: list,
    *,
    resolve_order: Callable[[str], Order | None],
    pages_for: Callable[[Order], Mapping[int, str]],
    card_text_for: Callable[[Order], str],
) -> list[dict]:
    """Проверить каждый пункт и вернуть копии с флагами и причиной."""
    verified: list[dict] = []
    for raw in items or []:
        item = dict(raw) if isinstance(raw, Mapping) else {}
        quote = str(item.get("цитата") or "").strip()
        reference = str(item.get("приказ") or "").strip()
        order = resolve_order(reference) if reference else None
        cited_page = _page_number(item.get("страница"))
        result: dict = {
            "утверждение": str(item.get("утверждение") or ""),
            "цитата": quote,
            "приказ": reference,
            "страница": cited_page if cited_page is not None else item.get("страница"),
            "цитата_проверена": False,
            "проверена_по_значениям": False,
            "источник_проверки": "",
            "предупреждение": "",
        }

        if order is None:
            result["предупреждение"] = "Приказ не найден в корпусе"
            verified.append(result)
            continue
        result.update(
            {
                "приказ": f"{order.number} от {order.date_display}",
                "приказ_номер": order.number,
                "приказ_дата": order.date_display,
                "order_slug": order.slug,
            }
        )
        if order.cancelled:
            result["предупреждение"] = (
                "Отменённый приказ в ответах не используется: "
                + (order.cancelled_note or "есть отметка об отмене")
            )
            verified.append(result)
            continue
        if not quote:
            result["предупреждение"] = "Цитата не подтверждена по тексту корпуса"
            verified.append(result)
            continue
        if not _substantial_quote(quote):
            result["предупреждение"] = "Цитата слишком короткая для подтверждения"
            verified.append(result)
            continue

        pages = pages_for(order) or {}
        if cited_page in pages and _quote_in(quote, pages[cited_page]):
            result.update(
                {
                    "цитата_проверена": True,
                    "источник_проверки": "страница",
                }
            )
            verified.append(result)
            continue

        other_page = next(
            (number for number, text in sorted(pages.items()) if _quote_in(quote, text)),
            None,
        )
        if other_page is not None:
            result.update(
                {
                    "цитата_проверена": True,
                    "источник_проверки": "страница",
                    "страница": other_page,
                }
            )
            verified.append(result)
            continue

        if _quote_in(quote, card_text_for(order)):
            result.update(
                {
                    "цитата_проверена": True,
                    "источник_проверки": "карточка",
                }
            )
            verified.append(result)
            continue

        quote_numbers = _numbers(quote)
        if len(quote_numbers) >= 2:
            candidates = [cited_page] if cited_page in pages else []
            candidates += [number for number in sorted(pages) if number != cited_page]
            for number in candidates:
                if number is None:
                    continue
                page_numbers = _table_numbers(pages[number])
                if all(value in page_numbers for value in quote_numbers):
                    result.update(
                        {
                            "проверена_по_значениям": True,
                            "источник_проверки": "значения",
                            "страница": number,
                        }
                    )
                    break
            if result["проверена_по_значениям"]:
                verified.append(result)
                continue

        result["предупреждение"] = "Цитата не подтверждена по тексту корпуса"
        verified.append(result)
    return verified
