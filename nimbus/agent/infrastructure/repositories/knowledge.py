"""Репозиторий базы знаний на основе PostgreSQL и векторного индекса Qdrant."""

import hashlib
import re

from langchain_text_splitters import RecursiveCharacterTextSplitter
from psycopg_pool import AsyncConnectionPool

from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.agent.application.ports import SearchResult
from nimbus.agent.application.vector_repository import VectorFilter, VectorMatch, VectorRepository, point_id
from nimbus.settings import RetrievalSettings

KNOWLEDGE = "knowledge"


def chunk_text(text: str, max_chars: int, overlap: int) -> list[tuple[int, int, str]]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=max_chars,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", ". ", "! ", "? ", " ", ""],
        keep_separator="end",
        add_start_index=True,
    )
    return [
        (doc.metadata["start_index"], doc.metadata["start_index"] + len(doc.page_content), doc.page_content)
        for doc in splitter.create_documents([text])
    ]


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def is_suspicious(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.M) for p in patterns)


def select_indexable(docs: list[dict]) -> list[dict]:
    """Действующие общедоступные документы, по одной (последней) версии на document_id."""
    best: dict[str, dict] = {}
    for d in docs:
        if d.get("scope") != "public" or d.get("status", "active") not in {"active", "current"}:
            continue
        cur = best.get(d["document_id"])
        if cur is None or int(d["version"]) > int(cur["version"]):
            best[d["document_id"]] = d
    return sorted(best.values(), key=lambda d: d["document_id"])


_STOP = set(
    "и в во на не что как ли для по с со к ко у о об от до из за же бы то это а но или при мы вы я".split()
)


