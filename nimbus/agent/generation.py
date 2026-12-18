"""Потоковая выдача ответов по источникам и запись обнаруженных галлюцинаций."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import ToolMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_core.runnables import RunnableGenerator
from langgraph.runtime import Runtime
from openevals.llm import create_async_llm_as_judge
from openevals.prompts import RAG_GROUNDEDNESS_PROMPT

from nimbus.agent import hallucination as hal
from nimbus.agent.context import format_memory, format_proposal, format_sources
from nimbus.agent.contracts import BudgetExceeded, ChatEvent
from nimbus.agent.pipeline import PipelineState
from nimbus.agent.trace import brief_source
from nimbus.config import read_prompt

CITE_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*)\s+v(\d+)")

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext


def citation_filter(
    allowed: set[tuple[str, int]],
    raw: list[str],
    cited: list[tuple[str, int]],
    removed: list[str],
) -> RunnableGenerator:
    def validate(match: re.Match[str]) -> str:
        refs = [(document, int(version)) for document, version in CITE_RE.findall(match.group())]
        if not refs:
            return match.group()
        valid = [ref for ref in refs if ref in allowed]
        removed.extend(f"{d} v{v}" for d, v in refs if (d, v) not in allowed)
        cited.extend(ref for ref in valid if ref not in cited)
        return "[" + ", ".join(f"{d} v{v}" for d, v in valid) + "]" if valid else ""

    async def transform(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
        pending = ""
        async for chunk in chunks:
            raw.append(chunk)
            pending += chunk
            # Сохраняем незакрытую скобку до получения соответствующей закрывающей.
            last_open = pending.rfind("[")
            boundary = last_open if last_open > pending.rfind("]") else len(pending)
            complete, pending = pending[:boundary], pending[boundary:]
            if complete:
                yield re.sub(r"\[[^\[\]]*\]", validate, complete)
        if pending:
            yield pending

    return RunnableGenerator(transform)


async def generate(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    history, facts = state["history"], state["facts"]
    cfg = run.settings
    chunks = list(run.sources.values())
    allowed = {(c["document_id"], int(c["version"])) for c in chunks}
    tool_results = [
        {
            "name": t.name,
            "ok": t.status == "success",
            "result": t.artifact.get("result"),
            "error": t.artifact.get("error"),
        }
        for t in state["messages"]
        if isinstance(t, ToolMessage) and t.name != "search_knowledge"
    ]
    sources_block = format_sources(chunks)
    tools_block = (
        json.dumps(tool_results, ensure_ascii=False, default=str) if tool_results else "(не вызывались)"
    )
    if run.result.proposal:
        proposal_block = "Подготовлен в этом запросе:\n" + format_proposal(run.result.proposal)
    elif run.pending:
        proposal_block = (
            "В этом запросе проект НЕ менялся. Действует ранее подготовленный:\n"
            + format_proposal(run.pending)
        )
    else:
        proposal_block = "(нет)"
    user_block = (
        f"Вопрос пользователя: {run.message}\n\n## Источники\n{sources_block}\n\n"
        f"## Результаты инструментов (актуальные данные)\n{tools_block}\n\n"
        f"## Проект обращения\n{proposal_block}\n\n"
        f"## Память пользователя\n{format_memory(facts)}"
    )
    messages = [
        {"role": "system", "content": read_prompt(cfg, "final")},
        *history,
        {"role": "user", "content": user_block},
    ]
    if len(json.dumps(messages, ensure_ascii=False)) > cfg.runtime.max_input_chars * 1.5:
        raise BudgetExceeded("input_too_large")
    raw: list[str] = []
    cited: list[tuple[str, int]] = []
    removed: list[str] = []
    usage = UsageMetadataCallbackHandler()
    chain = (
        run.services.llm.bind(max_tokens=cfg.model.max_output_tokens, stream_usage=True)
        | StrOutputParser()
        | citation_filter(allowed, raw, cited, removed)
    )
    async with run.tracer.span("final", sources=[brief_source(c) for c in chunks]) as sp:
        async for text in chain.astream(messages, config={"callbacks": [usage]}):
            run.emit_text(text)
        sp.update(
            usage=run.account_usage(
                {
                    "input_tokens": sum(item["input_tokens"] for item in usage.usage_metadata.values()),
                    "output_tokens": sum(item["output_tokens"] for item in usage.usage_metadata.values()),
                }
            ),
            cited=[f"{d} v{v}" for d, v in cited],
            removed_citations=removed,
            chars=len(run.result.text),
        )
    run.result.sources = [{"document_id": d, "version": v} for d, v in cited]
    return {"raw_answer": "".join(raw), "tool_results": tool_results}


async def verify_answer(state: PipelineState, runtime: Runtime):
    """Записать результаты проверки ответа после потоковой выдачи и опубликовать проверенные ссылки."""
    run: RequestContext = runtime.context
    chunks = list(run.sources.values())
    allowed = {(c["document_id"], int(c["version"])) for c in chunks}
    tool_results = state["tool_results"]
    run.grounding.add(format_sources(chunks))
    run.grounding.add(tool_results)
    findings = hal.scan_answer(
        state["raw_answer"],
        allowed,
        run.grounding,
        {tool.name for tool in run.services.tools},
        {t.name for t in state["messages"] if isinstance(t, ToolMessage) and t.status == "success"},
    )
    try:
        async with asyncio.timeout(run.settings.hallucination.timeout_s):
            usage = UsageMetadataCallbackHandler()
            judge = run.services.llm.model_copy(
                update={
                    "callbacks": [usage],
                    "max_tokens": run.settings.model.max_output_tokens,
                }
            )
            evaluator = create_async_llm_as_judge(
                prompt=RAG_GROUNDEDNESS_PROMPT,
                feedback_key="groundedness",
                system="Give a concise explanation of at most 60 words.",
                judge=judge,
                structured_output_kwargs={"method": "json_schema"},
            )
            assessment = await evaluator(context=run.grounding.texts, outputs=state["raw_answer"])
        run.account_usage(
            {
                "input_tokens": sum(item["input_tokens"] for item in usage.usage_metadata.values()),
                "output_tokens": sum(item["output_tokens"] for item in usage.usage_metadata.values()),
            }
        )
        await run.tracer.record("groundedness", assessment)
        if assessment["score"] is False:
            findings.append(
                hal.Finding("ungrounded_answer", assessment.get("comment") or "Unsupported answer")
            )
    except Exception as error:
        await run.tracer.record("groundedness", {"error": type(error).__name__}, status="error")
    if findings:
        await run.tracer.record("hallucination", {"answer": [f.as_dict() for f in findings]})
    if run.filtered:
        await run.tracer.record(
            "injection_filter",
            {
                "filtered": [brief_source(f) for f in run.filtered.values()],
                "action": "excluded from model context",
            },
        )
    run.emit(ChatEvent.SOURCES, {"sources": run.result.sources})
    return {}
