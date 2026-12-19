"""Данные и накопленные результаты одного запроса LangGraph."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID

from langgraph.config import get_stream_writer

from nimbus.agent.contracts import AuthenticatedActor, ChatEvent, RunResult
from nimbus.agent.hallucination import Grounding
from nimbus.agent.state import PipelineServices
from nimbus.agent.trace import Tracer
from nimbus.settings import AgentSettings


@dataclass(kw_only=True)
class RequestContext:
    services: PipelineServices
    actor: AuthenticatedActor
    dialog_id: str
    request_id: UUID
    message: str

    result: RunResult = field(default_factory=RunResult)
    t0: float = field(default_factory=time.monotonic)
    sources: dict[str, dict] = field(default_factory=dict)
    filtered: dict[str, dict] = field(default_factory=dict)
    pending: dict | None = None
    tracer: Tracer = field(init=False, repr=False)
    grounding: Grounding = field(init=False, repr=False)
    repeated_calls: Counter[str] = field(default_factory=Counter, repr=False)
    tool_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def __post_init__(self):
        self.tracer = Tracer(self.services.traces, self.request_id)

    @property
    def settings(self) -> AgentSettings:
        return self.services.settings

    def account_usage(self, metadata: dict | None) -> dict:
        usage = metadata or {}
        tokens = {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
        }
        self.result.usage["prompt_tokens"] += tokens["prompt_tokens"]
        self.result.usage["completion_tokens"] += tokens["completion_tokens"]
        self.result.usage["llm_calls"] += 1
        return tokens

    def add_sources(self, hits: list[dict], filtered: list[dict]):
        for h in hits:
            self.sources.setdefault(h["chunk_id"], h)
        for f in filtered:
            self.filtered.setdefault(f["chunk_id"], f)

    def emit(self, event: ChatEvent, data: dict):
        get_stream_writer()((event, data))

    def on_proposal(self, p: dict):
        self.grounding.add(p)
        self.result.proposal = p
        self.emit(ChatEvent.PROPOSAL, p)

    def emit_text(self, text: str):
        if not text:
            return
        if self.result.ttft_ms is None and text.strip():
            self.result.ttft_ms = int((time.monotonic() - self.t0) * 1000)
        self.result.text += text
        self.emit(ChatEvent.TEXT, {"delta": text})
