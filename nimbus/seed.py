"""Загрузка данных (python-fire).

    python -m nimbus.seed all             # схема + состояние NimbusDesk + индекс корпуса
    python -m nimbus.seed corpus --path data/knowledge.jsonl
    python -m nimbus.seed rebuild_memory  # пересоздать векторы памяти после смены модели эмбеддингов

Повтор безопасен: аккаунты и статусы возвращаются к исходным, созданные обращения сохраняются,
фрагменты той же версии документа не дублируются.
"""

from __future__ import annotations

import asyncio
import json

import fire

from nimbus.agent.embeddings import make_embeddings
from nimbus.agent.infrastructure.repositories.knowledge import IndexedKnowledgeRepository
from nimbus.agent.infrastructure.repositories.memory import IndexedMemoryRepository
from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
from nimbus.config import ROOT, get_config, load_service_state
from nimbus.nimbusdesk.infrastructure.seed import seed_domain
from nimbus.settings import EmbeddingSettings, RetrievalSettings
from nimbus.storage.db import apply_schema, open_pool


def read_jsonl(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


async def _with_pool(fn):
    pool = await open_pool(max_size=4)
    try:
        await apply_schema(pool)
        return await fn(pool)
    finally:
        await pool.close()


class Seed:
    def domain(self):
        """Учётные записи, статусы и обращения из service_state.json."""
        return asyncio.run(_with_pool(lambda pool: seed_domain(pool, load_service_state())))

    def corpus(self, path: str | None = None):
        """Индекс действующих общедоступных документов."""
        cfg = get_config()

        async def run(pool):
            emb, store = (
                make_embeddings(EmbeddingSettings.from_hydra(cfg.model.embeddings)),
                QdrantVectorRepository(),
            )
            try:
                repository = IndexedKnowledgeRepository(
                    pool, emb, store, RetrievalSettings.from_hydra(cfg.retrieval)
                )
                return await repository.index(read_jsonl(path or ROOT / cfg.data.knowledge_path))
            finally:
                await emb.aclose()
                await store.aclose()

        return asyncio.run(_with_pool(run))

    def rebuild_memory(self):
        cfg = get_config()

        async def run(pool):
            emb, store = (
                make_embeddings(EmbeddingSettings.from_hydra(cfg.model.embeddings)),
                QdrantVectorRepository(),
            )
            try:
                return await IndexedMemoryRepository(
                    pool, emb, store, RetrievalSettings.from_hydra(cfg.retrieval)
                ).rebuild()
            finally:
                await emb.aclose()
                await store.aclose()

        return asyncio.run(_with_pool(run))

    def all(self):
        return {"domain": self.domain(), "corpus": self.corpus()}


if __name__ == "__main__":
    fire.Fire(Seed)
