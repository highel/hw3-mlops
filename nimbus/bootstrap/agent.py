"""Композиция HTTP-адаптера агента и зависимостей уровня процесса."""

import logging
import os
from collections.abc import AsyncIterator

import httpx
from aiohttp import web
from dishka import Provider, Scope, provide
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import StructuredTool
from langgraph.graph.state import CompiledStateGraph
from omegaconf import DictConfig
from operetta.app import Application
from operetta.integrations.aiohttp.providers import AIOHTTPServiceRequestProvider
from operetta.integrations.aiohttp.service import AIOHTTPService

from nimbus.agent.application.domain_client import NimbusDeskClient
from nimbus.agent.application.ports import (
    ChatRepository,
    ProposalRepository,
    TraceRepository,
)
from nimbus.agent.chat import ChatService
from nimbus.agent.contracts import AuthenticatedActor
from nimbus.agent.health import HealthCheck
from nimbus.agent.infrastructure.models import open_chat_model
from nimbus.agent.infrastructure.nimbusdesk_client import HttpNimbusDeskClient
from nimbus.agent.infrastructure.repositories.chat import PostgresChatRepository
from nimbus.agent.infrastructure.repositories.proposal import PostgresProposalRepository
from nimbus.agent.infrastructure.repositories.trace import PostgresTraceRepository
from nimbus.agent.pipeline import build_pipeline
from nimbus.agent.proposals import ConfirmProposal
from nimbus.agent.state import ChatCapacity, ConfigVersion, PipelineServices
from nimbus.agent.tools import build_tools
from nimbus.api.agent_errors import agent_errors
from nimbus.api.auth import identity_from_header
from nimbus.api.http import request_errors
from nimbus.bootstrap.storage import StorageProvider
from nimbus.config import config_version, load_service_state
from nimbus.settings import AgentSettings

log = logging.getLogger(__name__)


class AgentProvider(Provider):
    services = provide(PipelineServices, scope=Scope.APP)
    capacity = provide(ChatCapacity, scope=Scope.APP)
    health = provide(HealthCheck, scope=Scope.APP)
    confirm = provide(ConfirmProposal, scope=Scope.REQUEST)
    chat = provide(ChatService, scope=Scope.REQUEST)
    chats = provide(PostgresChatRepository, provides=ChatRepository, scope=Scope.APP)
    proposals = provide(PostgresProposalRepository, provides=ProposalRepository, scope=Scope.APP)

    traces = provide(PostgresTraceRepository, provides=TraceRepository, scope=Scope.APP)

    @provide(scope=Scope.APP)
    def tools(self, config: DictConfig) -> list[StructuredTool]:
        service_ids = [item["service_id"] for item in load_service_state(config)["services"]]
        return build_tools(service_ids)

    @provide(scope=Scope.APP)
    def workflow(self, tools: list[StructuredTool], settings: AgentSettings) -> CompiledStateGraph:
        return build_pipeline(tools, settings.runtime.max_tool_calls)

    @provide(scope=Scope.REQUEST)
    def actor(self, request: web.Request) -> AuthenticatedActor:
        authorization = request.headers.get("Authorization", "")
        identity = identity_from_header(authorization)
        return AuthenticatedActor(identity, authorization.split(" ", 1)[1].strip())

    @provide(scope=Scope.APP)
    async def llm(self, settings: AgentSettings) -> AsyncIterator[BaseChatModel]:
        async with open_chat_model(settings.model) as model:
            yield model

    @provide(scope=Scope.APP)
    async def domain(self, settings: AgentSettings) -> AsyncIterator[NimbusDeskClient]:
        async with httpx.AsyncClient(
            base_url=os.environ.get("DOMAIN_URL", "http://domain:8100"),
            timeout=settings.runtime.tool_timeout_s,
        ) as client:
            yield HttpNimbusDeskClient(client)

    @provide(scope=Scope.APP)
    def version(self, config: DictConfig) -> ConfigVersion:
        version = ConfigVersion(config_version(config))
        log.info("agent started, config %s", version["id"])
        return version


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
        di_providers=[StorageProvider(), AgentProvider(), AIOHTTPServiceRequestProvider()],
        warmup_dependencies=True,
        log_level="info",
    )
