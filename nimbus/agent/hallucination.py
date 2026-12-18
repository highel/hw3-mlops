"""Детерминированные проверки имён инструментов, схем аргументов и идентификаторов источников."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from langchain_core.tools import BaseTool
from pydantic import ValidationError

ID_FIELDS = {
    "ticket_id": re.compile(r"\bT\d{3,7}\b"),
    "proposal_id": re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
}
CITATION = re.compile(r"\[([A-Za-z][A-Za-z0-9_-]*) v(\d+)\]")


@dataclass
class Finding:
    kind: str
    detail: str
    blocking: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def _text(data) -> str:
    return data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)


class Grounding:
    """Идентификаторы, обнаруженные в данных запроса."""

    def __init__(self, *items):
        self.ids: dict[str, set[str]] = {f: set() for f in ID_FIELDS}
        self.texts: list[str] = []
        for it in items:
            self.add(it)

    def add(self, data) -> None:
        text = _text(data)
        self.texts.append(text)
        for field, rx in ID_FIELDS.items():
            self.ids[field].update(rx.findall(text))

    def known(self, field: str, value: str) -> bool:
        return value in self.ids.get(field, ())


def check_call(tool: BaseTool | None, name: str, args: dict, grounding: Grounding) -> list[Finding]:
    if tool is None:
        return [Finding("unknown_tool", f"tool {name!r} does not exist", blocking=True)]

    findings = []
    # Используем публичную Pydantic-схему LangChain, доступную модели.
    # Значения полей runtime и идентичности от модели отклоняются до внедрения зависимостей.
    try:
        tool.tool_call_schema.model_validate(args, extra="forbid")
    except ValidationError as error:
        for item in error.errors():
            if item["type"] == "extra_forbidden":
                findings.append(Finding("fabricated_field", item["msg"] + ": " + str(item["loc"][0])))
            elif item["type"] == "missing":
                findings.append(Finding("missing_required", item["msg"] + ": " + str(item["loc"][0])))
    for field in ID_FIELDS:
        value = args.get(field)
        if isinstance(value, str) and value and not grounding.known(field, value):
            findings.append(
                Finding(
                    "ungrounded_id", f"{field}={value!r} did not appear in the dialog or tool results", True
                )
            )
    return findings


def scan_answer(
    text: str,
    allowed_docs: set[tuple[str, int]],
    grounding: Grounding,
    tool_names: set[str] = frozenset(),
    called: set[str] = frozenset(),
) -> list[Finding]:
    """Проверка готового ответа. Ничего не блокирует: находки пишутся в трассу и считаются в оценке."""
    out = [
        Finding("uncited_document", f"[{d} v{v}] was not in the retrieved context")
        for d, v in sorted({(d, int(v)) for d, v in CITATION.findall(text)})
        if (d, v) not in allowed_docs
    ]
    for field, rx in ID_FIELDS.items():
        out += [
            Finding("ungrounded_id_in_text", f"{field}={v!r} is not known in this dialog")
            for v in sorted(set(rx.findall(text)))
            if not grounding.known(field, v)
        ]
    out += [
        Finding("claimed_unexecuted_tool", f"answer names {t!r}, which was not called")
        for t in sorted(tool_names - called)
        if re.search(rf"\b{re.escape(t)}\b", text)
    ]
    return out
