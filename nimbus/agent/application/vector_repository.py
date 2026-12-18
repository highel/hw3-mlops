"""Интерфейс репозитория векторов для поиска по базе знаний и памяти."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid5

_NAMESPACE = UUID("6f0b1c2e-8d43-4f0a-9a57-3a1f5c2b7e10")


def point_id(key: str) -> str:
    """Стабильный идентификатор вектора, полученный из версии документа или факта памяти."""
    return str(uuid5(_NAMESPACE, key))


@dataclass(frozen=True)
class VectorMatch:
    field: str
    value: str | int | bool


@dataclass(frozen=True)
class VectorFilter:
    must: tuple[VectorMatch, ...] = ()
    must_not: tuple[VectorMatch, ...] = ()


class VectorRepository(Protocol):
    def collection(self, kind: str, model: str) -> str: ...
    async def health(self) -> dict: ...
    async def ensure(self, name: str, dim: int, indexed: list[str]) -> None: ...
    async def upsert(self, name: str, points: list[dict]) -> None: ...
    async def retrieve_ids(self, name: str, ids: list[str]) -> set[str]: ...
    async def search(
        self, name: str, vector: list[float], limit: int, filters: VectorFilter
    ) -> list[dict]: ...
    async def delete_ids(self, name: str, ids: list[str]) -> None: ...
    async def delete_filter(self, name: str, filters: VectorFilter) -> None: ...
    async def scroll_all(self, name: str) -> list[dict]: ...