def _terms(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[\wё]+", text.lower()) if w not in _STOP and len(w) > 1}


def lexical_score(query: str, text: str) -> float:
    q = _terms(query)
    return len(q & _terms(text)) / len(q) if q else 0.0


class IndexedKnowledgeRepository:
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

    async def _save_documents(self, documents: list[dict]) -> None:
        async with self._pool.connection() as conn:
            for d in documents:
                await conn.execute(
                    """INSERT INTO knowledge_documents (document_id,version,title,scope,status,source,text,text_hash,tenant_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (document_id, version) DO UPDATE SET title=EXCLUDED.title, scope=EXCLUDED.scope,
                           status=EXCLUDED.status, source=EXCLUDED.source, text=EXCLUDED.text,
                           text_hash=EXCLUDED.text_hash, tenant_id=EXCLUDED.tenant_id""",
                    (
                        d["document_id"],
                        int(d["version"]),
                        d["title"],
                        d["scope"],
                        d.get("status", "active"),
                        d.get("source_kind", d.get("source", "kb")),
                        d["text"],
                        d["text_hash"],
                        d.get("tenant_id"),
                    ),
                )

    async def _existing_chunks(self, chunk_ids: list[str]) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    "SELECT chunk_id, title, text, char_start, char_end, doc_text_hash, embedding_model, scope, source, tenant_id, suspicious FROM knowledge_chunks WHERE chunk_id = ANY(%s)",
                    (chunk_ids,),
                )
            ).fetchall()

    async def _activate_chunks(
        self, chunks: list[dict], active_ids: list[str], model: str
    ) -> tuple[list[str], dict]:
        async with self._pool.connection() as conn, conn.transaction():
            for w in chunks:
                await conn.execute(
                    """INSERT INTO knowledge_chunks (chunk_id, document_id, version, chunk_index, title, scope, source, tenant_id,
                           text, char_start, char_end, doc_text_hash, suspicious, embedding_model, active)
                       VALUES (%(chunk_id)s,%(document_id)s,%(version)s,%(chunk_index)s,%(title)s,%(scope)s,%(source)s,%(tenant_id)s,
                           %(text)s,%(char_start)s,%(char_end)s,%(doc_text_hash)s,%(suspicious)s,%(model)s,false)
                       ON CONFLICT (chunk_id) DO UPDATE SET title=EXCLUDED.title, text=EXCLUDED.text, char_start=EXCLUDED.char_start,
                           char_end=EXCLUDED.char_end, doc_text_hash=EXCLUDED.doc_text_hash,
                           scope=EXCLUDED.scope, source=EXCLUDED.source, tenant_id=EXCLUDED.tenant_id,
                           suspicious=EXCLUDED.suspicious, embedding_model=EXCLUDED.embedding_model, indexed_at=now()""",
                    {**w, "model": model},
                )
            # Транзакционное переключение активного набора фрагментов (источник истины для поиска).
            await conn.execute("UPDATE knowledge_chunks SET active = (chunk_id = ANY(%s))", (active_ids,))
            inactive = [
                r["chunk_id"]
                for r in await (
                    await conn.execute("SELECT chunk_id FROM knowledge_chunks WHERE NOT active")
                ).fetchall()
            ]
            stats = await (
                await conn.execute(
                    "SELECT count(*) FILTER (WHERE active) AS active, count(*) AS total, "
                    "count(*) FILTER (WHERE active AND suspicious) AS suspicious FROM knowledge_chunks"
                )
            ).fetchone()
        return inactive, stats

    async def _public_candidates(self, chunk_ids: list[str], model: str) -> list[dict]:
        async with self._pool.connection() as conn:
            return await (
                await conn.execute(
                    """SELECT chunk_id, document_id, version, title, source, suspicious, text FROM knowledge_chunks
                       WHERE chunk_id = ANY(%s) AND active AND scope = 'public' AND embedding_model = %s""",
                    (chunk_ids, model),
                )
            ).fetchall()

    async def active_count(self) -> int:
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT count(*) FILTER (WHERE active) AS n FROM knowledge_chunks WHERE embedding_model=%s",
                    (self._embedder.model,),
                )
            ).fetchone()
        return row["n"]

    async def index(self, docs: list[dict]) -> dict:
        settings, embedder, store = self._settings, self._embedder, self._vectors
        rcfg = settings
        patterns = list(rcfg.injection_filter.patterns)
        model = embedder.model
        coll = store.collection(KNOWLEDGE, model)
        await self._save_documents([{**d, "text_hash": _hash(d["text"])} for d in docs])
        eligible = select_indexable(docs)
        wanted: list[dict] = []
        for d in eligible:
            for i, (s, e, t) in enumerate(
                chunk_text(d["text"], rcfg.chunk_max_chars, rcfg.chunk_overlap_chars)
            ):
                wanted.append(
                    {
                        "chunk_id": f"{d['document_id']}:v{int(d['version'])}:{i}",
                        "document_id": d["document_id"],
                        "version": int(d["version"]),
                        "chunk_index": i,
                        "title": d["title"],
                        "scope": d["scope"],
                        "tenant_id": d.get("tenant_id"),
                        "source": d.get("source_kind", d.get("source", "kb")),
                        "text": t,
                        "char_start": s,
                        "char_end": e,
                        "doc_text_hash": _hash(d["text"]),
                        "suspicious": is_suspicious(t, patterns),
                    }
                )
        ids = [w["chunk_id"] for w in wanted]
        rows = await self._existing_chunks(ids)
        have = {r["chunk_id"]: r for r in rows}
        in_qdrant = await store.retrieve_ids(coll, [point_id(i) for i in ids])
        todo = [
            w
            for w in wanted
            if w["chunk_id"] not in have
            or have[w["chunk_id"]]["doc_text_hash"] != w["doc_text_hash"]
            or have[w["chunk_id"]]["embedding_model"] != model
            or any(
                have[w["chunk_id"]][key] != w[key]
                for key in (
                    "title",
                    "text",
                    "char_start",
                    "char_end",
                    "scope",
                    "source",
                    "tenant_id",
                    "suspicious",
                )
            )
            or point_id(w["chunk_id"]) not in in_qdrant
        ]
        vectors = await embedder.embed_passages([f"{w['title']}. {w['text']}" for w in todo]) if todo else []
        if todo:
            await store.ensure(coll, len(vectors[0]), ["scope", "document_id", "tenant_id"])
            await store.upsert(
                coll,
                [
                    {
                        "id": point_id(w["chunk_id"]),
                        "vector": v,
                        "payload": {
                            "chunk_id": w["chunk_id"],
                            "document_id": w["document_id"],
                            "version": w["version"],
                            "scope": w["scope"],
                            "tenant_id": w["tenant_id"],
                        },
                    }
                    for w, v in zip(todo, vectors, strict=True)
                ],
            )
        inactive, stats = await self._activate_chunks(todo, ids, model)
        # Старые версии убираются и из векторного индекса (после фиксации транзакции).
        await store.delete_ids(coll, [point_id(c) for c in inactive])
        return {
            "documents_total": len(docs),
            "documents_indexed": len(eligible),
            "chunks_active": stats["active"],
            "chunks_total": stats["total"],
            "chunks_embedded_now": len(todo),
            "chunks_suspicious": stats["suspicious"],
            "embedding_model": model,
            "vector_collection": coll,
        }

    async def search(
        self, query: str, top_k: int | None = None, qv: list[float] | None = None
    ) -> SearchResult:
        settings, embedder, store = self._settings, self._embedder, self._vectors
        rcfg = settings
        top_k = top_k or rcfg.top_k
        qv = qv or await embedder.embed_query(query)
        coll = store.collection(KNOWLEDGE, embedder.model)
        # берём с запасом: кандидаты перепроверяются в SQL
        pts = await store.search(
            coll, qv, rcfg.candidates * 2, VectorFilter(must=(VectorMatch("scope", "public"),))
        )
        sims = {p["payload"]["chunk_id"]: float(p["score"]) for p in pts}
        rows = await self._public_candidates(list(sims), embedder.model)
        rows.sort(key=lambda r: sims[r["chunk_id"]], reverse=True)
        rows = rows[: rcfg.candidates]
        w = float(rcfg.rerank_weight)
        excl = set(rcfg.injection_filter.exclude_sources)
        cands = []
        for rank, r in enumerate(rows):
            sim = sims[r["chunk_id"]]
            lex = lexical_score(query, r["title"] + " " + r["text"])
            cands.append(
                {
                    **r,
                    "similarity": round(sim, 4),
                    "lexical": round(lex, 3),
                    "score": round((1 - w) * sim + w * lex, 4),
                    "vector_rank": rank,
                }
            )
        cands.sort(key=lambda c: c["score"], reverse=True)
        hits, filtered = [], []
        for c in cands:
            if c["similarity"] < rcfg.min_similarity:
                continue
            if c["source"] in excl or c["suspicious"]:
                filtered.append(c)
                continue
            if len(hits) < top_k:
                hits.append(c)
        return SearchResult(hits=hits, filtered=filtered, candidates=cands)
