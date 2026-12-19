"""Общие зависимости для индексации и поиска в агенте и CLI."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing

from dishka import Provider, Scope, provide
from omegaconf import DictConfig
from psycopg_pool import AsyncConnectionPool

from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.agent.application.ports import KnowledgeRepository, MemoryRepository
from nimbus.agent.application.vector_repository import VectorRepository
from nimbus.agent.embeddings import make_embeddings
from nimbus.agent.infrastructure.repositories.knowledge import IndexedKnowledgeRepository
from nimbus.agent.infrastructure.repositories.memory import IndexedMemoryRepository
from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
from nimbus.config import get_config
from nimbus.settings import AgentSettings
from nimbus.storage.db import database_pool


class StorageProvider(Provider):
    def __init__(self, pool_size: int | None = None):
        super().__init__()
        self.pool_size = pool_size

    @provide(scope=Scope.APP)
    def knowledge(
        self,
        pool: AsyncConnectionPool,
        embedder: EmbeddingModel,
        vectors: VectorRepository,
        settings: AgentSettings,
    ) -> KnowledgeRepository:
        return IndexedKnowledgeRepository(pool, embedder, vectors, settings.retrieval)

    @provide(scope=Scope.APP)
    def memory(
        self,
        pool: AsyncConnectionPool,
        embedder: EmbeddingModel,
        vectors: VectorRepository,
        settings: AgentSettings,
    ) -> MemoryRepository:
        return IndexedMemoryRepository(pool, embedder, vectors, settings.retrieval)

    @provide(scope=Scope.APP)
    def config(self) -> DictConfig:
        return get_config()

    @provide(scope=Scope.APP)
    def settings(self, config: DictConfig) -> AgentSettings:
        return AgentSettings.from_hydra(config)

    @provide(scope=Scope.APP)
    async def pool(self, settings: AgentSettings) -> AsyncIterator[AsyncConnectionPool]:
        async with database_pool(
            max_size=self.pool_size or settings.runtime.max_concurrent_requests * 2 + 4
        ) as pool:
            yield pool

    @provide(scope=Scope.APP)
    async def vectors(self) -> AsyncIterator[VectorRepository]:
        async with aclosing(QdrantVectorRepository()) as repository:
            yield repository

    @provide(scope=Scope.APP)
    async def embeddings(self, settings: AgentSettings) -> AsyncIterator[EmbeddingModel]:
        async with aclosing(await asyncio.to_thread(make_embeddings, settings.model.embeddings)) as model:
            yield model
