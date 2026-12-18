CONFIG ?= baseline
CONCURRENCY ?= 1
CASES ?=
DATASET ?= eval
DC = docker compose
DCT = docker compose -p $(if $(COMPOSE_PROJECT_NAME),$(COMPOSE_PROJECT_NAME)-contract,nimbusdesk-oper-contract) -f docker-compose.test.yml
GIT_SHA := $(shell git rev-parse --short HEAD 2>/dev/null || (find nimbus -type f \( -name "*.py" -o -name "*.sql" \) -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12))
export GIT_SHA
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

.DEFAULT_GOAL := help
.PHONY: help env up health seed rebuild-memory test eval load release-check down clean logs lint validate-data demo pipeline

help: ## Список команд
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  make %-16s %s\n", $$1, $$2}'

env: ## Создать .env с токенами и секретами (существующий не трогает)
	@python3 tools/make_env.py

up: ## Собрать и запустить стенд (CONFIG=baseline|candidate), дождаться готовности
	@test -f .env || (echo "Нет .env: выполните make env" && exit 1)
	CONFIG=$(CONFIG) $(DC) up -d --build --wait --remove-orphans
	@$(DC) ps

health: ## Postgres, Qdrant, NimbusDesk API, эмбеддинги и доступность LLM
	@curl -fsS "http://127.0.0.1:18000/health?deep=true" | python3 -m json.tool

seed: ## Загрузить аккаунты, статусы, обращения и корпус (повтор сохраняет созданные обращения)
	$(DC) exec -T agent python -m nimbus.seed all

rebuild-memory: ## Пересоздать векторы памяти (после смены модели эмбеддингов)
	$(DC) exec -T agent python -m nimbus.seed rebuild_memory

test: ## Контрактные тесты с имитатором модели в проекте nimbusdesk-oper-contract
	$(DCT) build tests
	$(DCT) run --rm tests; status=$$?; $(DCT) down -v --remove-orphans; exit $$status

eval: ## Прогон 12 сценариев на настоящей модели (CONFIG=..., CASES=eval-01,eval-02 или all)
	$(DC) exec -T agent python -m nimbus.eval run --config $(CONFIG) --dataset $(DATASET) $(if $(CASES),--cases $(CASES),)

pipeline: ## Показать Mermaid-граф агента
	$(DC) exec -T agent python -c 'from nimbus.agent.pipeline import graph_diagram; print(graph_diagram())'

load: ## Нагрузка: прогрев + 10 запросов (CONFIG=..., CONCURRENCY=1|4|8)
	CONFIG=$(CONFIG) $(DC) up -d --wait agent
	$(DC) exec -T agent python -m nimbus.load run --concurrency $(CONCURRENCY) --config $(CONFIG)

release-check: lint validate-data test ## Линтер, проверка данных и контрактные тесты (без ключа модели)

lint: ## ruff check + format --check (через uvx, без установки в окружение)
	uvx ruff@0.8.6 check nimbus tests tools
	uvx ruff@0.8.6 format --check nimbus tests tools

validate-data: ## Целостность выданных данных
	python3 tools/validate_data.py

down: ## Остановить стенд (данные сохраняются в томах)
	$(DC) down

clean: ## Удалить тома обоих проектов: диалоги, индекс, память, обращения, веса эмбеддингов
	$(DC) down -v --remove-orphans
	$(DCT) down -v --remove-orphans

logs: ## Журналы агента
	$(DC) logs -f --tail=100 agent
