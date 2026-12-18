# NimbusDesk — ДЗ 3 по MLOps

Агент поддержки с RAG, памятью между диалогами, вызовом инструментов и потоковыми ответами через SSE. Обращения создаются в отдельном HTTP-сервисе NimbusDesk после подтверждения пользователем.

[Условие задания](https://raw.githubusercontent.com/aesedeu/mlops-course/2026/hw/03_realtime_chat_rag/ASSIGNMENT.md) · [Исходные данные](https://github.com/KissOfTheVoid/mlops-hw-3-base)

## Запуск

Нужны Docker Compose v2, Make и Python 3 на хосте.

```bash
make env
# Укажите LLM_API_KEY в файле .env.
make up
make seed
make health
```

Для домашнего задания настроен Qwen4 (`kven4_8x`) через OpenAI-совместимый API `https://tre.io/homework/v1`. Скопируйте значения `LLM_*` из комментария к сдаче в соответствующие строки `.env`. Адрес и имя модели также заданы в `.env.example` и `conf/model/default.yaml`. Модель должна поддерживать потоковый вывод, вызов инструментов и структурированный вывод. Эмбеддинги multilingual-e5-small вычисляются локально.

API агента — [localhost:18000/docs](http://127.0.0.1:18000/docs), API NimbusDesk — [localhost:18100/docs](http://127.0.0.1:18100/docs).

Пример запроса:

```bash
docker compose exec -T agent python -m nimbus.client chat demo \
  'Проверь фактический тариф. Можно ли загрузить файл 1300 МиБ?'
```

История, память, состояние обращений и индекс сохраняются в Docker-томах. `make down` останавливает стенд. `make clean` удаляет тома проекта. Для второго клона используйте отдельное имя проекта, например `COMPOSE_PROJECT_NAME=hw3-review make up`. Если пароль PostgreSQL изменился в `.env`, сохраните старый пароль или создайте новый изолированный стенд.

## Реализация

HTTP-сервисы написаны на Operetta/aiohttp с Dishka. PostgreSQL хранит состояние, диалоги и трассы, Qdrant — векторный индекс. Агент использует LangChain, LangGraph и OpenEvals. Конфигурация управляется Hydra, зависимости — uv.

- `nimbus/agent/` — граф агента, инструменты, поиск, память и репозитории.
- `nimbus/nimbusdesk/` — предметная область, прикладные сервисы и репозитории NimbusDesk.
- `nimbus/eval/` — исполнение и оценка сценариев.
- `conf/`, `prompts/`, `data/` — настройки, подсказки и выданные данные.

Граф обработки запроса можно посмотреть командой `make pipeline`.

## Проверки и эксперимент

```bash
make release-check
make eval CONFIG=baseline
make eval CONFIG=candidate
make load CONFIG=baseline CONCURRENCY=1
make load CONFIG=baseline CONCURRENCY=4
make load CONFIG=baseline CONCURRENCY=8
```

`make release-check` выполняет Ruff, проверку данных и тесты с имитатором модели. Для сравнения зафиксированы 12 сценариев. Candidate меняет только вес лексического переранжирования с 0 до 0,3. Новые результаты сохраняются в `results/`.

- [Отчёт](reports/REPORT.md) — гипотеза, результаты, задержки, стоимость и решение по версии.
- [Демонстрация](reports/DEMO.md) — команды проверки памяти, подтверждения и восстановления после потери ответа.
- [Исходные результаты и трассы](reports/evidence/) — результаты сценариев, нагрузка и примеры запросов.
