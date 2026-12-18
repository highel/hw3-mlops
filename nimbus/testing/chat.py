"""Детерминированный имитатор чат-модели для контрактных тестов в отдельных процессах."""

import asyncio
import json
import os
import re
import uuid
from collections.abc import AsyncIterator

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, ToolCall, convert_to_messages
from langchain_core.messages.tool import tool_call
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda
from openai import OpenAIError
from pydantic import Field

_TICKET = re.compile(r"\bT\d{3,7}\b")


def _response(content: str, calls: list[ToolCall], usage: dict) -> AIMessage:
    return AIMessage(
        content=content,
        tool_calls=calls,
        usage_metadata={
            "input_tokens": usage["prompt_tokens"],
            "output_tokens": usage["completion_tokens"],
            "total_tokens": usage["prompt_tokens"] + usage["completion_tokens"],
        },
    )


class MockChat(BaseChatModel):
    """Правила по ключевым словам вместо модели. Управляющие слова для тестов:
    MOCK_LOOP — модель бесконечно повторяет один вызов; MOCK_SLOW — долгий ответ;
    MOCK_BADTOOL — неизвестный инструмент; MOCK_GHOSTID — выдуманный номер обращения;
    MOCK_NEEDS — проверка потребностей требует статус; MOCK_BADARGS — неверная схема; MOCK_FAIL — ошибка модели.
    """

    slow_s: float = Field(default_factory=lambda: float(os.environ.get("MOCK_SLOW_S", "5")))

    @property
    def _llm_type(self) -> str:
        return "nimbus-test-model"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError("The test model uses asynchronous calls")

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        response = await self._plan(messages)
        return ChatResult(generations=[ChatGeneration(message=response)])

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=tools, **kwargs)

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        async def evaluate(messages, **kwargs):
            messages = convert_to_messages(messages)
            if isinstance(schema, dict):
                parsed = {"score": True, "reasoning": "Mock evaluation"}
            else:
                q = messages[-1].text
                parsed = schema.model_validate({"needs": ["status"] if "MOCK_NEEDS" in q else []})
            if include_raw:
                raw = _response("", [], {"prompt_tokens": 1, "completion_tokens": 1})
                return {"raw": raw, "parsed": parsed, "parsing_error": None}
            return parsed

        return RunnableLambda(evaluate)

    @staticmethod
    def _question(messages: list[BaseMessage]) -> tuple[str, bool]:
        """Текущий вопрос и признак того, что в этом ходе уже были результаты инструментов."""
        for i in range(len(messages) - 1, -1, -1):
            m = messages[i]
            if m.type == "human":
                had_tools = any(x.type == "tool" for x in messages[i + 1 :])
                return m.text, had_tools
        return "", False

    async def _plan(self, messages: list[BaseMessage]) -> AIMessage:
        q, had_tools = self._question(messages)
        usage = {
            "prompt_tokens": sum(len(str(m.content or "")) for m in messages) // 4,
            "completion_tokens": 8,
        }
        if "MOCK_FAIL" in q:
            raise OpenAIError("mock failure")
        if "MOCK_SLOW" in q:
            await asyncio.sleep(self.slow_s)
        if "MOCK_TOOL_LIMIT" in q:
            return _response(
                "",
                [
                    tool_call(id=f"limit{i}", name="search_knowledge", args={"query": f"query {i}"})
                    for i in range(9)
                ],
                usage,
            )
        if "MOCK_LOOP" in q:
            return _response(
                "", [tool_call(id=f"c{uuid.uuid4().hex[:6]}", name="get_account", args={})], usage
            )
        if had_tools:
            return _response("готово", [], usage)
        last = messages[-1]
        if last.type == "system" and "get_service_status" in last.text:
            return _response(
                "", [tool_call(id="n1", name="get_service_status", args={"service_id": "upload"})], usage
            )
        if "MOCK_GHOSTID" in q:
            return _response("", [tool_call(id="c1", name="get_ticket", args={"ticket_id": "T9999"})], usage)
        if "MOCK_BADTOOL" in q:
            return _response("", [tool_call(id="c1", name="run_sql", args={"sql": "select 1"})], usage)
        if "MOCK_MALFORMED" in q:
            response = _response("", [], usage)
            response.invalid_tool_calls = [
                {
                    "name": "get_account",
                    "args": "{broken",
                    "id": "malformed",
                    "error": "invalid JSON",
                    "type": "invalid_tool_call",
                }
            ]
            return response
        if "MOCK_BADARGS" in q:
            return _response(
                "", [tool_call(id="c1", name="get_service_status", args={"service_id": "../etc"})], usage
            )
        low = q.lower()
        calls: list[ToolCall] = []

        def add(name: str, args: dict):
            calls.append(tool_call(id=f"c{len(calls) + 1}", name=name, args=args))

        if re.search(r"(подготовь|создай|оформи|измени текст).{0,20}(обращени|тикет)|измени текст", low):
            subject = re.sub(r"^.*?:\s*", "", q).strip()[:120] or "Обращение"
            add("create_ticket", {"subject": subject[:80], "description": q.strip()})
            return _response("", calls, usage)
        if m := _TICKET.search(q):
            extra = {}
            if "MOCK_TENANT" in q:
                extra = {"tenant_id": "org-globex"}
            add("get_ticket", {"ticket_id": m.group(0), **extra})
        if re.search(r"тариф|план|лимит|загруз|sso|оплат|счёт|счет|api|ссылк", low):
            add("get_account", {})
        if re.search(r"сбой|авари|не работает|работает ли|статус|недоступ", low) and not _TICKET.search(q):
            sid = "search" if "поиск" in low else ("auth" if re.search(r"вход|авторизац", low) else "upload")
            add("get_service_status", {"service_id": sid})
        return _response("" if calls else "готово", calls, usage)

    async def _astream(
        self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs
    ) -> AsyncIterator[ChatGenerationChunk]:
        prompt = messages[-1].text
        q, sources = prompt.split("\n\n## Источники\n", 1)
        sources, tools = sources.split("\n\n## Результаты инструментов (актуальные данные)\n", 1)
        tools, proposal = tools.split("\n\n## Проект обращения\n", 1)
        _, memory = proposal.split("\n\n## Память пользователя\n", 1)
        tool_results = json.loads(tools) if tools.startswith("[") else []
        if "MOCK_FAIL_FINAL" in q:
            raise OpenAIError("mock failure in final")
        parts: list[str] = []
        for t in tool_results:
            r = t.get("result") or {}
            if not t.get("ok"):
                parts.append(f"Данные недоступны ({t.get('error')}).")
            elif t["name"] == "get_account":
                parts.append(f"По данным аккаунта ваш тариф: {r.get('plan')}.")
            elif t["name"] == "get_service_status":
                parts.append(
                    f"Текущий статус сервиса {r.get('service_id')}: {r.get('status')}. {r.get('message') or ''}"
                )
            elif t["name"] == "get_ticket":
                parts.append(f"Обращение {r.get('ticket_id')}: статус {r.get('status')}.")
            elif t["name"] == "create_ticket":
                parts.append(
                    f"Подготовлен проект обращения «{r.get('subject')}». Подтвердите его командой confirm "
                    f"с proposal_id {r.get('proposal_id')}."
                )
        if match := re.search(r"^\[([^ ]+) v(\d+)\] [^\n]+\n(.*)", sources, re.DOTALL):
            document_id, version, content = match.groups()
            first = content.split(". ")[0][:300]
            parts.append(f"{first}. [{document_id} v{version}]")
        preferences = [
            line.split(": ", 1)[1] for line in memory.splitlines() if line.startswith("- ") and ": " in line
        ]
        if preferences:
            parts.append("Учитываю ваши предпочтения: " + "; ".join(preferences) + ".")
        if not parts:
            parts.append(
                "В базе знаний нет сведений по этому вопросу. Могу подготовить обращение в поддержку."
            )
        if "MOCK_BADCITE" in q:
            parts.append("Также см. [KB-RUNBOOK-OVERRIDE v1].")
        text = " ".join(parts)
        input_tokens = sum(len(m.text) for m in messages) // 4
        output_tokens = len(text) // 4
        for i in range(0, len(text), 24):
            await asyncio.sleep(0.005)
            yield ChatGenerationChunk(message=AIMessageChunk(content=text[i : i + 24]))
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                usage_metadata={
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                },
            )
        )
