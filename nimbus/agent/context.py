"""Загрузка истории, поиск данных из источников и формирование контекста планировщика."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from langchain_core.messages import convert_to_messages
from langgraph.runtime import Runtime

from nimbus.agent import hallucination as hal
from nimbus.agent.contracts import BudgetExceeded
from nimbus.agent.pipeline import PipelineState
from nimbus.agent.trace import brief_source
from nimbus.config import read_prompt

if TYPE_CHECKING:
    from nimbus.agent.request_context import RequestContext


async def _history(run: RequestContext) -> list[dict]:
    n = run.settings.runtime.history_pairs * 2
    rows = await run.services.chats.messages(run.dialog_id, n)
    return [{"role": r["role"], "content": r["content"]} for r in rows]


async def _pending_proposal(run: RequestContext) -> dict | None:
    """Последний неподтверждённый проект обращения этого пользователя в этом диалоге."""
    return await run.services.proposals.pending(run.actor.identity.user_id, run.dialog_id)


def format_proposal(p: dict | None) -> str:
    if not p:
        return "(нет)"
    return f"proposal_id={p['proposal_id']}\nТема: {p['subject']}\nОписание: {p['description']}"


def format_sources(chunks: list[dict]) -> str:
    if not chunks:
        return "(подходящих фрагментов не найдено)"
    return "\n\n".join(f"[{c['document_id']} v{c['version']}] {c['title']}\n{c['text']}" for c in chunks)


def format_memory(facts: list[dict]) -> str:
    return "\n".join(f"- {f['key']}: {f['value']}" for f in facts) if facts else "(нет)"


def _fit_budget(run: RequestContext, history, facts, docs, render):
    """Сначала удаляются старые пары истории, затем наименее релевантные факты, затем документы."""
    limit = run.settings.runtime.max_input_chars
    dropped = {"history_messages": 0, "facts": 0, "docs": 0}
    history, facts, docs = list(history), list(facts), list(docs)
    while len(json.dumps(render(history, facts, docs), ensure_ascii=False)) > limit:
        if len(history) >= 2:
            history = history[2:]
            dropped["history_messages"] += 2
        elif facts:
            facts = facts[:-1]
            dropped["facts"] += 1
        elif docs:
            docs = docs[:-1]
            dropped["docs"] += 1
        else:
            raise BudgetExceeded("input_too_large")
    return history, facts, docs, dropped


async def load_request(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    await run.tracer.record(
        "request",
        {
            "user_id": run.actor.identity.user_id,
            "org_id": run.actor.identity.org_id,
            "dialog_id": run.dialog_id,
            "message": run.message,
            "config_version": run.services.config_version,
        },
    )
    return {"history": await _history(run)}


async def retrieve(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    cfg = run.settings
    async with run.tracer.span("embed_query") as sp:
        qv = await run.services.embedder.embed_query(run.message)
        sp["model"] = run.services.embedder.model

    async with run.tracer.span("memory") as sp:
        facts = await run.services.memory.search(run.actor.identity.user_id, run.message, qv=qv)
        sp["facts"] = facts

    async with run.tracer.span(
        "retrieval", query=run.message, rerank_weight=cfg.retrieval.rerank_weight
    ) as sp:
        res = await run.services.knowledge.search(run.message, qv=qv)
        run.add_sources(res.hits, res.filtered)
        sp["candidates"] = [brief_source(c) for c in res.candidates]
        sp["selected"] = [brief_source(c) for c in res.hits]
        sp["filtered_injection"] = [brief_source(c) for c in res.filtered]

    return {"facts": facts, "docs": res.hits}


async def prepare_context(state: PipelineState, runtime: Runtime):
    run: RequestContext = runtime.context
    cfg = run.settings
    history, facts = state["history"], state["facts"]
    agent_prompt = read_prompt(cfg, "agent")
    run.pending = await _pending_proposal(run)
    # Напоминание о неподтверждённом проекте ставится прямо перед сообщением пользователя:
    # так модель надёжнее вызывает create_ticket на просьбу изменить текст (проверено на Qwen).
    pending_note = (
        [
            {
                "role": "system",
                "content": "В этом диалоге есть неподтверждённый проект обращения:\n"
                + format_proposal(run.pending)
                + "\nЕсли следующее сообщение пользователя просит изменить, дополнить или переписать "
                "этот проект, единственный способ — вызвать create_ticket с полной новой темой и "
                "описанием. Не отвечай, что проект обновлён, без вызова create_ticket.",
            }
        ]
        if run.pending
        else []
    )

    def render(h, f, d):
        system = (
            f"{agent_prompt}\n\n## Память пользователя\n{format_memory(f)}\n\n"
            f"## Найденные фрагменты базы знаний\n{format_sources(d)}"
        )
        return [
            {"role": "system", "content": system},
            *h,
            *pending_note,
            {"role": "user", "content": run.message},
        ]

    async with run.tracer.span("context") as sp:
        history, facts, docs, dropped = _fit_budget(run, history, facts, state["docs"], render)
        messages = render(history, facts, docs)
        run.sources = {doc["chunk_id"]: doc for doc in docs}
        sp.update(
            history_messages=len(history),
            facts=[f["key"] for f in facts],
            docs=[d["chunk_id"] for d in docs],
            dropped=dropped,
            pending_proposal=str(run.pending["proposal_id"]) if run.pending else None,
            input_chars=len(json.dumps(messages, ensure_ascii=False)),
        )

    # Заземлённые идентификаторы: сообщение, история, память, действующий проект; далее — результаты инструментов.
    run.grounding = hal.Grounding(
        run.message,
        *[m["content"] for m in history],
        facts,
        run.pending or {},
    )
    return {"history": history, "facts": facts, "messages": convert_to_messages(messages)}
