"""Лексический поиск для памяти: BM25S по псевдоосновам русских слов.

Порт гибридного поиска (вектор + BM25) из собственного решения автора для конкурса GigaMemory
(AIJourney 2025): там BM25 по очищенным псевдоосновам дополнял векторный поиск, потому что
эмбеддинги плохо различают точные термины (Linux/Windows, номера, названия), а BM25 — хорошо.
Результаты двух ранжирований объединяет RRF из Qdrant Python SDK.
"""

from __future__ import annotations

import re
from functools import lru_cache

import bm25s
from qdrant_client import models
from qdrant_client.hybrid.fusion import reciprocal_rank_fusion

_WORD = re.compile(r"[\wё]+", re.UNICODE)


@lru_cache(maxsize=1)
def _stop() -> frozenset[str]:
    import stop_words

    keep = {"не", "ни", "нет"}  # отрицания несут смысл
    return frozenset(set(stop_words.get_stop_words("russian")) - keep)


@lru_cache(maxsize=65536)
def pseudo_stem(word: str) -> str:
    """Грубое отсечение русских окончаний без словаря (из решения 2025)."""
    w = word.lower().replace("ё", "е")
    if len(w) < 3:
        return w
    for pat, rep, min_len in (
        (r"ий$", "ии", 5),  # родительный мн. ч.: инструкций → инструкции (дальше как обычно)
        (r"[оe]м$", "", 0),
        (r"ью$", "ь", 0),
        (r"[ае]в$", "", 0),
        (r"а$", "", 4),
        (r"я$", "", 0),
        (r"[ую]$", "", 0),
        (r"е$", "", 4),
    ):
        if len(w) >= min_len and re.search(pat, w):
            w = re.sub(pat, rep, w)
            break
    for pat, rep in ((r"нн[ыи]$", "н"), (r"ов[ыи]$", ""), (r"[ыи]й[ыи]$", "")):
        if re.search(pat, w):
            w = re.sub(pat, rep, w)
            break
    for pat in (r"[аеи]ть$", r"[иы]л[иы]$", r"[ая][тcся]$", r"[аеи][нмр]$"):
        if re.search(pat, w):
            w = re.sub(pat, "", w)
            break
    if len(w) > 4:
        w = re.sub(r"[ыи]$", "", w)
    return w.removesuffix("ь") or word.lower()


def terms(text: str) -> list[str]:
    stop = _stop()
    return [pseudo_stem(w) for w in _WORD.findall(text.lower()) if w not in stop and len(w) > 1]


def bm25(query: str, docs: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    """Оценить релевантность фактов текущего пользователя с помощью BM25S."""
    tokens = [terms(doc) for doc in docs]
    query_terms = sorted(set(terms(query)))
    if not any(tokens) or not query_terms:
        return [0.0] * len(docs)
    # Нормализация частоты термов ATIRE с положительным IDF Lucene соответствует
    # исходной формуле ранжирования, в том числе для корпуса из одного факта.
    index = bm25s.BM25(k1=k1, b=b, method="atire", idf_method="lucene", dtype="float64")
    index.index(tokens, show_progress=False)
    return index.get_scores(query_terms).tolist()


def rrf(*rankings: list[str], k: int = 60) -> dict[str, float]:
    """Объединить ранжирования памяти с помощью RRF из клиентской библиотеки Qdrant."""
    responses = [
        [models.ScoredPoint(id=key, version=0, score=0.0) for key in ranking] for ranking in rankings
    ]
    # SDK нумерует ранги с нуля, а параметр k приложения рассчитан на нумерацию с единицы.
    fused = reciprocal_rank_fusion(responses, limit=sum(map(len, rankings)), ranking_constant_k=k + 1)
    return {str(point.id): point.score for point in fused}
