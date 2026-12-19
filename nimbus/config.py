"""Конфигурация: Hydra (conf/) + переменные окружения (.env) + версия сборки.

Hydra здесь используется через Compose API, без декоратора @hydra.main, потому что
конфиг нужен и HTTP-сервисам, и CLI-командам. Пресет выбирается переменной CONFIG.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from hydra import compose, initialize_config_dir
from omegaconf import DictConfig, OmegaConf

from nimbus.settings import AgentSettings

ROOT = Path(os.environ.get("NIMBUS_ROOT", Path(__file__).resolve().parent.parent))
CONF_DIR = ROOT / "conf"


def load_config(preset: str | None = None, overrides: list[str] | None = None) -> DictConfig:
    preset = preset or os.environ.get("CONFIG", "baseline")
    # NIMBUS_OVERRIDES — дополнительные Hydra-переопределения через пробел (для тестовых стендов).
    env_ovr = os.environ.get("NIMBUS_OVERRIDES", "").split()
    ovr = [f"preset={preset}", *env_ovr, *(overrides or [])]
    with initialize_config_dir(config_dir=str(CONF_DIR), version_base="1.3"):
        cfg = compose(config_name="config", overrides=ovr)
    OmegaConf.resolve(cfg)
    return cfg


@lru_cache(maxsize=4)
def get_config(preset: str | None = None) -> DictConfig:
    return load_config(preset)


@lru_cache(maxsize=4)
def _prompts(directory: Path) -> dict[str, str]:
    return {path.stem: path.read_bytes().decode("utf-8") for path in directory.glob("*.md")}


def read_prompt(cfg: DictConfig | AgentSettings, name: str) -> str:
    return _prompts(ROOT / cfg.app.prompts_dir)[name]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def git_sha() -> str:
    if os.environ.get("GIT_SHA"):
        return os.environ["GIT_SHA"]
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        return out.stdout.strip() or "nogit"
    except Exception:
        return "nogit"


def config_version(cfg: DictConfig) -> dict:
    """Отпечаток всего, что влияет на поведение: код, конфиг, подсказки, схемы инструментов, корпус."""
    from nimbus.agent.tools import tool_schemas_fingerprint

    public_cfg = OmegaConf.to_container(cfg, resolve=True)
    # ключи и адреса не входят в отпечаток поведения
    public_cfg["model"].pop("base_url", None)
    public_cfg["model"]["embeddings"].pop("base_url", None)
    prompts = b"".join(sorted(text.encode() for text in _prompts(ROOT / cfg.app.prompts_dir).values()))
    corpus = (ROOT / cfg.data.knowledge_path).read_bytes()
    service_ids = [item["service_id"] for item in load_service_state(cfg)["services"]]
    parts = {
        "code": git_sha(),
        "dependencies": _sha((ROOT / "uv.lock").read_bytes()),
        "preset": cfg.preset_name,
        "config": _sha(json.dumps(public_cfg, sort_keys=True, ensure_ascii=False).encode()),
        "prompts": _sha(prompts),
        "tools": f"{cfg.app.tools_version}:{tool_schemas_fingerprint(service_ids)}",
        "corpus": _sha(corpus),
        "service_state": _sha((ROOT / cfg.data.service_state_path).read_bytes()),
        "cases_dev": _sha((ROOT / cfg.data.cases_dev_path).read_bytes()),
        "cases_eval": _sha((ROOT / cfg.data.cases_eval_path).read_bytes()),
        "model": cfg.model.name.rsplit("/", 1)[-1],
        "embeddings": cfg.model.embeddings.name,
    }
    parts["id"] = f"{parts['preset']}-{_sha(json.dumps(parts, sort_keys=True).encode())}"
    return parts


@dataclass(frozen=True)
class Identity:
    """Доверенный контекст: определяется ТОЛЬКО по bearer-токену, никогда по аргументам модели."""

    user_id: str
    login: str
    org_id: str
    role: str = "user"


def load_service_state(cfg: DictConfig | None = None) -> dict:
    cfg = cfg or get_config()
    raw = json.loads((ROOT / cfg.data.service_state_path).read_text(encoding="utf-8"))
    if "identities" not in raw:
        return raw
    # Преобразуем имена полей контракта курса во внутренние термины предметной области.
    users = [
        {
            **u,
            "login": u["user_id"],
            "display_name": u["user_id"],
            "org_id": u["tenant_id"],
            "token_env": f"NIMBUS_TOKEN_{u['user_id'].upper()}",
        }
        for u in raw["identities"]
    ]
    organizations = [{**a, "org_id": a["tenant_id"]} for a in raw["accounts"]]
    services = [
        {"service_id": sid, "name": sid} for sid in sorted({s["service_id"] for s in raw["service_statuses"]})
    ]
    statuses = [{**s, "message": s["description"]} for s in raw["service_statuses"]]
    tickets = [{**t, "org_id": t["tenant_id"]} for t in raw["tickets"]]
    return {
        "users": users,
        "organizations": organizations,
        "services": services,
        "service_status": statuses,
        "tickets": tickets,
    }


@lru_cache(maxsize=1)
def token_map() -> dict[str, Identity]:
    """Токен -> пользователь. Токены генерирует `make env` в .env (NIMBUS_TOKEN_<LOGIN>)."""
    state = load_service_state()
    result = {}
    for u in state["users"]:
        tok = os.environ.get(u["token_env"])
        if tok:
            result[tok] = Identity(user_id=u["user_id"], login=u["login"], org_id=u["org_id"], role=u["role"])
    return result


def token_for(login: str) -> str:
    state = load_service_state()
    for u in state["users"]:
        if u["login"] == login:
            tok = os.environ.get(u["token_env"])
            if not tok:
                raise SystemExit(f"{u['token_env']} не задан. Выполните `make env`.")
            return tok
    raise SystemExit(f"Неизвестный пользователь {login!r}")


def secret_values() -> list[str]:
    """Все значения, которые нельзя писать в трассы и журналы."""
    names = [k for k in os.environ if k.startswith("NIMBUS_TOKEN_")]
    names += ["LLM_API_KEY", "EMBED_API_KEY", "NIMBUS_ADMIN_SECRET", "POSTGRES_PASSWORD"]
    return [v for k in names if (v := os.environ.get(k)) and len(v) >= 6]
