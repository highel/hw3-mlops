"""Общие зависимости и локальные для процесса ограничения запросов агента."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from typing import NewType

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
from nimbus.settings import AgentSettings

ConfigVersion = NewType("ConfigVersion", dict)


@dataclass(frozen=True)
class PipelineServices:
    settings: AgentSettings
    config_version: ConfigVersion
    chats: ChatRepository
    proposals: ProposalRepository
    knowledge: KnowledgeRepository
    memory: MemoryRepository
    traces: TraceRepository
    llm: BaseChatModel
    embedder: EmbeddingModel
    domain: NimbusDeskClient
    tools: list[StructuredTool]


class ChatCapacity:
    def __init__(self, settings: AgentSettings):
        self.global_sem = asyncio.Semaphore(settings.runtime.max_concurrent_requests)
        self.per_user: defaultdict[str, int] = defaultdict(int)
