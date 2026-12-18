"""Команды Fire для воспроизводимого сравнения baseline и candidate."""

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path

import fire

from nimbus.config import ROOT, config_version, load_config
from nimbus.eval.contracts import Dataset
from nimbus.eval.report import build_summary, summary_markdown
from nimbus.eval.runner import run_case
from nimbus.eval.scenarios import read_cases
from nimbus.seed import Seed
from nimbus.stack import LocalStack, ensure_database


def run(
    config: str = "baseline",
    dataset: str | None = None,
    cases: str | None = None,
    out: str = "results",
    db: str = "nimbus_eval",
) -> str:
    """Оценить выбранный пресет на заданных официальных сценариях."""
    cfg = load_config(config)
    split = Dataset(dataset or cfg.evaluation.dataset)
    path = cfg.data.cases_eval_path if split == Dataset.EVAL else cfg.data.cases_dev_path
    available = read_cases(ROOT / path)
    if cases in (None, ""):
        ids = list(cfg.evaluation.cases) if split == Dataset.EVAL else list(available)
    elif cases == "all":
        ids = list(available)
    else:
        ids = [c.strip() for c in cases.split(",")] if isinstance(cases, str) else list(cases)
    unknown = set(ids) - available.keys()
    if unknown:
        raise ValueError(f"Unknown scenarios: {', '.join(sorted(unknown))}")

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = Path(out) / f"eval-{config}-{timestamp}"
    outdir.mkdir(parents=True, exist_ok=True)
    main_url = os.environ["DATABASE_URL"]
    db_url = ensure_database(main_url, db)
    env = {"CONFIG": config, "QDRANT_PREFIX": "eval"}
    os.environ.update(env)
    os.environ["DATABASE_URL"] = db_url
    try:
        seeded = Seed().all()
    finally:
        os.environ["DATABASE_URL"] = main_url
    version = config_version(cfg)
    print(
        f"[eval] {config} {split} {len(ids)} cases, config_version={version['id']}, index={seeded['corpus']}"
    )
    stack = LocalStack(db_url, env=env, log_dir=str(outdir)).start()
    results = []
    try:
        with (outdir / "cases.jsonl").open("w", encoding="utf-8") as file:
            for case_id in ids:
                result = asyncio.run(
                    run_case(
                        stack,
                        db_url,
                        available[case_id],
                        f"{config}-{timestamp}",
                        seeded["corpus"]["embedding_model"],
                        cfg,
                    )
                )
                results.append(result)
                file.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
                file.flush()
                failed = [
                    check["check"] for step in result["steps"] for check in step["checks"] if not check["ok"]
                ]
                failed.extend(check["check"] for check in result["final_checks"] if not check["ok"])
                verdict = "PASS" if result["passed"] else "FAIL"
                print(f"[eval] {case_id:8s} {verdict} {result['duration_ms']/1000:6.1f}s {failed or ''}")
    finally:
        stack.stop()

    summary = build_summary(config, split, ids, version, cfg, timestamp, results)
    (outdir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    (outdir / "summary.md").write_text(
        summary_markdown(f"{config} ({split}) — {timestamp}", version["id"], cfg.model.name, summary, results)
    )
    print(f"[eval] {summary['passed']}/{summary['total']} passed -> {outdir}")
    return str(outdir)


def main():
    fire.Fire({"run": run})
