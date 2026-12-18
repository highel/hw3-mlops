-- Схема NimbusDesk. Идемпотентна: применяется при старте сервисов и в make seed.
-- Векторы хранятся в Qdrant (nimbus/agent/infrastructure/repositories/vectors.py); здесь — источник истины для текстов,
-- версий, флага active, владельцев и удаления.

-- ============================ Агент ============================

CREATE TABLE IF NOT EXISTS dialogs (
    dialog_id   text PRIMARY KEY,           -- внутренний id: <user_id>:<имя диалога клиента>
    user_id     text NOT NULL,
    name        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, name)
);

-- В историю попадают только завершённые пары «вопрос — ответ» (пишутся одной транзакцией).
CREATE TABLE IF NOT EXISTS messages (
    message_id  bigserial PRIMARY KEY,
    dialog_id   text NOT NULL REFERENCES dialogs(dialog_id),
    request_id  uuid NOT NULL,
    role        text NOT NULL CHECK (role IN ('user', 'assistant')),
    content     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_dialog_idx ON messages (dialog_id, message_id);

-- Запрос = одна попытка ответа. Состояния: running -> completed | failed | timeout | cancelled | limit_exceeded
CREATE TABLE IF NOT EXISTS agent_requests (
    request_id       uuid PRIMARY KEY,
    user_id          text NOT NULL,
    dialog_id        text NOT NULL,
    idempotency_key  text NOT NULL,
    message_hash     text NOT NULL,
    message          text NOT NULL,
    state            text NOT NULL,
    reason           text,
    config_version   jsonb NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    finished_at      timestamptz,
    ttft_ms          integer,            -- NULL, если содержательного текста не было
    duration_ms      integer,
    usage            jsonb NOT NULL DEFAULT '{}'::jsonb,
    final_text       text,
    proposal_id      uuid,
    sources          jsonb NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (user_id, idempotency_key)
);
-- Не более одного выполняющегося запроса на диалог: второй получает HTTP 409.
CREATE UNIQUE INDEX IF NOT EXISTS agent_requests_one_running
    ON agent_requests (dialog_id) WHERE state = 'running';

-- Трасса: стадии одного запроса, связанные request_id. Секреты вырезаются до записи.
CREATE TABLE IF NOT EXISTS trace_spans (
    span_id      bigserial PRIMARY KEY,
    request_id   uuid NOT NULL,
    seq          integer NOT NULL,
    stage        text NOT NULL,
    started_at   timestamptz NOT NULL,
    duration_ms  integer,
    status       text NOT NULL DEFAULT 'ok',
    data         jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS trace_spans_req_idx ON trace_spans (request_id, seq);

-- Проект обращения. Текст неизменяем; изменение = новое предложение, старое -> superseded.
-- pending -> confirmed (подтверждение зафиксировано) -> created | superseded
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id    uuid PRIMARY KEY,
    user_id        text NOT NULL,
    org_id         text NOT NULL,
    dialog_id      text NOT NULL,
    request_id     uuid NOT NULL,
    subject        text NOT NULL,
    description    text NOT NULL,
    content_hash   text NOT NULL,
    state          text NOT NULL DEFAULT 'pending',
    ticket_id      text,
    attempts       integer NOT NULL DEFAULT 0,
    last_error     text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    confirmed_at   timestamptz,
    completed_at   timestamptz
);

-- ============================ RAG ============================

-- Фрагменты документов. chunk_id = <document_id>:v<version>:<n>. Повторная индексация той же
-- версии не создаёт дубликатов (PK). active переключается транзакционно при обновлении корпуса.
-- Вектор фрагмента — точка Qdrant <prefix>_knowledge_<модель> с id = uuid5(chunk_id).
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    chunk_id         text PRIMARY KEY,
    document_id      text NOT NULL,
    version          integer NOT NULL,
    chunk_index      integer NOT NULL,
    title            text NOT NULL,
    scope            text NOT NULL,
    source           text NOT NULL,
    text             text NOT NULL,          -- текст фрагмента
    char_start       integer NOT NULL,       -- связь с исходным текстом документа
    char_end         integer NOT NULL,
    doc_text_hash    text NOT NULL,
    suspicious       boolean NOT NULL DEFAULT false,
    embedding_model  text NOT NULL,          -- модель, которой посчитан вектор в Qdrant
    active           boolean NOT NULL DEFAULT false,
    indexed_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS knowledge_chunks_active_idx ON knowledge_chunks (active, scope);

-- Полные тексты документов (для связи фрагмента с исходником и проверки версий).
CREATE TABLE IF NOT EXISTS knowledge_documents (
    document_id  text NOT NULL,
    version      integer NOT NULL,
    title        text NOT NULL,
    scope        text NOT NULL,
    status       text NOT NULL,
    source       text NOT NULL,
    text         text NOT NULL,
    text_hash    text NOT NULL,
    PRIMARY KEY (document_id, version)
);

-- ============================ Память ============================

-- Источник истины: одна строка на (user_id, key); version растёт при изменении.
CREATE TABLE IF NOT EXISTS memory_facts (
    fact_id     uuid PRIMARY KEY,
    user_id     text NOT NULL,
    key         text NOT NULL,
    value       text NOT NULL,
    version     integer NOT NULL DEFAULT 1,
    deleted     boolean NOT NULL DEFAULT false,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, key)
);

