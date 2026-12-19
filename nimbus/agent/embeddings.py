"""Адаптер эмбеддингов для локального Sentence Transformers или LangChain OpenAI."""

from __future__ import annotations

import asyncio
import math
import os
import threading

import httpx

from nimbus.agent.application.model_ports import EmbeddingModel
from nimbus.settings import EmbeddingSettings


class ModelEmbeddings:
    def __init__(self, cfg: EmbeddingSettings):
        self.cfg = cfg
        self.model = cfg.name
        self.client = None
        self.lock = threading.Lock()
        if cfg.provider == "local":
            import torch
            from sentence_transformers import SentenceTransformer

            torch.set_num_threads(int(os.environ.get("EMBEDDER_THREADS", "4")))
            self.encoder = SentenceTransformer(cfg.name, device="cpu")
            self.encoder.max_seq_length = 512
        else:
            from langchain_openai import OpenAIEmbeddings

            self.client = httpx.AsyncClient(timeout=cfg.request_timeout_s)
            self.encoder = OpenAIEmbeddings(
                http_async_client=self.client,
                model=cfg.name,
                base_url=cfg.base_url,
                api_key=os.environ.get(cfg.api_key_env) or "none",
                chunk_size=cfg.batch_size,
                request_timeout=cfg.request_timeout_s,
                check_embedding_ctx_length=False,
            )

    async def aclose(self):
        if self.client is not None:
            await self.client.aclose()

    def _encode(self, texts: list[str]) -> list[list[float]]:
        with self.lock:
            return self.encoder.encode(
                texts, batch_size=self.cfg.batch_size, normalize_embeddings=True, show_progress_bar=False
            ).tolist()

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.cfg.provider == "local":
            return await asyncio.to_thread(self._encode, texts)
        return [_normalize(v) for v in await self.encoder.aembed_documents(texts)]

    async def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return await self._embed([self.cfg.passage_prefix + t for t in texts])

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([self.cfg.query_prefix + text]))[0]

    async def available(self) -> dict:
        try:
            await self.embed_query("ping")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)[:120]}


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def make_embeddings(cfg: EmbeddingSettings) -> EmbeddingModel:
    if cfg.provider == "hash":
        from nimbus.testing.embeddings import HashEmbeddings

        return HashEmbeddings(cfg)
    return ModelEmbeddings(cfg)
