"""Типизированные настройки приложения из конфигурации эксперимента Hydra."""

from typing import Literal, Self

from omegaconf import DictConfig, OmegaConf
from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    @classmethod
    def from_hydra(cls, config: DictConfig) -> Self:
        return cls.model_validate(OmegaConf.to_container(config, resolve=True))


class RuntimeSettings(Settings):
    max_steps: int
    max_tool_calls: int
    max_repeat_calls: int
    max_input_chars: int
    max_duration_s: float
    tool_timeout_s: float
    tool_result_max_chars: int
    history_pairs: int
    needs_check: bool = False
    max_concurrent_requests: int
    max_concurrent_per_user: int
    write_retries: int
    write_retry_backoff_s: float
    stale_request_s: int


class MemorySettings(Settings):
    top_k: int
    min_similarity: float
    hybrid: bool = True
    rrf_k: int = 60


class InjectionFilterSettings(Settings):
    exclude_sources: list[str]
    patterns: list[str]


class RetrievalSettings(Settings):
    chunk_max_chars: int
    chunk_overlap_chars: int
    candidates: int
    top_k: int
    min_similarity: float
    rerank_weight: float
    memory: MemorySettings
    injection_filter: InjectionFilterSettings


class EmbeddingSettings(Settings):
    provider: Literal["local", "openai", "hash"]
    base_url: str
    api_key_env: str
    name: str
    query_prefix: str
    passage_prefix: str
    batch_size: int
    request_timeout_s: float


class ModelSettings(Settings):
    provider: Literal["openai", "mock"]
    base_url: str
    api_key_env: str
    name: str
    temperature: float
    max_output_tokens: int
    planner_max_tokens: int
    request_timeout_s: float
    extra_body: dict = Field(default_factory=dict)
    price_input_per_m: float
    price_output_per_m: float
    embeddings: EmbeddingSettings


class AppSettings(Settings):
    name: str
    tools_version: str
    prompts_dir: str


class HallucinationSettings(Settings):
    timeout_s: float = 15


class AgentSettings(Settings):
    preset_name: str
    app: AppSettings
    runtime: RuntimeSettings
    retrieval: RetrievalSettings
    model: ModelSettings
    hallucination: HallucinationSettings = Field(default_factory=HallucinationSettings)