-- Векторы фактов — точки Qdrant <prefix>_memory_<модель> с payload (user_id, fact_id, version).
-- При поиске точка принимается, только если её version равна действующей версии факта.

-- ============================ Домен NimbusDesk ============================

CREATE SCHEMA IF NOT EXISTS domain;

CREATE TABLE IF NOT EXISTS domain.organizations (
    org_id text PRIMARY KEY, name text NOT NULL, plan text NOT NULL, region text NOT NULL,
    seats integer NOT NULL, seats_used integer NOT NULL, storage_used_gib integer NOT NULL,
    billing_status text NOT NULL, renewal_date date NOT NULL
);
CREATE TABLE IF NOT EXISTS domain.users (
    user_id text PRIMARY KEY, login text UNIQUE NOT NULL, display_name text NOT NULL,
    org_id text NOT NULL REFERENCES domain.organizations(org_id), role text NOT NULL
);
CREATE TABLE IF NOT EXISTS domain.services (service_id text PRIMARY KEY, name text NOT NULL);
CREATE TABLE IF NOT EXISTS domain.service_status (
    region text NOT NULL, service_id text NOT NULL REFERENCES domain.services(service_id),
    status text NOT NULL, incident_id text, message text, updated_at timestamptz NOT NULL,
    PRIMARY KEY (region, service_id)
);
CREATE TABLE IF NOT EXISTS domain.tickets (
    ticket_id text PRIMARY KEY, org_id text NOT NULL, user_id text NOT NULL,
    subject text NOT NULL, description text NOT NULL, status text NOT NULL,
    priority text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(), resolution text,
    seeded boolean NOT NULL DEFAULT false,
    idempotency_key text UNIQUE,            -- ключ записи: повтор возвращает тот же ticket_id
    request_hash text
);
CREATE SEQUENCE IF NOT EXISTS domain.ticket_seq START 1000;
-- Управляемые сбои для проверки «запись прошла, ответ потерян».
CREATE TABLE IF NOT EXISTS domain.faults (
    name text PRIMARY KEY, mode text NOT NULL, remaining integer NOT NULL
);

-- Поля официальных данных курса и совместимость с прежними локальными схемами.
ALTER TABLE knowledge_documents ADD COLUMN IF NOT EXISTS tenant_id text;
ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS tenant_id text;
ALTER TABLE domain.organizations ADD COLUMN IF NOT EXISTS storage_limit_gib integer;
ALTER TABLE domain.organizations ALTER COLUMN seats DROP NOT NULL;
ALTER TABLE domain.organizations ALTER COLUMN seats_used DROP NOT NULL;
ALTER TABLE domain.organizations ALTER COLUMN billing_status DROP NOT NULL;
ALTER TABLE domain.organizations ALTER COLUMN renewal_date DROP NOT NULL;
ALTER TABLE domain.tickets ADD COLUMN IF NOT EXISTS service_id text;

ALTER TABLE domain.service_status ALTER COLUMN updated_at DROP NOT NULL;
ALTER TABLE domain.tickets ALTER COLUMN created_at DROP NOT NULL;
ALTER TABLE domain.tickets ALTER COLUMN updated_at DROP NOT NULL;
