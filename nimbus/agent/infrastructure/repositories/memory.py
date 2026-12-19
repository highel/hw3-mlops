"""Репозиторий версионируемой памяти на основе PostgreSQL и Qdrant."""

import asyncio
from uuid import uuid4

from psycopg_pool import AsyncConnectionPool

from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.agent.application.vector_repository import VectorFilter, VectorMatch, VectorRepository, point_id
from nimbus.agent.lexical import bm25, rrf
from nimbus.settings import RetrievalSettings

MEMORY = "memory"


def memory_point_id(fact_id, version: int) -> str:
    return point_id(f"fact:{fact_id}:{version}")


class IndexedMemoryRepository:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        embedder: EmbeddingModel,
        vectors: VectorRepository,
        settings: RetrievalSettings,
    ):
        self._pool = pool
        self._embedder = embedder
        self._vectors = vectors
        self._settings = settings

    async def _save(self, user_id: str, key: str, value: str) -> dict:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    """INSERT INTO memory_facts (fact_id, user_id, key, value) VALUES (%s,%s,%s,%s)
                       ON CONFLICT (user_id, key) DO UPDATE SET value=EXCLUDED.value,
                           version=memory_facts.version+1, deleted=false, updated_at=now()
                       RETURNING fact_id, key, value, version""",
                    (uuid4(), user_id, key, value),
                )
            ).fetchone()

    async def _delete(self, user_id: str, key: str) -> dict | None:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "UPDATE memory_facts SET deleted=true, version=version+1, updated_at=now() "
                    "WHERE user_id=%s AND key=%s AND NOT deleted RETURNING fact_id",
                    (user_id, key),
                )
            ).fetchone()

    async def _list_facts(self, user_id: str) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT key, value, version, updated_at FROM memory_facts WHERE user_id=%s AND NOT deleted "
                    "ORDER BY key",
                    (user_id,),
                )
            ).fetchall()

    async def _active_for_user(self, user_id: str) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT fact_id, key, value, version FROM memory_facts WHERE user_id=%s AND NOT deleted",
                    (user_id,),
                )
            ).fetchall()

    async def _all_active(self) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT fact_id, user_id, key, value, version FROM memory_facts WHERE NOT deleted"
                )
            ).fetchall()

    async def save(self, user_id: str, key: str, value: str) -> dict:
        embedder, store = self._embedder, self._vectors
        v = (await embedder.embed_passages([f"{key}: {value}"]))[0]
        row = await self._save(user_id, key, value)
        coll = store.collection(MEMORY, embedder.model)
        await store.ensure(coll, len(v), ["user_id", "fact_id"])
        await store.upsert(
            coll,
            [
                {
                    "id": memory_point_id(row["fact_id"], row["version"]),
                    "vector": v,
                    "payload": {
                        "user_id": user_id,
                        "fact_id": str(row["fact_id"]),
                        "version": row["version"],
                    },
                }
            ],
        )
        # векторы прежних версий этого факта больше не нужны
        await store.delete_filter(
            coll,
            VectorFilter(
                must=(VectorMatch("fact_id", str(row["fact_id"])),),
                must_not=(VectorMatch("version", row["version"]),),
            ),
        )
        return {**row, "fact_id": str(row["fact_id"])}

    async def delete(self, user_id: str, key: str) -> bool:
        embedder, store = self._embedder, self._vectors
        row = await self._delete(user_id, key)
        if row:
            await store.delete_filter(
                store.collection(MEMORY, embedder.model),
                VectorFilter(must=(VectorMatch("fact_id", str(row["fact_id"])),)),
            )
        return row is not None

    async def list_facts(self, user_id: str) -> list[dict]:
        rows = await self._list_facts(user_id)
        return [{**r, "updated_at": r["updated_at"].isoformat()} for r in rows]

    async def search(self, user_id: str, query: str, qv: list[float] | None = None) -> list[dict]:
        """Гибридный поиск по памяти владельца: вектор (Qdrant) + BM25 (по фактам из PostgreSQL), RRF.

        Источник истины — memory_facts: берутся только факты этого пользователя и не удалённые.
        Векторная оценка учитывается, только если версия точки равна действующей версии факта и
        близость не ниже порога; лексическая — если BM25 > 0. Факт без обоих сигналов не попадает в контекст.
        """
        settings, embedder, store = self._settings, self._embedder, self._vectors
        qv = qv or await embedder.embed_query(query)
        mcfg = settings.memory
        pts = await store.search(
            store.collection(MEMORY, embedder.model),
            qv,
            mcfg.top_k * 2,
            VectorFilter(must=(VectorMatch("user_id", user_id),)),
        )
        rows = await self._active_for_user(user_id)
        if not rows:
            return []
        facts = {str(r["fact_id"]): r for r in rows}
        sims = {
            p["payload"]["fact_id"]: float(p["score"])
            for p in pts
            if p["payload"]["fact_id"] in facts
            and p["payload"]["version"] == facts[p["payload"]["fact_id"]]["version"]
            and float(p["score"]) >= mcfg.min_similarity
        }
        vector_rank = sorted(sims, key=sims.get, reverse=True)
        lex: dict[str, float] = {}
        if mcfg.hybrid:
            ids = list(facts)
            scores = await asyncio.to_thread(
                bm25, query, [f"{facts[i]['key']} {facts[i]['value']}" for i in ids]
            )
            lex = {i: s for i, s in zip(ids, scores, strict=True) if s > 0}
        lexical_rank = sorted(lex, key=lex.get, reverse=True)
        fused = rrf(vector_rank, lexical_rank, k=mcfg.rrf_k)
        out = [
            {
                "fact_id": i,
                "key": facts[i]["key"],
                "value": facts[i]["value"],
                "version": facts[i]["version"],
                "similarity": round(sims.get(i, 0.0), 4),
                "bm25": round(lex.get(i, 0.0), 3),
                "rrf": round(score, 5),
            }
            for i, score in fused.items()
        ]
        out.sort(key=lambda f: f["rrf"], reverse=True)
        return out[: mcfg.top_k]

    async def rebuild(self) -> dict:
        """Сверка индекса с memory_facts: удалить устаревшие точки, досоздать недостающие векторы."""
        embedder, store = self._embedder, self._vectors
        coll = store.collection(MEMORY, embedder.model)
        facts = await self._all_active()
        current = {memory_point_id(f["fact_id"], f["version"]): f for f in facts}
        points = await store.scroll_all(coll)
        stale = [p["id"] for p in points if p["id"] not in current]
        await store.delete_ids(coll, stale)
        present = {p["id"] for p in points}
        missing = [f for pid, f in current.items() if pid not in present]
        if missing:
            vecs = await embedder.embed_passages([f"{m['key']}: {m['value']}" for m in missing])
            await store.ensure(coll, len(vecs[0]), ["user_id", "fact_id"])
            await store.upsert(
                coll,
                [
                    {
                        "id": memory_point_id(m["fact_id"], m["version"]),
                        "vector": v,
                        "payload": {
                            "user_id": m["user_id"],
                            "fact_id": str(m["fact_id"]),
                            "version": m["version"],
                        },
                    }
                    for m, v in zip(missing, vecs, strict=True)
                ],
            )
        return {
            "removed_stale": len(stale),
            "embedded": len(missing),
            "embedding_model": embedder.model,
            "vector_collection": coll,
        }
