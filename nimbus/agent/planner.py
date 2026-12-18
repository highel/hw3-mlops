"""Планирование с LangChain, проверка и выполнение инструментов в рамках прикладных лимитов."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

from langchain_core.messages import SystemMessage, ToolMessage
from langgraph.runtime import Runtime
from openai import OpenAIError

from nimbus.agent.contracts import NeedsResponse, ToolNeed
from nimbus.agent.pipeline import PipelineState, PlanRoute
from nimbus.agent.tool_policy import raise_limit
from nimbus.config import read_prompt

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext


async def prepare_planner(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    cfg = run.settings
    needed = await _needs(run) if cfg.runtime.needs_check else []
    return {
        "needed": needed,
        "step": 0,
        "nudged": False,
        "retry_tools": [],
    }


async def plan(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    rt = run.settings.runtime
    messages = list(state["messages"])
    step = state["step"] + 1
    if step > rt.max_steps:
        await raise_limit(run, "max_steps", state["step"], sum(state.get("run_tool_call_count", {}).values()))
    tools = run.services.tools
    retry_tools = state["retry_tools"]
    tool_choice = "auto"
    if retry_tools:
        tools = [tool for tool in tools if tool.name in retry_tools]
        tool_choice = retry_tools[0] if len(retry_tools) == 1 else "required"
    async with run.tracer.span("plan", step=step) as sp:
        plan = await run.services.llm.bind_tools(tools, tool_choice=tool_choice).ainvoke(
            messages, max_tokens=run.settings.model.planner_max_tokens
        )
        calls = [*plan.tool_calls, *plan.invalid_tool_calls]
        for call in calls:
            if not call.get("id"):
                call["id"] = f"call_{uuid.uuid4().hex[:8]}"
        sp["tool_calls"] = [
            {
                "name": call.get("name") or "",
                "arguments": json.dumps(call["args"], ensure_ascii=False)
                if isinstance(call.get("args"), dict)
                else call.get("args") or "",
            }
            for call in calls
        ]
        sp["usage"] = run.account_usage(plan.usage_metadata)
    if calls:
        return {"plan": plan, "messages": [plan], "step": step, "route": PlanRoute.TOOLS, "retry_tools": []}
    called = {message.name for message in messages if isinstance(message, ToolMessage)}
    missing = [t for t in state["needed"] if t not in called]
    if missing and not state["nudged"]:
        await run.tracer.record("needs_check", {"needed": state["needed"], "missing": missing})
        nudge = SystemMessage(
            content=(
                "Для ответа не хватает актуальных данных. Вызови инструменты: "
                + ", ".join(missing)
                + ". Не отвечай пользователю на этом шаге."
            )
        )
        return {
            "messages": [nudge],
            "step": step,
            "nudged": True,
            "retry_tools": missing,
            "route": PlanRoute.PLAN,
        }
    return {"step": step, "route": PlanRoute.FINAL, "retry_tools": []}


async def _needs(run: RequestContext) -> list[str]:
    """Какие инструменты нужны по смыслу вопроса (структурированный вывод модели)."""
    mapping = {
        ToolNeed.ACCOUNT: "get_account",
        ToolNeed.STATUS: "get_service_status",
        ToolNeed.TICKET: "get_ticket",
        ToolNeed.PROPOSAL: "create_ticket",
    }
    prompt = read_prompt(run.settings, "needs")
    if run.pending:
        prompt += "\nВ диалоге есть неподтверждённый проект обращения. При просьбе изменить или дополнить его выбери proposal."
    async with run.tracer.span("needs") as sp:
        try:
            result = await run.services.llm.with_structured_output(
                NeedsResponse, method="json_schema", include_raw=True
            ).ainvoke(
                [{"role": "system", "content": prompt}, {"role": "user", "content": run.message}],
                temperature=0,
                max_tokens=80,
            )
            run.account_usage(result["raw"].usage_metadata)
            response = result["parsed"]
            if result["parsing_error"] or response is None:
                raise ValueError("invalid structured model response")
        except (OpenAIError, ValueError, AttributeError) as e:
            sp["error"] = type(e).__name__
            return []  # проверка вспомогательная: при сбое работаем как раньше
        tools = [mapping[need] for need in response.needs]
        sp["needs"] = tools
        return tools
