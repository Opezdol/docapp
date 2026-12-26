"""Типы данных модуля «Приказы»: приказ, тема, раздел поиска и страница."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Order:
    """Включённый приказ из паспорта; отменённый остаётся в поиске."""

    slug: str
    number: str
    date: str
    title: str
    md_path: str
    pdf_path: str
    cancelled: bool = False
    cancelled_note: str = ""
    cancelled_by: tuple[str, ...] = ()
    cancellation_source: str = ""
    dsp: bool = False
    passport_body: str = ""

    @property
    def date_display(self) -> str:
        parts = self.date.split("-")
        if len(parts) == 3:
            return f"{parts[2]}.{parts[1]}.{parts[0]}"
        return self.date or "дата не указана"

    @property
    def label(self) -> str:
        return f"№ {self.number} от {self.date_display}"

    @property
    def year(self) -> str:
        return self.date[:4] if self.date[:4].isdigit() else ""


@dataclass(frozen=True)
class Topic:
    """Карточка темы; статус показывается, но не закрывает участие в поиске."""

    slug: str
    title: str
    status: str
    order_slugs: tuple[str, ...]
    body: str


@dataclass(frozen=True)
class Page:
    """Страница распознанного приказа."""

    number: int
    text: str


@dataclass(frozen=True)
class SearchDoc:
    """Раздел карточки/паспорта или страница md для BM25."""

    kind: str
    owner_slug: str
    title: str
    section: str
    body: str
    order_slugs: tuple[str, ...]
    topic_slug: str | None = None
    status: str = ""
    page: int | None = None

    @property
    def text(self) -> str:
        # Номер и дата приказа — часть заголовка раздела для поиска: иначе
        # запрос «63» не находит сам приказ № 63 (номер не входит в его текст).
        return f"{self.title}\n{self.section}\n{self.body}".strip()
