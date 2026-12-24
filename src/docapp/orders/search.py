"""BM25 по разделам корпуса приказов.

Токенизация та же, что у `wiki.search`: кириллица/латиница/цифры в нижнем
регистре. Карточки и паспорта индексируются при загрузке; страницы `md/` —
отдельным индексом по требованию, когда в карточках совпадений не нашлось.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from rank_bm25 import BM25Okapi

from docapp.orders.models import SearchDoc


def tokenize(text: str) -> list[str]:
    """Слова и числа в нижнем регистре — как в `wiki.search`."""
    return re.findall(r"[a-zа-яё0-9]+", text.lower())


def search_tokens(text: str) -> list[str]:
    """Те же слова, но с шестибуквенным префиксом для русских словоформ.

    Базовая разбивка — как у «Чата»; обрезка нужна только для BM25: без неё
    «массивной гемотрансфузии» не находит «массивная гемотрансфузия» и
    контрольный вопрос теряет нужную карточку темы.
    """
    return [word[:6] for word in tokenize(text)]


class BM25Index:
    """Небольшой индекс разделов: BM25 + дешёвый буст заголовка."""

    def __init__(self, docs: Iterable[SearchDoc]) -> None:
        self._docs: list[SearchDoc] = []
        corpus: list[list[str]] = []
        for doc in docs:
            tokens = search_tokens(doc.text)
            if not tokens:
                continue
            self._docs.append(doc)
            corpus.append(tokens)
        self._bm25 = BM25Okapi(corpus) if corpus else None

    @property
    def size(self) -> int:
        return len(self._docs)

    def search(
        self,
        query: str,
        n: int = 10,
        predicate: Callable[[SearchDoc], bool] | None = None,
    ) -> list[tuple[SearchDoc, float]]:
        """Вернуть пары (раздел, score), только с положительным score."""
        if self._bm25 is None or not self._docs:
            return []
        tokens = search_tokens(query)
        if not tokens:
            return []
        scores = self._bm25.get_scores(tokens)
        query_words = set(tokens)
        ranked: list[tuple[float, int]] = []
        for i, doc in enumerate(self._docs):
            if predicate is not None and not predicate(doc):
                continue
            score = float(scores[i])
            if query_words & set(search_tokens(doc.section)):
                score += 0.5
            if score > 0:
                ranked.append((score, i))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]))
        return [(self._docs[i], score) for score, i in ranked[:n]]
