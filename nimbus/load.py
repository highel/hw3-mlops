"""Нагрузочный прогон (python-fire).

    python -m nimbus.load run --concurrency 4

Бьёт по запущенному агенту (AGENT_URL). Сначала прогрев (warmup запросов последовательно,
не учитываются), затем requests измеряемых запросов, не более concurrency одновременно.
Каждый запрос — новый диалог, пользователи и вопросы берутся по кругу из conf/evaluation.load.
Сохраняются замеры по каждому запросу и сводка (медианы TTFT и полной длительности, доля ошибок).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path

import fire
import httpx

from nimbus import sse
from nimbus.agent.contracts import RequestState
from nimbus.config import load_config, token_for
from nimbus.eval.report import median_or_none


class Load:
    def run(
        self,
        concurrency: int = 1,
        config: str | None = None,
        requests: int | None = None,
        warmup: int | None = None,
        url: str | None = None,
        out: str = "results",
    ):
        cfg = load_config(config)
        lc = cfg.evaluation.load
        n = int(requests or lc.requests)
        w = int(lc.warmup if warmup is None else warmup)
        url = url or os.environ.get("AGENT_URL", "http://127.0.0.1:8000")
        mix = [tuple(m) for m in lc.messages]
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        health = httpx.get(url + "/health", timeout=10).json()
        if health.get("preset") != cfg.preset_name:
            print(f"[load] ВНИМАНИЕ: агент запущен с {health.get('preset')}, запрошено {cfg.preset_name}")

        async def one(i: int, phase: str, client):
            user, msg = mix[i % len(mix)]
            r = await sse.chat(client, url, token_for(user), f"load-{ts}-{phase}-{i}", msg)
            return {
                "i": i,
                "phase": phase,
                "user": user,
                "message": msg,
                "request_id": r["request_id"],
                "state": r["state"],
                "http_status": r["http_status"],
                "ttft_ms": r["ttft_ms"],
                "total_ms": r["total_ms"],
                "error": r["state"] != RequestState.COMPLETED,
                "reason": r["reason"],
            }

        async def main():
            async with httpx.AsyncClient(timeout=600) as client:
                for i in range(w):
                    await one(i, "warmup", client)
                sem = asyncio.Semaphore(concurrency)

                async def guarded(i):
                    async with sem:
                        return await one(i, "measure", client)

                t = time.monotonic()
                rows = await asyncio.gather(*(guarded(i) for i in range(n)))
                return rows, int((time.monotonic() - t) * 1000)

        rows, wall = asyncio.run(main())
        Path(out).mkdir(exist_ok=True)
        base = Path(out) / f"load-{cfg.preset_name}-c{concurrency}-{ts}"
        with open(f"{base}.jsonl", "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        ok = [r for r in rows if not r["error"]]
        summary = {
            "preset": health.get("preset"),
            "config_version": health.get("config_version"),
            "concurrency": concurrency,
            "requests": n,
            "warmup": w,
            "wall_ms": wall,
            "median_ttft_ms": median_or_none([r["ttft_ms"] for r in ok if r["ttft_ms"] is not None]),
            "median_total_ms": median_or_none([r["total_ms"] for r in rows]),
            "error_rate": round(sum(r["error"] for r in rows) / n, 3),
            "no_text": sum(1 for r in rows if r["ttft_ms"] is None),
            "states": {s: sum(1 for r in rows if r["state"] == s) for s in {r["state"] for r in rows}},
        }
        Path(f"{base}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return f"{base}.jsonl"


if __name__ == "__main__":
    fire.Fire(Load)
