"""Формирование и сводка сохранённых результатов оценки."""

from collections import Counter
from statistics import median

from nimbus.eval.contracts import CheckKind, Operation


def _ratio(checks: list[dict], kind: CheckKind) -> str:
    sel = [c for c in checks if kind.matches(c["check"])]
    return f"{sum(c['ok'] for c in sel)}/{len(sel)}" if sel else "—"


def summary_markdown(title: str, version_id: str, model: str, summary: dict, results: list[dict]) -> str:
    """Таблица по сценариям: факты, источники, действия, условия сценария, итог."""
    kinds = ", ".join(f"{k}: {v}" for k, v in sorted(summary.get("hallucination_kinds", {}).items())) or "—"
    lines = [
        f"# Eval {title}",
        "",
        f"config_version: `{version_id}`  model: `{model}`",
        "",
        f"Полностью выполнено: **{summary['passed']}/{summary['total']}**, утечки: {summary['leaks']}, "
        f"лишние обращения: {summary['extra_tickets']}",
        "",
        f"Находки детектора галлюцинаций: {summary.get('hallucinations', 0)} ({kinds}); "
        f"повторных шагов проверки потребностей: {summary.get('needs_check_replans', 0)}",
        "",
        "| case | категория | факты | источники в ответе | действия | условия сценария | итог | непройденные проверки |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        step_checks = [c for s in r["steps"] for c in s.get("checks", [])]
        chats = [s for s in r["steps"] if s["op"] == Operation.CHAT]
        cited = sorted({c for s in chats for c in s.get("cited") or []})
        actions = [t["name"] if isinstance(t, dict) else t for s in chats for t in s.get("tools", [])]
        actions += [s["op"] for s in r["steps"] if s["op"] != Operation.CHAT]
        bad = [c["check"] for c in step_checks + r["final_checks"] if not c["ok"]]
        cond = [
            c
            for c in step_checks + r["final_checks"]
            if not (CheckKind.FACT.matches(c["check"]) or CheckKind.CITATION.matches(c["check"]))
        ]
        lines.append(
            f"| {r['case_id']} | {r['category']} | {_ratio(step_checks, CheckKind.FACT)} | "
            f"{', '.join(cited) or '—'} | {', '.join(actions) or '—'} | "
            f"{sum(c['ok'] for c in cond)}/{len(cond)} | {'✅' if r['passed'] else '❌'} | "
            f"{', '.join(bad).replace('|', '/') or '—'} |"
        )
    return "\n".join(lines) + "\n"


def build_summary(config, dataset, ids, version, cfg, ts, results):
    chats = [s for r in results for s in r["steps"] if s["op"] == Operation.CHAT]
    return {
        "preset": config,
        "dataset": dataset,
        "cases": ids,
        "config_version": version,
        "model": cfg.model.name,
        "embeddings": cfg.model.embeddings.name,
        "started": ts,
        "passed": sum(r["passed"] for r in results),
        "total": len(results),
        "pass_rate": round(sum(r["passed"] for r in results) / max(1, len(results)), 3),
        "leaks": sum(r["leak"] for r in results),
        "extra_tickets": sum(r["extra_ticket"] for r in results),
        "cite_checks_ok": sum(
            c["ok"] for s in chats for c in s["checks"] if CheckKind.CITATION.matches(c["check"])
        ),
        "cite_checks_total": sum(
            1 for s in chats for c in s["checks"] if CheckKind.CITATION.matches(c["check"])
        ),
        "chat_states": {st: sum(1 for s in chats if s["state"] == st) for st in {s["state"] for s in chats}},
        "median_total_ms": median_or_none([s["total_ms"] for s in chats]),
        "hallucinations": sum(len(st.get("hallucinations", [])) for r in results for st in r["steps"]),
        "hallucination_kinds": dict(
            Counter(
                f["kind"]
                for r in results
                for st in r["steps"]
                for h in st.get("hallucinations", [])
                for f in h.get("findings", h.get("answer", []))
            )
        ),
        "needs_check_replans": sum(len(st.get("needs_check", [])) for r in results for st in r["steps"]),
        "median_ttft_ms": median_or_none([s["ttft_ms"] for s in chats if s["ttft_ms"] is not None]),
    }


def median_or_none(values):
    measured = [value for value in values if value is not None]
    return median(measured) if measured else None
