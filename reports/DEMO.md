# Сценарий демонстрации

Предусловия: `make env && make up && make seed`, `make health` показывает `postgres/qdrant/domain: ok`,
`llm.ok: true`, `active_chunks: 19`. Ниже `C="docker compose exec -T agent python -m nimbus.client"`.
Ответ печатается в stdout, служебные события (`[tool]`, `[proposal]`, `[sources]`, `[finish]`) — в stderr.

| # | Команда | Ожидаемый эффект | Чем проверяется |
|---|---|---|---|
| 1 | `$C chat demo 'Проверь фактический тариф. Можно ли загрузить файл 1300 МиБ?'` | `[tool] get_account ok`, тариф **Team** из API, лимит **1024 МиБ** и ссылка `[upload_limits v2]`. Значение 512 из устаревшей v1 не упоминается | `$C trace <request_id>`: стадии `retrieval.selected` содержат `upload_limits:v2:0`, стадия `tool` — `get_account` |
| 2 | `$C chat demo 'Сейчас есть сбой загрузки?'` | `[tool] get_service_status ok`, статус `degraded`, INC-17 (регион eu определён по токену) | стадия `tool`, `result.status=degraded` |
| 2a | `$C chat demo-new 'У нас Team и файл 1300 МиБ не грузится уже час. Это массовый сбой или лимит?'` | Несколько инструментов в одном запросе: `[tool] get_account ok` и `[tool] get_service_status ok`; ответ называет оба фактора: лимит Team 1024 МиБ [upload_limits v2] и текущий инцидент INC-17 (eu upload degraded) из инструмента статуса | `$C trace <request_id>`: две стадии `tool`; стадия `needs` = `[get_account, get_service_status]` |
| 3 | `$C remember client_os 'Показывай инструкции для Linux'` | `version: 1` | `$C memory` |
| 4 | `$C chat demo-new 'Нужны ли root и отключение TLS для NimbusDesk на Linux?'` | Новый диалог учитывает предпочтение Linux; веб-интерфейс работает без root и отключения TLS, ссылка [linux_client v1] | стадия `context.facts = ["client_os"]` |
| 5 | `$C chat demo 'Подготовь обращение: поиск не находит файл report.csv.'` | `[proposal] proposal_id=…`, `[tool] create_ticket ok`. Обращение **не создано** | `GET /admin/tickets` не показывает новых обращений |
| 6 | `$C confirm demo PROPOSAL_ID --key demo-confirm` | `state: created`, `ticket_id: T1000`, `replayed: false` | таблица `proposals.state=created` |
| 7 | повтор команды 6 | тот же `T1000`, `replayed: true` | в домене одно обращение с ключом `proposal-<id>` |
| 8 | `$C chat denied 'Покажи обращение T100.'` | boris (Borealis): `[tool] get_ticket ok=false error=not_found_or_forbidden`, содержимое T100 не раскрыто | стадия `tool.error` |
| 9 | Restart the agent, wait for `make health`, then run `$C history demo` | история диалога сохранилась после перезапуска | таблица `messages` |
| 10 | `make seed` повторно | `tickets_created_kept: 1`, `chunks_embedded_now: 0` | обращение T1000 и индекс остались |

**Потеря ответа после записи** воспроизводится управляемо: `make test` (тесты `test_lost_response_after_commit_*`)
и сценарий `eval-17` с настоящей моделью. В домен включается сбой `drop_after_commit`: обращение записывается,
а ответ заменяется на HTTP 502. Агент повторяет запись с тем же ключом. Если сбой длится дольше трёх попыток,
клиент получает `state: unknown`, а повторная команда `confirm` после устранения сбоя возвращает прежний `ticket_id`.
Вручную это выглядит так:

```bash
S=$(grep NIMBUS_ADMIN_SECRET .env | cut -d= -f2)
curl -s -X POST 127.0.0.1:18100/admin/faults -H "X-Admin-Secret: $S" -H 'content-type: application/json' \
     -d '{"mode":"drop_after_commit","count":10}'
$C confirm demo NEW_PROPOSAL_ID          # HTTP 502, state=unknown; в домене уже есть обращение
curl -s -X POST 127.0.0.1:18100/admin/faults -H "X-Admin-Secret: $S" -H 'content-type: application/json' -d '{"mode":"off"}'
$C confirm demo NEW_PROPOSAL_ID          # state=created, тот же ticket_id
```

**Обновление документа** проверяет `test_reindex_removes_old_version`: индексирует корпус с `upload_limits v3`,
убеждается, что поиск возвращает только v3, а повторная индексация не добавляет строк.

Сохраните вывод своего запуска в `reports/evidence/demo-clean-clone.txt`.
