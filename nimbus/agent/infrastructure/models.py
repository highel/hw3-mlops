"""Настройка моделей LangChain и управление жизненным циклом их HTTP-клиента."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

from nimbus.settings import ModelSettings


@asynccontextmanager
async def open_chat_model(cfg: ModelSettings) -> AsyncIterator[BaseChatModel]:
    if cfg.provider == "mock":
        from nimbus.testing.chat import MockChat

        yield MockChat()
        return

    async with httpx.AsyncClient(timeout=httpx.Timeout(cfg.request_timeout_s, connect=10)) as client:
        yield ChatOpenAI(
            model=cfg.name,
            base_url=cfg.base_url,
            api_key=os.environ.get(cfg.api_key_env) or "none",
            temperature=cfg.temperature,
            timeout=cfg.request_timeout_s,
            max_retries=0,
            http_async_client=client,
            use_responses_api=False,
            extra_body=cfg.extra_body,
        )


async def model_health(model: BaseChatModel) -> dict:
    try:
        if isinstance(model, ChatOpenAI):
            await model.root_async_client.models.list(timeout=5)
        return {"ok": True}
    except Exception as error:
        return {"ok": False, "error": type(error).__name__}
