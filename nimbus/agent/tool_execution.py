"""Завершение пакета ToolNode с учётом некорректных вызовов модели."""

from langchain_core.messages import ToolMessage
from langgraph.runtime import Runtime

from nimbus.agent.contracts import ChatEvent
from nimbus.agent.pipeline import PipelineState
from nimbus.agent.tool_policy import raise_limit
from nimbus.agent.tools import tool_content


async def complete_tools(state: PipelineState, runtime: Runtime):
    run = runtime.context
    # ToolNode выполняет AIMessage.tool_calls, а invalid_tool_calls содержат сведения о некорректных вызовах.
    rejected = []
    for call in state["plan"].invalid_tool_calls:
        name = call.get("name") or ""
        artifact = {"error": "invalid_arguments", "detail": "malformed tool arguments"}
        if name not in {tool.name for tool in run.services.tools}:
            artifact = {"error": "unknown_tool", "detail": f"tool {name!r} does not exist"}
            await run.tracer.record(
                "hallucination",
                {
                    "tool": name,
                    "findings": [{"kind": "unknown_tool", "detail": artifact["detail"], "blocking": True}],
                },
            )
        await run.tracer.record(
            "tool",
            {
                "step": state["step"],
                "name": name,
                "arguments": call.get("args"),
                "ok": False,
                "error": artifact["error"],
                "detail": artifact["detail"],
                "rejected": True,
            },
        )
        run.emit(ChatEvent.TOOL, {"name": name, "ok": False, "error": artifact["error"]})
        rejected.append(
            ToolMessage(
                content=tool_content(artifact, run.settings.runtime.tool_result_max_chars),
                name=name,
                tool_call_id=call["id"],
                artifact=artifact,
                status="error",
            )
        )
    if any(
        message.artifact.get("limit_exceeded")
        for message in [*state["messages"], *rejected]
        if isinstance(message, ToolMessage) and message.artifact
    ):
        await raise_limit(run, "max_repeat_calls", state["step"], sum(state["run_tool_call_count"].values()))
    return {"messages": rejected}
