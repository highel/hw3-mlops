"""Проверка доступности зависимостей агента."""

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from nimbus.agent.application.domain_client import NimbusDeskClient
from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.agent.application.ports import KnowledgeRepository
from nimbus.agent.application.vector_repository import VectorRepository
from nimbus.agent.infrastructure.models import model_health
from nimbus.agent.state import ConfigVersion
from nimbus.settings import AgentSettings


@dataclass
class HealthCheck:
    version: ConfigVersion
    settings: AgentSettings
    knowledge: KnowledgeRepository
    vectors: VectorRepository
    domain: NimbusDeskClient
    llm: BaseChatModel
    embedder: EmbeddingModel

    async def execute(self, deep: bool) -> tuple[dict, bool]:
        out = {"config_version": self.version["id"], "preset": self.settings.preset_name}
        try:
            out["active_chunks"] = await self.knowledge.active_count()
            out["postgres"] = "ok"
        except Exception as e:  # noqa: BLE001
            out["postgres"] = f"error: {type(e).__name__}"
        q = await self.vectors.health()
        out["qdrant"] = "ok" if q["ok"] else f"error: {q.get('error')}"
        try:
            out["domain"] = "ok" if await self.domain.available() else "unavailable"
        except Exception as e:  # noqa: BLE001
            out["domain"] = f"error: {type(e).__name__}"
        # Модель показывается отдельно: сервис работает и без неё (ответы тогда завершаются failed).
        out["llm"] = await model_health(self.llm)
        if deep:
            out["embeddings"] = await self.embedder.available()
        ok = out.get("postgres") == "ok" and out.get("domain") == "ok" and out.get("qdrant") == "ok"
        return out, ok
