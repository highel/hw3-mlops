"""Общие зависимости и локальные для процесса ограничения запросов агента."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import StructuredTool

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
from nimbus.settings import AgentSettings


@dataclass
class AgentState:
    settings: AgentSettings
    config_version: dict
    chats: ChatRepository
    proposals: ProposalRepository
    knowledge: KnowledgeRepository
    memory: MemoryRepository
    traces: TraceRepository
    llm: BaseChatModel
    embedder: EmbeddingModel
    vectors: VectorRepository
    domain: NimbusDeskClient
    tools: list[StructuredTool]
    global_sem: asyncio.Semaphore
    per_user: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))
