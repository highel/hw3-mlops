"""Композиция HTTP-адаптера агента и зависимостей уровня процесса."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator

import httpx
from aiohttp import web
from dishka import Provider, Scope, provide
from langchain.agents.middleware import ToolCallLimitMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import StructuredTool
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from omegaconf import DictConfig
from operetta.app import Application
from operetta.integrations.aiohttp.providers import AIOHTTPServiceRequestProvider
from operetta.integrations.aiohttp.service import AIOHTTPService
from psycopg_pool import AsyncConnectionPool

from nimbus.agent.application.domain_client import NimbusDeskClient
from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.agent.application.ports import (
    ChatRepository,
    KnowledgeRepository,
    MemoryRepository,
    ProposalRepository,
    TraceRepository,
)
from nimbus.agent.application.vector_repository import VectorRepository
from nimbus.agent.chat import ChatService
from nimbus.agent.contracts import AuthenticatedActor
from nimbus.agent.embeddings import make_embeddings
from nimbus.agent.infrastructure.models import open_chat_model
from nimbus.agent.infrastructure.nimbusdesk_client import HttpNimbusDeskClient
from nimbus.agent.infrastructure.repositories.chat import PostgresChatRepository
from nimbus.agent.infrastructure.repositories.knowledge import IndexedKnowledgeRepository
from nimbus.agent.infrastructure.repositories.memory import IndexedMemoryRepository
from nimbus.agent.infrastructure.repositories.proposal import PostgresProposalRepository
from nimbus.agent.infrastructure.repositories.trace import PostgresTraceRepository
from nimbus.agent.infrastructure.repositories.vectors import QdrantVectorRepository
from nimbus.agent.pipeline import build_pipeline
from nimbus.agent.state import AgentState
from nimbus.agent.tool_policy import make_tool_node
from nimbus.agent.tools import build_tools
from nimbus.api.agent_errors import agent_errors
from nimbus.api.auth import identity_from_header
from nimbus.api.http import request_errors
from nimbus.config import config_version, get_config, load_service_state
from nimbus.settings import AgentSettings
from nimbus.storage.db import apply_schema, open_pool

log = logging.getLogger(__name__)


class AgentProvider(Provider):
    chat = provide(ChatService, scope=Scope.REQUEST)
    chats = provide(PostgresChatRepository, provides=ChatRepository, scope=Scope.APP)
    proposals = provide(PostgresProposalRepository, provides=ProposalRepository, scope=Scope.APP)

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

    traces = provide(PostgresTraceRepository, provides=TraceRepository, scope=Scope.APP)

    @provide(scope=Scope.APP)
    def tools(self, config: DictConfig) -> list[StructuredTool]:
        service_ids = [item["service_id"] for item in load_service_state(config)["services"]]
        return build_tools(service_ids)

    @provide(scope=Scope.APP)
    def tool_node(self, tools: list[StructuredTool]) -> ToolNode:
        return make_tool_node(tools)

    @provide(scope=Scope.APP)
    def workflow(self, tool_node: ToolNode, settings: AgentSettings) -> CompiledStateGraph:
        limiter = ToolCallLimitMiddleware(run_limit=settings.runtime.max_tool_calls, exit_behavior="error")
        return build_pipeline(tool_node, limiter)

    @provide(scope=Scope.REQUEST)
    def actor(self, request: web.Request) -> AuthenticatedActor:
        authorization = request.headers.get("Authorization", "")
        identity = identity_from_header(authorization)
        return AuthenticatedActor(identity, authorization.split(" ", 1)[1].strip())

    @provide(scope=Scope.APP)
    def config(self) -> DictConfig:
        return get_config()

    @provide(scope=Scope.APP)
    def settings(self, config: DictConfig) -> AgentSettings:
        return AgentSettings.from_hydra(config)

    @provide(scope=Scope.APP)
    async def pool(self, settings: AgentSettings) -> AsyncIterator[AsyncConnectionPool]:
        pool = await open_pool(max_size=settings.runtime.max_concurrent_requests * 2 + 4)
        try:
            await apply_schema(pool)
            yield pool
        finally:
            await pool.close()

    @provide(scope=Scope.APP)
    async def vectors(self) -> AsyncIterator[VectorRepository]:
        repository = QdrantVectorRepository()
        try:
            yield repository
        finally:
            await repository.aclose()

    @provide(scope=Scope.APP)
    async def llm(self, settings: AgentSettings) -> AsyncIterator[BaseChatModel]:
        async with open_chat_model(settings.model) as model:
            yield model

    @provide(scope=Scope.APP)
    async def embeddings(self, settings: AgentSettings) -> AsyncIterator[EmbeddingModel]:
        model = await asyncio.to_thread(make_embeddings, settings.model.embeddings)
        try:
            yield model
        finally:
            await model.aclose()

    @provide(scope=Scope.APP)
    async def domain(self, settings: AgentSettings) -> AsyncIterator[NimbusDeskClient]:
        async with httpx.AsyncClient(
            base_url=os.environ.get("DOMAIN_URL", "http://domain:8100"),
            timeout=settings.runtime.tool_timeout_s,
        ) as client:
            yield HttpNimbusDeskClient(client)

    @provide(scope=Scope.APP)
    def state(
        self,
        config: DictConfig,
        settings: AgentSettings,
        chats: ChatRepository,
        proposals: ProposalRepository,
        knowledge: KnowledgeRepository,
        memory: MemoryRepository,
        traces: TraceRepository,
        vectors: VectorRepository,
        llm: BaseChatModel,
        embedder: EmbeddingModel,
        domain: NimbusDeskClient,
        tools: list[StructuredTool],
    ) -> AgentState:
        version = config_version(config)
        log.info("agent started, config %s", version["id"])
        return AgentState(
            settings=settings,
            config_version=version,
            chats=chats,
            proposals=proposals,
            knowledge=knowledge,
            memory=memory,
            traces=traces,
            llm=llm,
            embedder=embedder,
            vectors=vectors,
            domain=domain,
            tools=tools,
            global_sem=asyncio.Semaphore(settings.runtime.max_concurrent_requests),
        )


def build_application(host: str, port: int, static_root: str) -> Application:
    from nimbus.api.agent import routes

    return Application(
        AIOHTTPService(
            address=host,
            port=port,
            routes=routes(),
            inner_middlewares=[request_errors, agent_errors],
            handler_cancellation=True,
            static_files_root=static_root,
            docs_title="NimbusDesk agent",
            docs_servers=("/",),
        ),
        di_providers=[AgentProvider(), AIOHTTPServiceRequestProvider()],
        warmup_dependencies=True,
        log_level="info",
    )
