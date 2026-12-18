"""Создаёт .env из .env.example, подставляя случайные значения вместо __generated__.

Существующий .env не перезаписывается (секреты и токены пользователей сохраняются).
"""

import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
env, example = root / ".env", root / ".env.example"
if env.exists():
    print(".env уже существует — оставляю как есть")
    sys.exit(0)
lines = []
for line in example.read_text(encoding="utf-8").splitlines():
    if line.endswith("=__generated__"):
        line = line.replace("__generated__", secrets.token_urlsafe(24))
    lines.append(line)
env.write_text("\n".join(lines) + "\n", encoding="utf-8")
env.chmod(0o600)
print("создан .env: задайте LLM_BASE_URL / LLM_API_KEY при необходимости")
