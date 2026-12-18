"""Прикладные ограничения инструментов, проверка галлюцинаций и перехват вызовов ToolNode."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolCallRequest, ToolInvocationError

from nimbus.agent import hallucination as hal
from nimbus.agent.application.domain_client import DomainFailure
from nimbus.agent.contracts import BudgetExceeded, ChatEvent
from nimbus.agent.tools import ToolArtifact, tool_content
from nimbus.agent.trace import brief_source

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext


async def guard_tool_call(request: ToolCallRequest, execute) -> ToolMessage:
    run = request.runtime.context

    call = request.tool_call
    step = request.runtime.state["step"]
    name = call["name"]
    parsed = call["args"]
    arguments = json.dumps(parsed, ensure_ascii=False)
    signature = f"{name}:{json.dumps(parsed, sort_keys=True, ensure_ascii=False)}"
    limits = run.settings.runtime

    # ToolNode выполняет пакет конкурентно. Последовательно применяем правила и побочные эффекты
    # в пределах запроса для упорядочивания повторных вызовов и замены проектов обращений.
    async with (
        run.tool_lock,
        run.tracer.span("tool", step=step, name=name, arguments=arguments) as span,
    ):
        artifact = None
        message = None
        if run.repeated_calls[signature] >= limits.max_repeat_calls:
            run.repeated_calls[signature] += 1
            artifact = {
                "error": "repeat_limit",
                "detail": "identical call already made; use the previous result",
                "limit_exceeded": run.repeated_calls[signature] > limits.max_repeat_calls + 1,
            }
        if artifact is None:
            artifact = await _grounding_rejection(run, request)
        if artifact is None:
            run.repeated_calls[signature] += 1
            try:
                async with asyncio.timeout(limits.tool_timeout_s):
                    message = await execute(request)
                artifact = message.artifact
            except ToolInvocationError as error:
                artifact = {"error": "invalid_arguments", "detail": str(error)}
            except TimeoutError:
                artifact = {"error": "timeout", "detail": "tool timed out"}
            except DomainFailure as error:
                artifact = {"error": error.kind.value, "detail": str(error)}

        error = artifact.get("error")
        ok = error is None
        sources = artifact.get("sources", [])
        filtered = artifact.get("filtered", [])
        span.update(
            ok=ok,
            error=error,
            detail=artifact.get("detail"),
            result=artifact.get("result")
            if name != "search_knowledge"
            else {
                "sources": [brief_source(source) for source in sources],
                "filtered": [brief_source(source) for source in filtered],
            },
        )
        if not ok:
            span["rejected"] = True
        if message is None:
            message = ToolMessage(
                content=tool_content(artifact, limits.tool_result_max_chars),
                name=name,
                tool_call_id=call["id"],
                artifact=artifact,
                status="error",
            )
        elif not ok:
            message.status = "error"
        if ok:
            run.grounding.add(artifact.get("result"))
        run.add_sources(sources, filtered)
        run.emit(ChatEvent.TOOL, {"name": name, "ok": ok, "error": error})
        return message


async def _grounding_rejection(run: RequestContext, request: ToolCallRequest) -> ToolArtifact | None:
    name = request.tool_call["name"]
    findings = hal.check_call(request.tool, name, request.tool_call["args"], run.grounding)
    findings.sort(key=lambda finding: not finding.blocking)
    if findings:
        await run.tracer.record(
            "hallucination", {"tool": name, "findings": [finding.as_dict() for finding in findings]}
        )
        if findings[0].blocking:
            return {"error": findings[0].kind, "detail": findings[0].detail}
        if any(finding.kind == "fabricated_field" for finding in findings):
            return {"error": "invalid_arguments", "detail": "unexpected tool arguments"}
    return None


async def raise_limit(run: RequestContext, reason: str, step: int, tool_calls: int):
    await run.tracer.record("limit", {"reason": reason, "steps": step, "tool_calls": tool_calls})
    raise BudgetExceeded(reason)


def make_tool_node(tools: list[StructuredTool]) -> ToolNode:
    return ToolNode(tools, handle_tool_errors=False, awrap_tool_call=guard_tool_call)
