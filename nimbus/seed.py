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
from dishka import make_async_container

from nimbus.agent.application.ports import KnowledgeRepository, MemoryRepository
from nimbus.bootstrap.storage import StorageProvider
from nimbus.config import ROOT, get_config, load_service_state
from nimbus.nimbusdesk.infrastructure.seed import seed_domain
from nimbus.storage.db import database_pool


def read_jsonl(path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class Seed:
    def domain(self):
        """Учётные записи, статусы и обращения из service_state.json."""

        async def run():
            async with database_pool(max_size=4) as pool:
                return await seed_domain(pool, load_service_state())

        return asyncio.run(run())

    def corpus(self, path: str | None = None):
        """Индекс действующих общедоступных документов."""
        docs = read_jsonl(path or ROOT / get_config().data.knowledge_path)

        async def run():
            async with make_async_container(StorageProvider(pool_size=4)) as container:
                repository = await container.get(KnowledgeRepository)
                return await repository.index(docs)

        return asyncio.run(run())

    def rebuild_memory(self):
        async def run():
            async with make_async_container(StorageProvider(pool_size=4)) as container:
                repository = await container.get(MemoryRepository)
                return await repository.rebuild()

        return asyncio.run(run())

    def all(self):
        return {"domain": self.domain(), "corpus": self.corpus()}


if __name__ == "__main__":
    fire.Fire(Seed)
