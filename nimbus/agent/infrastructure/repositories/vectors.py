"""Репозиторий векторов на основе Qdrant и официального асинхронного клиента.

Qdrant хранит только векторы и минимальный payload для фильтрации. Источник истины — PostgreSQL:
тексты, версии, флаг active, владелец и признак удаления. Каждый результат поиска перепроверяется
SQL-запросом, поэтому устаревшая точка в индексе не может вернуть старую версию документа или
удалённый/чужой факт памяти.

Коллекции называются <prefix>_<kind>_<модель>: размерность зависит от модели эмбеддингов, а префикс
разделяет основной стенд, оценку и контрактные тесты.
"""

from __future__ import annotations

import asyncio
import os
import re

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from nimbus.agent.application.vector_repository import VectorFilter, VectorMatch


def _filter(filters: VectorFilter) -> models.Filter:
    def condition(match: VectorMatch) -> models.FieldCondition:
        return models.FieldCondition(key=match.field, match=models.MatchValue(value=match.value))

    return models.Filter(
        must=[condition(match) for match in filters.must] or None,
        must_not=[condition(match) for match in filters.must_not] or None,
    )


class QdrantVectorRepository:
    def __init__(self, url: str | None = None, prefix: str | None = None, timeout: float = 30):
        self.url = (url or os.environ.get("QDRANT_URL", "http://qdrant:6333")).rstrip("/")
        self.prefix = prefix or os.environ.get("QDRANT_PREFIX", "nimbus")
        self.client = AsyncQdrantClient(url=self.url, timeout=timeout)

    async def aclose(self):
        await self.client.close()

    def collection(self, kind: str, model: str) -> str:
        return f"{self.prefix}_{kind}_" + re.sub(r"[^a-zA-Z0-9]+", "_", model).strip("_").lower()

    async def health(self) -> dict:
        try:
            async with asyncio.timeout(3):
                await self.client.get_collections()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": type(e).__name__}

    async def ensure(self, name: str, dim: int, indexed: list[str]) -> None:
        if not await self.exists(name):
            try:
                await self.client.create_collection(
                    name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE)
                )
            except UnexpectedResponse:
                if not await self.exists(name):
                    raise
        info = await self.client.get_collection(name)
        for field in indexed:
            if field not in info.payload_schema:
                await self.client.create_payload_index(
                    name, field, field_schema=models.PayloadSchemaType.KEYWORD, wait=True
                )

    async def exists(self, name: str) -> bool:
        return await self.client.collection_exists(name)

    async def upsert(self, name: str, points: list[dict]) -> None:
        if points:
            await self.client.upsert(
                name, points=[models.PointStruct.model_validate(p) for p in points], wait=True
            )

    async def retrieve_ids(self, name: str, ids: list[str]) -> set[str]:
        if not ids or not await self.exists(name):
            return set()
        points = await self.client.retrieve(name, ids=ids, with_payload=False)
        return {str(p.id) for p in points}

    async def retrieve_point(self, name: str, point: str) -> dict | None:
        if not await self.exists(name):
            return None
        points = await self.client.retrieve(name, ids=[point], with_payload=True, with_vectors=True)
        if not points:
            return None
        record = points[0]
        return {"id": str(record.id), "vector": record.vector, "payload": record.payload}

    async def search(self, name: str, vector: list[float], limit: int, filters: VectorFilter) -> list[dict]:
        if not await self.exists(name):
            return []
        result = await self.client.query_points(
            name,
            query=vector,
            limit=limit,
            with_payload=True,
            query_filter=_filter(filters),
        )
        return [p.model_dump(mode="json") for p in result.points]

    async def delete_ids(self, name: str, ids: list[str]) -> None:
        if ids and await self.exists(name):
            await self.client.delete(name, points_selector=models.PointIdsList(points=ids), wait=True)

    async def delete_filter(self, name: str, filters: VectorFilter) -> None:
        if await self.exists(name):
            await self.client.delete(name, points_selector=_filter(filters), wait=True)

    async def scroll_all(self, name: str) -> list[dict]:
        if not await self.exists(name):
            return []
        out, offset = [], None
        while True:
            points, offset = await self.client.scroll(name, limit=256, offset=offset, with_payload=True)
            out.extend(p.model_dump(mode="json") for p in points)
            if offset is None:
                return out

    async def drop(self, name: str) -> None:
        if await self.exists(name):
            await self.client.delete_collection(name)

    async def drop_prefix(self) -> int:
        """Удалить коллекции, относящиеся к префиксу данного теста или оценки."""
        collections = (await self.client.get_collections()).collections
        names = [c.name for c in collections if c.name.startswith(self.prefix + "_")]
        for name in names:
            await self.client.delete_collection(name)
        return len(names)
