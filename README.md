# SPIN Service

[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.136-green.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/docker-✓-2496ed.svg)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-16-336791.svg)](https://www.postgresql.org/)
[![Informix](https://img.shields.io/badge/informix-JDBC-orange.svg)](https://www.ibm.com/products/informix)

> Микросервис для работы с БД SPIN3 (Informix), агрегации результатов NAT и сопоставления их с RADIUS-сессиями.

---

## Оглавление

- [Назначение](#назначение)
- [Быстрый старт](#быстрый-старт)
- [Архитектура](#архитектура)
- [Конфигурация](#конфигурация)
- [Docker](#docker)
- [API Reference](#api-reference)
- [Пайплайны: NAT и manual upload](#пайплайны-nat-и-manual-upload)
- [Контракт manual upload (match-spin)](#контракт-manual-upload-match-spin)
- [Polling статуса](#polling-статуса)
- [Формат файлов](#формат-файлов)
- [Интеграция с основным сервисом](#интеграция-с-основным-сервисом)
- [Аутентификация (Keycloak)](#аутентификация-keycloak)
- [Отладка](#отладка)

---

## Назначение

**SPIN Service** выполняет три функции:

### 1. Доступ к БД SPIN3 (Informix)

REST API для поиска RADIUS-сессий по:

- логину (`/spin/sessions/login_op`, `/spin/sessions/login_inf`)
- MAC-адресу (`/spin/sessions/mac_op`)
- IP-адресу (`/spin/sessions/ip_op`)

Поддерживает партиционированные таблицы Informix:

- дневные `o_spin_3:sb_d*`;
- месячные `spin_3_YYYY:sb_m*`;
- Wi‑Fi (`region=8`) — `wifi_YYYY:sb_m*`.

### 2. Агрегация результатов NAT

По уведомлению от основного сервиса скачивает файлы `NatTask`, объединяет в CSV, при размере **> 300 MB** режет на части, затем запускает SPIN matching.

### 3. Сопоставление с сессиями SPIN3

Для каждой записи (IP + timestamp) ищет RADIUS-сессию в Informix и пишет итоговый файл `*_spin_matched.csv`.

Два входа в этот этап:

| Сценарий | Entry point | Агрегация |
|----------|-------------|-----------|
| NAT batch | `POST /aggregation/notify` | Да (download → merge → optional split) |
| Ручная загрузка файла | `POST /aggregation/match-spin` | Нет (файл уже лежит в `aggregated/`) |

```mermaid
graph LR
    A[Основной сервис] -->|POST /notify| B[SPIN API]
    A2[Основной сервис<br/>manual upload] -->|файл + AggregationTask<br/>POST /match-spin| B
    B -->|enqueue| Q[(aggregation_queue)]
    W[spin_worker] -->|claim / lease| Q
    W -->|download| C[NAT API]
    W -->|aggregate / split| D[aggregated/*.csv]
    A2 --> D
    W -->|SPIN matching| E[Informix SPIN3]
    E -->|login, MAC, region| W
    W -->|*_spin_matched.csv| D
    A -->|GET /status| B
    A2 -->|GET /status| B
```

---

## Быстрый старт

### 1. Настройка

```bash
git clone <repository-url>
cd nat_result_aggregator

cp .env.example .env.real
# Отредактировать переменные под вашу среду
```

### 2. Запуск

```bash
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build
docker compose -f docker-compose.real.yml ps
docker compose -f docker-compose.real.yml logs -f spin_service spin_worker
```

Порт с хоста: **8004** → контейнер **8002**.

### 3. Health check

```bash
curl http://localhost:8004/spin/health
# → {"status":"ok","database":"connected"}
```

### 4. Примеры вызовов

```bash
# NAT-пайплайн (service account)
curl -X POST http://localhost:8004/aggregation/notify \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "22222222-2222-2222-2222-222222222222"}'

# Manual: только SPIN (после prefill AggregationTask — см. контракт ниже)
curl -X POST http://localhost:8004/aggregation/match-spin \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "33333333-3333-3333-3333-333333333333"}'

# Статус (общий для обоих сценариев)
curl -H "Authorization: Bearer <service_account_token>" \
  http://localhost:8004/aggregation/status/22222222-2222-2222-2222-222222222222
```

При `KEYCLOAK_ENABLED=false` (локальная разработка) middleware отключён, используется dev-пользователь.

---

## Архитектура

```
┌─────────────────────────────────────────────────────────────────┐
│                        SPIN Service                              │
│  ┌─────────────────────┐  ┌──────────────────────────────────┐ │
│  │ Informix Adapter    │  │ Aggregation Module               │ │
│  │ • 4 режима поиска   │  │ • notify / match-spin → queue    │ │
│  │ • batch SPIN match  │  │ • durable aggregation_queue      │ │
│  │ • WiFi region=8     │  │ • worker: lease / retry / HB     │ │
│  └─────────────────────┘  └──────────────────────────────────┘ │
│           │                            │                         │
│           ▼                            ▼                         │
│  ┌─────────────────────┐  ┌──────────────────────────────────┐ │
│  │ Informix JDBC       │  │ PostgreSQL (asyncpg)             │ │
│  │ (jaydebeapi)        │  │ shared DB основного сервиса      │ │
│  │                     │  │ • aggregation_tasks              │ │
│  │                     │  │ • aggregation_queue              │ │
│  └─────────────────────┘  └──────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────┘
         │                    │                    │
         ▼                    ▼                    ▼
┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐
│ Основной сервис │ │ NAT API         │ │ /app/data/      │
│ NatBatch/Task   │ │ (download)      │ │ aggregated/     │
└─────────────────┘ └─────────────────┘ └─────────────────┘
         │
         ▼
┌─────────────────┐
│ Keycloak        │  ← JWT (общий realm с nat_request_intake)
└─────────────────┘
```

Обработка идёт через **durable-очередь** `aggregation_queue` и отдельный процесс **`spin_worker`** (`python -m app.worker.main`): claim задачи, heartbeat/lease, retry с backoff. API `notify` / `match-spin` только ставит задачу в очередь и отвечает `202`.

### Структура проекта

```
nat_result_aggregator/
├── app/
│   ├── main.py                  # FastAPI (API)
│   ├── worker/
│   │   └── main.py              # durable aggregation worker
│   ├── core/
│   │   ├── config.py            # pydantic-settings
│   │   ├── keycloak.py
│   │   ├── database.py          # Informix
│   │   ├── database_main.py     # PostgreSQL основного сервиса
│   │   └── logging.py
│   ├── features/
│   │   ├── auth/                # User JWT + service account deps
│   │   ├── spin/                # /spin/*
│   │   └── aggregation/         # /aggregation/*
│   │       ├── router.py        # notify, match-spin, status, queue, debug
│   │       ├── service.py       # download / match / finalize
│   │       ├── aggregator.py    # merge + split >300 MB
│   │       ├── processing.py    # orchestration for worker
│   │       ├── worker.py        # claim / heartbeat / retry
│   │       ├── queue_repository.py
│   │       ├── client.py        # NAT HTTP download
│   │       ├── errors.py        # user-facing error messages
│   │       └── models.py        # AggregationTask, AggregationQueueEntry
│   ├── adapters/
│   │   └── informix_adapter.py
│   ├── models/main_service/     # NatIntake, NatBatch, NatTask
│   └── data/
│       └── aggregated/          # вход/выход CSV
├── alembic/
├── .env.example
├── docker-compose.real.yml      # spin_service + spin_worker
├── Dockerfile
├── pyproject.toml
└── README.md
```

### Модель `aggregation_tasks`

| Поле | Тип | Смысл |
|------|-----|--------|
| `id` | UUID | PK |
| `nat_batch_id` | UUID | Unique link на `NatBatch` |
| `status` | str | см. [статусы](#статусы-aggregationtask) |
| `output_files` | JSONB | `[{index, aggregated_path, spin_matched_path}, ...]` |
| `total_lines` | int | Строк во входных файлах SPIN |
| `matched_count` / `total_to_match` | int | Прогресс matching |
| `error_message` | str? | При `failed` |
| `created_at` / `completed_at` | timestamptz | |

Пути к файлам хранятся **только** в `output_files` (отдельного `output_file_path` / `progress_percent` нет).

### Модель `aggregation_queue`

Внутренняя durable-очередь воркера:

| Поле | Смысл |
|------|--------|
| `nat_batch_id` | Связь с batch (unique) |
| `processing_type` | `aggregation` или `spin_match` |
| `status` | `pending` / `processing` / `completed` / `failed` |
| `attempt_count` | Номер попытки |
| `next_attempt_at` | Когда можно брать снова (backoff) |
| `locked_at` / `heartbeat_at` / `worker_id` | Lease воркера |
| `error_message` | Ошибка последней попытки |

---

## Конфигурация

Шаблон: [`.env.example`](.env.example). Локально обычно копируют в `.env.real` (не в git).

Префикс приложения: `NAT_RESULT_AGGREGATOR_APP_*`.

| Переменная | Описание | Обязательна |
|------------|----------|-------------|
| `NAT_RESULT_AGGREGATOR_APP_HOST` | Хост Uvicorn (default `0.0.0.0`) | ❌ |
| `NAT_RESULT_AGGREGATOR_APP_PORT` | Порт в контейнере (default `8002`) | ❌ |
| `LOG_LEVEL` | `DEBUG` / `INFO` / … | ❌ |
| `INFORMIX_HOST` / `PORT` / `DATABASE` / `USER` / `PASSWORD` | SPIN3 | ✅* |
| `INFORMIX_SERVER_NAME` | Informix server name | ❌ |
| `SPIN_TEST_MODE` | `true` — тестовые lookup-таблицы в адаптере | ❌ |
| `DB_URL` **или** `MAIN_DB_*` | PostgreSQL основного сервиса | ✅ |
| `KEYCLOAK_ENABLED` | `false` — без JWT (dev) | ❌ (default `true`) |
| `KEYCLOAK_URL` / `REALM` / `CLIENT_ID` / `CLIENT_SECRET` | Backend client | ✅ если Keycloak вкл. |
| `KEYCLOAK_SWAGGER_CLIENT_ID` / `KEYCLOAK_SWAGGER_BASE_URL` | Swagger OAuth | ✅ если Keycloak вкл. |
| `BATCH_NOTIFY_CLIENT_ID` | Ожидаемый `azp` service account | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_POLL_INTERVAL_SECONDS` | Интервал опроса очереди воркером | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_HEARTBEAT_INTERVAL_SECONDS` | Heartbeat lease | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_LEASE_SECONDS` | Таймаут lease (должен быть > heartbeat) | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_MAX_ATTEMPTS` | Макс. попыток задачи | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_BACKOFF_BASE_SECONDS` | Базовая задержка retry | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_MAX_BACKOFF_SECONDS` | Потолок backoff | ❌ |

> \* Либо одна переменная `INFORMIX_URL` (JDBC connection string).

Пример фрагмента `.env.real`:

```ini
NAT_RESULT_AGGREGATOR_APP_HOST=0.0.0.0
NAT_RESULT_AGGREGATOR_APP_PORT=8002
LOG_LEVEL=INFO

INFORMIX_HOST=...
INFORMIX_PORT=9088
INFORMIX_DATABASE=spin_3_2025
INFORMIX_USER=informix
INFORMIX_PASSWORD=...
INFORMIX_SERVER_NAME=ids_info3
SPIN_TEST_MODE=false

DB_URL=postgresql+asyncpg://app_user:...@app_db:5432/app_db

KEYCLOAK_ENABLED=true
KEYCLOAK_URL=http://keycloak_service:8080
KEYCLOAK_REALM=fastapi_keycloak_integration_realm
KEYCLOAK_CLIENT_ID=nat_result_aggregator_client
KEYCLOAK_CLIENT_SECRET=...
KEYCLOAK_SWAGGER_CLIENT_ID=fastapi_keycloak_integration_swagger_client
KEYCLOAK_SWAGGER_BASE_URL=http://localhost:8080

BATCH_NOTIFY_CLIENT_ID=nat_batch_notify_worker_client

NAT_RESULT_AGGREGATOR_WORKER_POLL_INTERVAL_SECONDS=2
NAT_RESULT_AGGREGATOR_WORKER_HEARTBEAT_INTERVAL_SECONDS=30
NAT_RESULT_AGGREGATOR_WORKER_LEASE_SECONDS=120
NAT_RESULT_AGGREGATOR_WORKER_MAX_ATTEMPTS=3
NAT_RESULT_AGGREGATOR_WORKER_BACKOFF_BASE_SECONDS=60
NAT_RESULT_AGGREGATOR_WORKER_MAX_BACKOFF_SECONDS=900
```

---

## Docker

```bash
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build
docker compose -f docker-compose.real.yml logs -f spin_service spin_worker
docker compose -f docker-compose.real.yml down
```

### Сервисы

| Контейнер | Роль |
|-----------|------|
| `spin_backend_real` (`spin_service`) | FastAPI API |
| `spin_worker_real` (`spin_worker`) | Durable worker: `python -m app.worker.main` |

Оба сервиса используют один `Dockerfile` и общий volume `aggregated/`. Worker обязателен для фактической обработки `notify` / `match-spin`.

### Сети

| Сеть | Назначение |
|------|------------|
| `app_network` | Внутренняя |
| `nat_shared_network` (external) | Доступ к `app_db` и воркерам основного сервиса |
| `nat_request_intake_keycloak_network` (external, alias `keycloak_network`) | Keycloak |

### Тома

| Контейнер | Хост | Назначение |
|-----------|------|------------|
| `/app/data/aggregated` | `./app/data/aggregated` | Aggregated + SPIN output; **shared с main** для manual upload |

Healthcheck API: `GET http://localhost:8002/spin/health`.

---

## API Reference

### Уровни доступа

| Уровень | Эндпоинты | Требование |
|---------|-----------|------------|
| Публичные | `/`, `/spin/health`, `/docs`, `/openapi.json` | Без токена |
| User JWT | `/spin/sessions/*`, `/spin/debug/*`, `/aggregation/debug/*`, `/aggregation/queue` | `Authorization: Bearer <JWT>` |
| Service account | `/aggregation/notify`, `/aggregation/match-spin`, `/aggregation/status/{id}` | JWT + `azp=BATCH_NOTIFY_CLIENT_ID` + роль `service:batch-notify` |

При `KEYCLOAK_ENABLED=false` проверки отключены (dev).

---

### Health

```http
GET /spin/health
```

`200` — `{"status":"ok","database":"connected"}` | `503` — БД недоступна.

---

### Поиск сессий SPIN3

> User JWT.

| Endpoint | Описание |
|----------|----------|
| `GET /spin/sessions/mac_op?mac=` | MAC, текущий день |
| `GET /spin/sessions/login_op?login=` | Логин, текущий день |
| `GET /spin/sessions/ip_op?ip=` | IP, текущий день |
| `GET /spin/sessions/login_inf?login=&date_from=&date_to=` | Логин + диапазон дат |

Ответ — массив `RadiusSession` (`login`, `framed_ip`, `timestamp_start` / `stop`, `station_id`, …).

---

### Агрегация и SPIN

> Только service account (`nat_batch_notify_worker_client` + `service:batch-notify`).

#### `POST /aggregation/notify`

Ставит задачу типа `aggregation` в durable-очередь. Фактическая обработка: download → aggregate → (split) → SPIN — выполняется `spin_worker`.

```http
POST /aggregation/notify?force=false
Content-Type: application/json

{"batch_id": "22222222-2222-2222-2222-222222222222"}
```

| Query | Описание |
|-------|----------|
| `force=true` | Пересоздаёт/перезапускает запись очереди и связанную обработку |

`202 Accepted`:

```json
{
  "batch_id": "...",
  "status": "pending",
  "status_url": "/aggregation/status/...",
  "message": "Task accepted by the durable processing queue."
}
```

После claim воркером:

1. `AggregationTask`: `pending` → `downloading` → `aggregating` → `matching_spin` → `completed` / `failed`
2. Пишет `aggregated_{batch_id}_{ts}.csv` (при >300 MB — `*_partNN.csv`)
3. Matching → `*_spin_matched.csv`, заполняет `output_files`

---

#### `POST /aggregation/match-spin`

Ставит задачу типа `spin_match` в очередь. Download/агрегация NAT **не** выполняются — только split (если нужно) и SPIN.

```http
POST /aggregation/match-spin?force=false
Content-Type: application/json

{"batch_id": "33333333-3333-3333-3333-333333333333"}
```

**Предусловия** (делает основной сервис) — см. [контракт](#контракт-manual-upload-match-spin).

| Ответ | Когда |
|-------|--------|
| `202` + статус очереди | Задача принята / уже в очереди |
| `404` | Нет `AggregationTask` |
| `400` | В `output_files` нет `aggregated_path` |

`force=true` позволяет перезапустить обработку в очереди.

---

#### `GET /aggregation/status/{batch_id}`

```json
{
  "id": "...",
  "batch_id": "...",
  "status": "matching_spin",
  "queue_status": "processing",
  "processing_type": "aggregation",
  "attempt_count": 1,
  "next_attempt_at": null,
  "created_at": "2026-07-14T12:00:00+00:00",
  "completed_at": null,
  "output_files": [
    {
      "index": 1,
      "aggregated_path": "/app/data/aggregated/....csv",
      "spin_matched_path": "/app/data/aggregated/...._spin_matched.csv"
    }
  ],
  "matched_count": 2100,
  "total_to_match": 3552
}
```

При ошибке добавляется `"error": "..."`. Поля `queue_*` / `attempt_count` отражают состояние durable-очереди.

##### Статусы AggregationTask

| Статус | Описание |
|--------|----------|
| `pending` | Создана / ждёт старта воркера |
| `downloading` | Скачивание NAT (только `processing_type=aggregation`) |
| `aggregating` | Merge CSV (только aggregation) |
| `matching_spin` | Сопоставление с Informix |
| `completed` | Готово; смотреть `output_files[].spin_matched_path` |
| `failed` | Ошибка; смотреть `error` |

---

#### Debug / очередь

> User JWT.

| Endpoint | Описание |
|----------|----------|
| `GET /aggregation/debug/main-db` | Проверка PG + sample completed NatTask |
| `GET /aggregation/debug/batches` | Последние NatBatch |
| `GET /aggregation/queue` | Просмотр `aggregation_queue` (фильтр `?status=`) |
| `GET /spin/debug/*` | Диагностика Informix |

---

## Пайплайны: NAT и manual upload

### NAT (`/notify`)

```mermaid
sequenceDiagram
    participant Main as Основной сервис
    participant WorkerNotify as nat_batch_notify_worker
    participant API as SPIN API
    participant Q as aggregation_queue
    participant SW as spin_worker
    participant NAT as NAT API
    participant IFX as Informix

    Main->>Main: NatBatch, NatTasks completed + file_url
    WorkerNotify->>API: POST /aggregation/notify
    API->>Q: enqueue aggregation
    API-->>WorkerNotify: 202 + status_url
    WorkerNotify->>Main: notified_at = NOW()

    SW->>Q: claim + heartbeat
    SW->>NAT: download file_url
    SW->>SW: aggregate / split
    SW->>IFX: batch match IP+ts (+ region)
    SW->>SW: write *_spin_matched.csv, status=completed

    loop Poll
        WorkerNotify->>API: GET /status/{batch_id}
    end
```

### Manual upload (`/match-spin`)

```mermaid
sequenceDiagram
    participant UI as Пользователь / Main UI
    participant Main as Основной сервис
    participant API as SPIN API
    participant Q as aggregation_queue
    participant SW as spin_worker
    participant FS as aggregated/
    participant IFX as Informix

    UI->>Main: upload CSV
    Main->>FS: сохранить файл (shared volume)
    Main->>Main: fake NatBatch + AggregationTask<br/>output_files.aggregated_path
    Main->>API: POST /aggregation/match-spin
    API->>Q: enqueue spin_match
    API-->>Main: 202

    SW->>Q: claim
    SW->>FS: read path (split if >300 MB)
    SW->>IFX: batch match
    SW->>FS: *_spin_matched.csv
    SW->>Main: AggregationTask completed + output_files

    loop Poll
        Main->>API: GET /status/{batch_id}
    end
```

### Логика SPIN matching (общая)

1. Читает CSV (`utf-8-sig` или `cp1251`), колонки: timestamp, IP, …, region (8-й столбец, default `"6"`).
2. Батчи по 100 → Informix по правилу:
   - приоритет: последняя `Start` с `timestamp <= target`;
   - иначе первая `Stop` с `timestamp >= target`.
3. Выбор таблиц:
   - текущий месяц → дневные `o_spin_3:sb_dDD` (с учётом окна дней / начала месяца);
   - прошлые месяцы → `spin_3_YYYY:sb_mMM`;
   - `region=8` (Wi‑Fi) → только `wifi_YYYY:sb_mMM`.
4. Пишет `login;framed_ip;timestamp;status_type;station_id;region;` в CP1251.
5. Ненайденные / неполные сессии в выход **не** попадают.

| Ситуация | Поведение |
|----------|-----------|
| Нет валидных строк | `matched=0`, задача может завершиться без полезного файла |
| Сессия не найдена | Строка пропускается |
| Ошибка Informix (после ретраев воркера) | `failed` + `error_message` |
| Файл > 300 MB | Split на ≤10 parts ~250 MB (как после NAT-агрегации) |
| Воркер упал / lease истёк | Recover stale lease → повторная попытка (до `WORKER_MAX_ATTEMPTS`) |

---

## Контракт manual upload (match-spin)

Основной сервис **сам**:

1. Принимает файл от пользователя.
2. Кладёт его в общий каталог `/app/data/aggregated/` (host: `./app/data/aggregated`).
3. Создаёт фиктивный `NatBatch` (и при необходимости связанные сущности по правилам main).
4. Создаёт `AggregationTask`:

```json
{
  "nat_batch_id": "<uuid того же batch>",
  "status": "pending",
  "output_files": [
    {
      "index": 1,
      "aggregated_path": "/app/data/aggregated/<имя_файла>.csv",
      "spin_matched_path": null
    }
  ]
}
```

5. Вызывает `POST /aggregation/match-spin` с этим `batch_id`.

**Важно:**

- Формат файла = формат агрегированного NAT CSV (6 или 8 полей, `;`, см. ниже).
- `aggregated_path` должен лежать **внутри** `/app/data/aggregated` (иначе отказ).
- Отдельного поля `input_path` нет: вход = `output_files[].aggregated_path`.
- После успешного SPIN в тех же элементах заполняется `spin_matched_path`.
- Если был split, `output_files` перезаписывается списком part-файлов (ещё до конца matching — чтобы при падении не потерять пути).

Повторный прогон: `POST /aggregation/match-spin?force=true`.

---

## Polling статуса

| Этап | Интервал |
|------|----------|
| Сразу после notify / match-spin | 2–5 с |
| `downloading` / `aggregating` | 5–10 с |
| `matching_spin` (долго) | 10–30 с |
| `completed` / `failed` | Стоп |

Прогресс matching: смотреть `matched_count` / `total_to_match` (отдельного `progress_percent` нет).

### PowerShell

```powershell
$batchId = "22222222-2222-2222-2222-222222222222"
$token = $env:TOKEN

while ($true) {
    $resp = Invoke-RestMethod -Headers @{ Authorization = "Bearer $token" } `
      -Uri "http://localhost:8004/aggregation/status/$batchId"

    Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $($resp.status) | matched $($resp.matched_count)/$($resp.total_to_match)"

    if ($resp.status -in @('completed', 'failed')) {
        $resp.output_files | ConvertTo-Json -Depth 5
        if ($resp.error) { Write-Host "Error: $($resp.error)" }
        break
    }
    Start-Sleep -Seconds 10
}
```

### Bash

```bash
BATCH_ID="22222222-2222-2222-2222-222222222222"
TOKEN="<service_account_token>"

while true; do
  curl -s -H "Authorization: Bearer $TOKEN" \
    "http://localhost:8004/aggregation/status/$BATCH_ID" | jq '{status, matched_count, total_to_match, output_files, error}'
  STATUS=$(curl -s -H "Authorization: Bearer $TOKEN" \
    "http://localhost:8004/aggregation/status/$BATCH_ID" | jq -r '.status')
  [[ "$STATUS" == "completed" || "$STATUS" == "failed" ]] && break
  sleep 10
done
```

---

## Формат файлов

### Вход (NAT / manual)

**8 полей (продакшен NAT):**

```csv
2026-02-07 16:06:27;"100.123.9.191";"37.214.67.192";42980;2886;"159.138.88.58";5223;"7"
```

**6 полей (тестовый):**

```csv
start/19.05.2026 00:00:00;19.05.2026 23:59:59;10.20.30.41;178.124.10.56;1.1.1.1;"1"
```

### После агрегации

- Имя: `aggregated_{batch_id}_{YYYYMMDD_HHMMSS}.csv`
- Кодировка: `utf-8-sig`
- Без заголовка; пустые IP → `"0"`; префиксы `start/` снимаются
- > 300 MB → `..._part01.csv` … (cp1251), исходник удаляется

### Итог SPIN

- Имя: `{stem}_spin_matched.csv` (через замену `.csv` → `_spin_matched.csv`)
- Кодировка: `cp1251`
- Формат: `login;framed_ip;timestamp;status_type;station_id;region;`

```csv
220101630290003@beltel.by;100.112.24.162;08.05.2026 23:03:47;Start;F063F9A0644E;6;
```

| Поле | Источник |
|------|----------|
| `login`, `framed_ip`, `timestamp`, `status_type`, `station_id` | SPIN3 |
| `region` | Исходный NAT/manual файл (не из SPIN) |

---

## Интеграция с основным сервисом

### NAT: notify worker

1. Воркер выбирает `NatBatch` с `notified_at IS NULL`.
2. `POST /aggregation/notify` + service token.
3. При `202` выставляет `notified_at`.
4. (Опционально) polling `/status` и забор `spin_matched_path` из `output_files`.

Защита от дублей: `notified_at`. Повторный notify без `force` вернёт `already_processing`.

Принудительно:

```bash
curl -X POST "http://localhost:8004/aggregation/notify?force=true" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"batch_id":"..."}'
```

### Manual upload

См. [контракт](#контракт-manual-upload-match-spin). Upload файла и создание task — зона **основного сервиса**; этот сервис только матчит по уже известному пути.

Общий volume `aggregated/` обязателен для обоих контейнеров.

---

## Аутентификация (Keycloak)

Тот же realm, что у `nat_request_intake` (`fastapi-keycloak-middleware`).

| Объект | Значение |
|--------|----------|
| Backend client | `nat_result_aggregator_client` |
| Service client | `nat_batch_notify_worker_client` |
| Роль | `service:batch-notify` |
| Dev | `KEYCLOAK_ENABLED=false` |

```bash
curl -X POST "http://localhost:8080/realms/fastapi_keycloak_integration_realm/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=nat_batch_notify_worker_client" \
  -d "client_secret=<worker_secret>"
```

---

## Отладка

```bash
# JWT debug (при KEYCLOAK_ENABLED=true)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/debug/main-db
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/debug/batches
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/queue

ls ./app/data/aggregated/

docker logs -f spin_backend_real
docker logs -f spin_worker_real

docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT nat_batch_id, status, matched_count, total_to_match, output_files
   FROM aggregation_tasks ORDER BY created_at DESC LIMIT 10;"

docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT nat_batch_id, processing_type, status, attempt_count, worker_id
   FROM aggregation_queue ORDER BY created_at DESC LIMIT 10;"
```

### Типичные проблемы

| Проблема | Что проверить |
|----------|----------------|
| `401` везде | Токен / realm / `KEYCLOAK_*`; или `KEYCLOAK_ENABLED=false` для local |
| `401`/`403` на notify/match-spin | `azp` = `BATCH_NOTIFY_CLIENT_ID`, роль `service:batch-notify` |
| `404` на match-spin | Main не создал `AggregationTask` |
| `400` на match-spin | Нет `aggregated_path` в `output_files` |
| `Path is outside output directory` | Путь не под `/app/data/aggregated` |
| `matched_count = 0` | Нет сессий в SPIN3 / `SPIN_TEST_MODE` / region Wi‑Fi |
| Задача в `pending` долго | Запущен ли контейнер `spin_worker` |
| Зависший `processing` | Lease / heartbeat; `?force=true` на notify или match-spin |

Схему `aggregation_tasks` / `aggregation_queue` меняйте через миграции/модели проекта, а не через устаревшие `SERIAL` + `output_file_path` скрипты.
