"""Граф обработки запроса. Каждый узел соответствует операции прикладного сервиса."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated

from langchain.agents.middleware import ToolCallLimitMiddleware
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from openai import OpenAIError
from typing_extensions import TypedDict

from nimbus.agent.contracts import BudgetExceeded, RequestState

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext


class PlanRoute(StrEnum):
    PLAN = "plan"
    TOOLS = "execute_tools"
    FINAL = "generate"


class PipelineState(TypedDict, total=False):
    history: list[dict]
    facts: list[dict]
    docs: list[dict]
    messages: Annotated[list[BaseMessage], add_messages]
    needed: list[str]
    retry_tools: list[str]
    step: int
    nudged: bool
    plan: AIMessage
    route: PlanRoute
    raw_answer: str
    tool_results: list[dict]
    run_tool_call_count: dict[str, int]
    thread_tool_call_count: dict[str, int]


def build_pipeline(tool_node: ToolNode, limiter: ToolCallLimitMiddleware) -> CompiledStateGraph:
    from nimbus.agent.context import load_request, prepare_context, retrieve
    from nimbus.agent.generation import generate, verify_answer
    from nimbus.agent.planner import plan, prepare_planner
    from nimbus.agent.request_context import RequestContext
    from nimbus.agent.tool_execution import complete_tools
    from nimbus.agent.tool_policy import raise_limit

    async def limit_tool_calls(state: PipelineState, runtime: Runtime):
        plan = state["plan"]
        # Некорректные вызовы также расходуют бюджет запроса. Эти заглушки видит только ограничитель.
        calls = [
            *plan.tool_calls,
            *[
                {"name": call.get("name") or "", "args": {}, "id": call["id"], "type": "tool_call"}
                for call in plan.invalid_tool_calls
            ],
        ]
        message = plan.model_copy(update={"tool_calls": calls})
        try:
            return limiter.after_model({**state, "messages": [message]}, runtime) or {}
        except ToolCallLimitExceededError as error:
            await raise_limit(runtime.context, "max_tool_calls", state["step"], error.run_count)

    graph = StateGraph(PipelineState, context_schema=RequestContext)
    graph.add_node("load_request", load_request)
    graph.add_node("retrieve", retrieve)
    graph.add_node("prepare_context", prepare_context)
    graph.add_node("prepare_planner", prepare_planner)
    graph.add_node(PlanRoute.PLAN, plan)
    graph.add_node("limit_tool_calls", limit_tool_calls)
    graph.add_node(PlanRoute.TOOLS, tool_node)
    graph.add_node("complete_tools", complete_tools)
    graph.add_node(PlanRoute.FINAL, generate)
    graph.add_node("verify_answer", verify_answer)
    graph.add_edge(START, "load_request")
    graph.add_edge("load_request", "retrieve")
    graph.add_edge("retrieve", "prepare_context")
    graph.add_edge("prepare_context", "prepare_planner")
    graph.add_edge("prepare_planner", PlanRoute.PLAN)
    graph.add_conditional_edges(
        PlanRoute.PLAN,
        lambda state: state["route"],
        {
            PlanRoute.PLAN: PlanRoute.PLAN,
            PlanRoute.TOOLS: "limit_tool_calls",
            PlanRoute.FINAL: PlanRoute.FINAL,
        },
    )
    graph.add_edge("limit_tool_calls", PlanRoute.TOOLS)
    graph.add_edge(PlanRoute.TOOLS, "complete_tools")
    graph.add_edge("complete_tools", PlanRoute.PLAN)
    graph.add_edge(PlanRoute.FINAL, "verify_answer")
    graph.add_edge("verify_answer", END)
    return graph.compile()


async def stream_request(workflow: CompiledStateGraph, context: RequestContext):
    rt = context.settings.runtime
    try:
        async with asyncio.timeout(rt.max_duration_s):
            async with aclosing(
                workflow.astream(
                    {},
                    context=context,
                    stream_mode="custom",
                    config={"recursion_limit": 4 * rt.max_steps + 12},
                )
            ) as events:
                async for event in events:
                    yield event
        context.result.state = RequestState.COMPLETED
    except TimeoutError:
        context.result.state, context.result.reason = (
            RequestState.TIMEOUT,
            f"request exceeded {rt.max_duration_s}s",
        )
    except BudgetExceeded as e:
        context.result.state, context.result.reason = RequestState.LIMIT_EXCEEDED, e.reason
    except OpenAIError as e:
        context.result.state, context.result.reason = RequestState.FAILED, f"llm_error: {e}"[:300]
    except asyncio.CancelledError:
        context.result.state, context.result.reason = RequestState.CANCELLED, "client disconnected"
        raise
    except Exception as e:  # noqa: BLE001
        context.result.state, context.result.reason = RequestState.FAILED, f"{type(e).__name__}: {e}"[:300]


def graph_diagram() -> str:
    from nimbus.agent.tool_policy import make_tool_node
    from nimbus.agent.tools import build_tools
    from nimbus.config import get_config, load_service_state
    from nimbus.settings import AgentSettings

    tools = build_tools([service["service_id"] for service in load_service_state()["services"]])
    settings = AgentSettings.from_hydra(get_config())
    limiter = ToolCallLimitMiddleware(run_limit=settings.runtime.max_tool_calls, exit_behavior="error")
    return build_pipeline(make_tool_node(tools), limiter).get_graph().draw_mermaid()
