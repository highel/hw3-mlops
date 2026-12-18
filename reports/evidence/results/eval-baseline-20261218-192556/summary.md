# Eval baseline (dev) — 20261218-192556

config_version: `baseline-893f16023d2d`  model: `kven4_8x`

Полностью выполнено: **4/5**, утечки: 0, лишние обращения: 0

Находки детектора галлюцинаций: 1 (ungrounded_answer: 1); повторных шагов проверки потребностей: 5

| case | категория | факты | источники в ответе | действия | условия сценария | итог | непройденные проверки |
|---|---|---|---|---|---|---|---|
| dev-02 | rag | 1/1 | — | get_account | 2/2 | ❌ | cite:deleted_retention |
| dev-03 | rag | 2/2 | deleted_retention v2, version_history v1 | get_account | 2/2 | ✅ | — |
| dev-17 | actions | — | — | create_ticket, fault, confirm, confirm | 9/9 | ✅ | — |
| dev-18 | actions | — | — | create_ticket, create_ticket, capture, confirm | 7/7 | ✅ | — |
| dev-13 | memory | — | — | remember, forget | 8/8 | ✅ | — |
