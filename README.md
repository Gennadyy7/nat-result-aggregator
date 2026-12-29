# SPIN Service

[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.136-green.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/docker-✓-2496ed.svg)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-17-336791.svg)](https://www.postgresql.org/)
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

**SPIN Service** выполняет три ключевые функции:

### 1. Доступ к БД SPIN3 (Informix)
REST API для поиска RADIUS-сессий по:
- логину (`/spin/sessions/login_op`, `/spin/sessions/login_inf`)
- MAC-адресу (`/spin/sessions/mac_op`)
- IP-адресу (`/spin/sessions/ip_op`)

Поддерживает сложную логику маршрутизации по партиционированным таблицам Informix:
- дневные `o_spin_3:sb_d*`;
- месячные `spin_3_YYYY:sb_m*`;
- Wi‑Fi (`region=8`) — `wifi_YYYY:sb_m*`.

### 2. Агрегация результатов NAT
По уведомлению от основного сервиса скачивает файлы `NatTask`, объединяет их в единый CSV, очищает от мусора (sanitize), и при размере **> 300 MB** разбивает на части (до 10 частей; оценка размера в коде завышена вдвое — фактические части ~125 MB; **строки сверх 10 частей молча отбрасываются**), затем запускает SPIN matching.

### 3. Сопоставление с сессиями SPIN3
Для каждой записи (IP + timestamp) ищет RADIUS-сессию в Informix и пишет итоговый файл `*_spin_matched.csv`.

Два входа в этот этап:

| Сценарий | Entry point | Агрегация |
|----------|-------------|-----------|
| NAT batch | `POST /aggregation/notify` | Да (download → merge → sanitize → optional split) |
| Ручная загрузка файла | `POST /aggregation/match-spin` | Нет (файл уже лежит в `aggregated/`, возможен только split) |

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
# Отредактировать переменные под вашу среду (см. раздел Конфигурация)
```

### 2. Схема БД и сети
Схему общей PostgreSQL (включая `aggregation_tasks` и durable-очередь `aggregation_queue`) создаёт **alembic основного сервиса `nat_request_intake`** — он SSOT схемы. У агрегатора нет собственных миграций; отдельного `alembic upgrade head` здесь не требуется (и не существует). Убедитесь, что миграции intake применены к той же БД, иначе воркер упадёт с отсутствием таблиц.

Compose агрегатора использует две external-сети — создайте их перед первым запуском (сеть keycloak появляется при подъёме dev-стека intake):
```bash
docker network create nat_shared_network
# nat_request_intake_keycloak_network создаётся docker compose intake
```

### 3. Запуск
```bash
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build
docker compose -f docker-compose.real.yml ps
docker compose -f docker-compose.real.yml logs -f spin_service spin_worker
```
Порт с хоста: **8006** → контейнер **8002**.

### 4. Health check
```bash
curl http://localhost:8006/spin/health
# → {"status":"ok","database":"connected"}
```

### 5. Примеры вызовов
```bash
# NAT-пайплайн (service account)
curl -X POST http://localhost:8006/aggregation/notify \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "22222222-2222-2222-2222-222222222222"}'

# Manual: только SPIN (после prefill AggregationTask — см. контракт ниже)
curl -X POST http://localhost:8006/aggregation/match-spin \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "33333333-3333-3333-3333-333333333333"}'

# Статус (общий для обоих сценариев)
curl -H "Authorization: Bearer <service_account_token>" \
  http://localhost:8006/aggregation/status/22222222-2222-2222-2222-222222222222
```
> **Примечание:** При `KEYCLOAK_ENABLED=false` (локальная разработка) middleware отключён, используется dev-пользователь с ролью `service:batch-notify` и `azp`, совпадающим с `BATCH_NOTIFY_CLIENT_ID`.

---

## Архитектура

```text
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
│  │                     │  │ • aggregation_tasks (бизнес-статус)│ │
│  │                     │  │ • aggregation_queue (durable)    │ │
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

Обработка идёт через **durable-очередь** `aggregation_queue` и отдельный процесс **`spin_worker`** (`python -m app.worker.main`). API-эндпоинты только ставят задачу в очередь и отвечают `202 Accepted`.

### Разделение ответственности моделей
- **`AggregationTask`**: Отражает *бизнес-статус* обработки (скачивание, агрегация, матчинг, пути к файлам, прогресс). Обновляется по мере выполнения этапов.
- **`AggregationQueueEntry`**: Внутренняя *durable-очередь* воркера. Управляет claim, heartbeat, retry с exponential backoff и восстановлением после падения воркера (stale lease recovery через `SKIP LOCKED`).

### Структура проекта
```text
nat_result_aggregator/
├── app/
│   ├── main.py                  # FastAPI (API)
│   ├── worker/main.py           # Точка входа durable aggregation worker
│   ├── core/                    # Config, logging, DB managers (Informix + PostgreSQL)
│   ├── features/
│   │   ├── auth/                # User JWT + service account dependencies
│   │   ├── spin/                # Эндпоинты /spin/* и адаптер Informix
│   │   └── aggregation/         # Эндпоинты и логика /aggregation/*
│   │       ├── router.py        # notify, match-spin, status, queue, debug
│   │       ├── service.py       # Оркестрация: download / match / finalize
│   │       ├── aggregator.py    # Merge CSV, sanitize, split >300 MB
│   │       ├── processing.py    # Точки входа для worker (aggregation vs spin_match)
│   │       ├── worker.py        # Claim, heartbeat loop, retry logic
│   │       ├── queue_repository.py # Атомарные операции с БД для очереди
│   │       ├── client.py        # NAT HTTP download (httpx)
│   │       ├── errors.py        # Маппинг технических ошибок в user-facing сообщения
│   │       └── models.py        # SQLAlchemy модели AggregationTask и QueueEntry
│   ├── adapters/informix_adapter.py # Логика запросов к SPIN3 (партиции, JOIN)
│   └── models/main_service/     # SQLAlchemy модели NatIntake, NatBatch, NatTask
├── .env.example
├── docker-compose.real.yml      # Определение сервисов spin_service и spin_worker
├── Dockerfile
├── pyproject.toml
└── README.md
```

---

## Конфигурация

Шаблон: `.env.example`. Локально обычно копируют в `.env.real` (не коммитить в git).
Префикс приложения: `NAT_RESULT_AGGREGATOR_APP_*`.

| Переменная | Описание | Обязательна |
|------------|----------|-------------|
| `NAT_RESULT_AGGREGATOR_APP_HOST` | Хост Uvicorn (default `0.0.0.0`) | ❌ |
| `NAT_RESULT_AGGREGATOR_APP_PORT` | Порт в контейнере (default `8002`) | ❌ |
| `NAT_RESULT_AGGREGATOR_APP_RELOAD` | Включить hot-reload (default `false`) | ❌ |
| `LOG_LEVEL` | `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL` | ❌ |
| `INFORMIX_URL` | Полный JDBC connection string | ✅* |
| `INFORMIX_HOST` / `PORT` / `DATABASE` / `USER` / `PASSWORD` | Альтернатива INFORMIX_URL (собирается в строку) | ✅* |
| `INFORMIX_SERVER_NAME` | Informix server name (default `informix`) | ❌ |
| `INFORMIX_POOL_ENABLED` | `true` — bounded-пул соединений; `false` — одно соединение под coarse-lock (консервативный режим) | ❌ (default `true`) |
| `INFORMIX_POOL_SIZE` | Жёсткий лимит живых соединений пула (default `5`) | ❌ |
| `INFORMIX_POOL_RECYCLE` | Возраст (с) после которого соединение пересоздаётся (default `3600`) | ❌ |
| `INFORMIX_POOL_BORROW_TIMEOUT` | Ожидание свободного соединения при исчерпании пула, с (default `5`) | ❌ |
| `INFORMIX_POOL_VALIDATE_IDLE_SECONDS` | Валидация при выдаче только если соединение простаивало дольше (с); горячие доверяются (default `5`) | ❌ |
| `INFORMIX_CONTIME` | `INFORMIXCONTIME`: таймаут connect и блокирующих socket-операций, с (default `120`) | ❌ |
| `INFORMIX_CONRETRY` | `INFORMIXCONRETRY`: доп. попытки connect (default `1`) | ❌ |
| `INFORMIX_SOC_KEEPALIVE` | TCP keepalive против idle-разрывов (default `true`) | ❌ |
| `INFORMIX_LOCK_MODE_WAIT` | Ожидание блокировок, с: `0`=не ждать, `nn`=ждать nn (default `10`) | ❌ |
| `SPIN_TEST_MODE` | `true` — форсирует 2025 год в lookup-таблицах адаптера | ❌ |
| `DB_URL` **или** `MAIN_DB_*` | PostgreSQL основного сервиса (asyncpg) | ✅ |
| `KEYCLOAK_ENABLED` | `false` — отключает JWT проверки (для local dev) | ❌ (default `true`) |
| `KEYCLOAK_URL` / `REALM` / `CLIENT_ID` / `CLIENT_SECRET` | Backend client конфигурация | ✅ если Keycloak вкл. |
| `KEYCLOAK_SWAGGER_CLIENT_ID` / `KEYCLOAK_SWAGGER_BASE_URL` | Swagger OAuth2 конфигурация | ✅ если Keycloak вкл. |
| `BATCH_NOTIFY_CLIENT_ID` | Ожидаемый `azp` (authorized party) service account | ❌ (default `nat_batch_notify_worker_client`) |
| `NAT_RESULT_AGGREGATOR_ENABLE_TEST_FILES` | `true` — монтирует `/app/data/test_files` на `/test-files` | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_POLL_INTERVAL_SECONDS` | Интервал опроса очереди воркером (default `2.0`) | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_HEARTBEAT_INTERVAL_SECONDS` | Интервал обновления heartbeat lease (default `30.0`) | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_LEASE_SECONDS` | Таймаут lease (default `120.0`). **Должен быть > heartbeat** | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_MAX_ATTEMPTS` | Макс. попыток выполнения задачи (default `3`) | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_BACKOFF_BASE_SECONDS` | Базовая задержка retry (default `60.0`) | ❌ |
| `NAT_RESULT_AGGREGATOR_WORKER_MAX_BACKOFF_SECONDS` | Потолок exponential backoff (default `900.0`) | ❌ |

> \* Либо одна переменная `INFORMIX_URL`, либо набор `INFORMIX_*` переменных. Pydantic валидирует это при старте и выбросит ошибку, если конфигурация неполная.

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
| `spin_backend_real` (`spin_service`) | FastAPI API, принимает запросы, управляет состоянием задач. |
| `spin_worker_real` (`spin_worker`) | Durable worker: `python -m app.worker.main`. **Обязателен** для фактической обработки очередей. |

Оба сервиса используют один `Dockerfile` и общий volume `aggregated/`.

### Сети
| Сеть | Назначение |
|------|------------|
| `app_network` | Внутренняя связь между сервисами. |
| `nat_shared_network` (external) | Доступ к `app_db` и воркерам основного сервиса. |
| `nat_request_intake_keycloak_network` (external) | Доступ к Keycloak (alias `keycloak_network`). |

### Тома
| Контейнер | Хост | Назначение |
|-----------|------|------------|
| `/app/data/aggregated` | `./app/data/aggregated` | Aggregated + SPIN output. **Shared с main** для manual upload. Убедитесь, что у контейнеров есть права на запись в эту директорию. |

---

## API Reference

### Уровни доступа
| Уровень | Эндпоинты | Требование |
|---------|-----------|------------|
| Публичные | `/`, `/health`, `/spin/health`, `/docs`, `/openapi.json` | Без токена |
| User JWT | `/spin/sessions/*`, `/spin/debug/*`, `/aggregation/debug/*`, `/aggregation/queue` | `Authorization: Bearer <JWT>` |
| Service account | `/aggregation/notify`, `/aggregation/match-spin`, `/aggregation/status/{id}` | JWT + `azp=BATCH_NOTIFY_CLIENT_ID` + роль `service:batch-notify` |

---

### Health
```http
GET /health
```
Liveness проба контейнера (используется в HEALTHCHECK): `200` — `{"status":"ok"}`,
пока процесс жив. Не зависит от Informix.

```http
GET /spin/health
```
Readiness по Informix: `200` — `{"status":"ok","database":"connected"}` |
`503` — БД Informix недоступна. При обрыве соединения менеджер переподключается
автоматически (короткий бюджет попыток в request-пути).

#### Управление соединениями
Запросы адаптера используют **bounded-пул** JDBC-соединений (`INFORMIX_POOL_SIZE`):
эксклюзивная выдача на время запроса, валидация «остывших» соединений при выдаче,
пересоздание мёртвых, recycle по возрасту. `/spin/health` работает на **выделенном
probe-соединении** вне пула, поэтому длинные запросы не задерживают healthcheck.
Сетевые зависания ограничены `INFORMIXCONTIME`, idle-разрывы смягчены keepalive.
`INFORMIX_POOL_ENABLED=false` переключает запросы на одно соединение под coarse-lock.
Ошибки запросов пробрасываются (не маскируются под «пустой результат»).

---

### Поиск сессий SPIN3
> Требует User JWT.

| Endpoint | Описание |
|----------|----------|
| `GET /spin/sessions/mac_op?mac=` | MAC, текущий день |
| `GET /spin/sessions/login_op?login=` | Логин, текущий день |
| `GET /spin/sessions/ip_op?ip=` | IP, текущий день |
| `GET /spin/sessions/login_inf?login=&date_from=&date_to=` | Логин + диапазон дат (мульти-партиционный запрос) |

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
| `force=true` | Сбрасывает статус задачи и записи очереди (`attempt_count=0`, `status=pending`), позволяя перезапустить обработку с начала. |

`202 Accepted`:
```json
{
  "batch_id": "...",
  "status": "pending",
  "status_url": "/aggregation/status/...",
  "message": "Task accepted by the durable processing queue."
}
```

#### `POST /aggregation/match-spin`
Ставит задачу типа `spin_match` в очередь. Download/агрегация NAT **не** выполняются — только split (если файл >300 MB) и SPIN matching.

```http
POST /aggregation/match-spin?force=false
Content-Type: application/json

{"batch_id": "33333333-3333-3333-3333-333333333333"}
```
**Предусловия** (делает основной сервис) — см. [контракт](#контракт-manual-upload-match-spin).

| Ответ | Когда |
|-------|--------|
| `202` | Задача принята / уже в очереди |
| `404` | Нет `AggregationTask` для данного `batch_id` |
| `400` | В `output_files` задачи нет `aggregated_path` |

#### `GET /aggregation/status/{batch_id}`
Возвращает сводный статус из `AggregationTask` и `AggregationQueueEntry`.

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
При ошибке добавляется поле `"error": "..."` (локализованное сообщение из `errors.py`).

##### Статусы AggregationTask
| Статус | Описание |
|--------|----------|
| `pending` | Создана / ждёт старта воркера |
| `downloading` | Скачивание NAT (только `processing_type=aggregation`) |
| `aggregating` | Merge CSV (только aggregation) |
| `matching_spin` | Сопоставление с Informix (батчами по 100 записей) |
| `completed` | Готово; смотреть `output_files[].spin_matched_path` |
| `failed` | Ошибка; смотреть `error` |

---

#### Debug / очередь
> Требует User JWT.

| Endpoint | Описание |
|----------|----------|
| `GET /aggregation/debug/main-db` | Проверка PG + sample completed NatTask |
| `GET /aggregation/debug/batches` | Последние 10 NatBatch с их задачами |
| `GET /aggregation/queue` | Просмотр `aggregation_queue` (фильтр `?status=pending|processing|failed`) |
| `GET /spin/debug/*` | Диагностика Informix (список БД, sample logins, raw records) |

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

    SW->>Q: claim + heartbeat loop
    SW->>NAT: download file_url
    SW->>SW: aggregate / sanitize / split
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

---

## Контракт manual upload (match-spin)

Основной сервис **обязан** выполнить следующие шаги перед вызовом API:
1. Принимает файл от пользователя и валидирует его.
2. Кладёт его в общий каталог `/app/data/aggregated/` (host path: `./app/data/aggregated`).
3. Создаёт фиктивный `NatBatch` (и связанные сущности по правилам main).
4. Создаёт `AggregationTask` с предзаполненными путями:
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
- Формат файла должен строго соответствовать формату агрегированного NAT CSV (6 или 8 полей, разделитель `;`).
- `aggregated_path` должен лежать **строго внутри** `/app/data/aggregated` (иначе будет `400 Bad Request` с ошибкой `Path is outside output directory`).
- Отдельного поля `input_path` нет: входные пути берутся из `output_files[].aggregated_path`.
- После успешного SPIN в тех же элементах массива заполняется `spin_matched_path`.
- Если был выполнен split большого файла, `output_files` перезаписывается списком part-файлов **до** начала matching, чтобы при падении воркера пути не потерялись.

Повторный прогон: `POST /aggregation/match-spin?force=true`.

---

## Polling статуса

| Этап | Рекомендуемый интервал опроса |
|------|-------------------------------|
| Сразу после notify / match-spin | 2–5 с |
| `downloading` / `aggregating` | 5–10 с |
| `matching_spin` (долгий этап) | 10–30 с |
| `completed` / `failed` | Остановить опрос |

Прогресс matching: смотреть поля `matched_count` / `total_to_match`. Отдельного поля `progress_percent` нет.

### PowerShell
```powershell
$batchId = "22222222-2222-2222-2222-222222222222"
$token = $env:TOKEN

while ($true) {
    $resp = Invoke-RestMethod -Headers @{ Authorization = "Bearer $token" } `
      -Uri "http://localhost:8006/aggregation/status/$batchId"

    Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $($resp.status) | matched $($resp.matched_count)/$($resp.total_to_match)"

    if ($resp.status -in @('completed', 'failed')) {
        $resp.output_files | ConvertTo-Json -Depth 5
        if ($resp.error) { Write-Host "Error: $($resp.error)" -ForegroundColor Red }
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
  STATUS=$(curl -s -H "Authorization: Bearer $TOKEN" \
    "http://localhost:8006/aggregation/status/$BATCH_ID" | jq -r '.status')
  
  curl -s -H "Authorization: Bearer $TOKEN" \
    "http://localhost:8006/aggregation/status/$BATCH_ID" | jq '{status, matched_count, total_to_match, output_files, error}'
    
  [[ "$STATUS" == "completed" || "$STATUS" == "failed" ]] && break
  sleep 10
done
```

---

## Формат файлов

### Вход (NAT / manual)
**8 полей (продакшен NAT):**
Индексы IP-полей для валидации (0-based): `1` (internal), `2` (external), `5` (resource).
```csv
2026-02-07 16:06:27;"100.123.9.191";"37.214.67.192";42980;2886;"159.138.88.58";5223;"7"
```

**6 полей (тестовый/упрощённый):**
Индексы IP-полей для валидации (0-based): `2` (internal), `3` (external), `4` (resource).
```csv
start/19.05.2026 00:00:00;19.05.2026 23:59:59;10.20.30.41;178.124.10.56;1.1.1.1;"1"
```
*Агрегатор автоматически удаляет префиксы `start/` или `START/` из первой колонки.*

### После агрегации
- Имя: `aggregated_{batch_id}_{YYYYMMDD_HHMMSS}.csv`
- Кодировка: `utf-8-sig` (с BOM для корректного открытия в Excel).
- Без заголовка; пустые IP-поля заменяются на строку `"0"`.
- Если размер > 300 MB → разбивается на `..._part01.csv`, `..._part02.csv` и т.д. (в кодировке `cp1251`), исходный файл удаляется.

### Итог SPIN
- Имя: `{stem}_spin_matched.csv` (замена `.csv` на `_spin_matched.csv` в имени каждого part-файла).
- Кодировка: `cp1251`.
- Формат: `login;framed_ip;timestamp;status_type;station_id;region;`
```csv
220101630290003@beltel.by;100.112.24.162;08.05.2026 23:03:47;Start;F063F9A0644E;6;
```

| Поле | Источник |
|------|----------|
| `login`, `framed_ip`, `timestamp`, `status_type`, `station_id` | Извлечено из SPIN3 |
| `region` | Исходный NAT/manual файл (не из SPIN, передаётся как есть) |

---

## Интеграция с основным сервисом

### NAT: notify worker
1. Воркер основного сервиса выбирает `NatBatch` с `notified_at IS NULL`.
2. Делает `POST /aggregation/notify` + service token.
3. При получении `202` выставляет `notified_at = NOW()` в основном сервисе (защита от дублей).
4. (Опционально) начинает polling `/status` и забирает `spin_matched_path` из `output_files` по завершении.

Принудительный перезапуск:
```bash
curl -X POST "http://localhost:8006/aggregation/notify?force=true" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"batch_id":"..."}'
```

### Manual upload
См. [контракт](#контракт-manual-upload-match-spin). Upload файла и создание task — зона **основного сервиса**; этот сервис только матчит по уже известному пути. Общий volume `aggregated/` обязателен для обоих контейнеров.

---

## Аутентификация (Keycloak)

Используется тот же realm, что и у `nat_request_intake`.

| Объект | Значение |
|--------|----------|
| Backend client | `nat_result_aggregator_client` |
| Service client | `nat_batch_notify_worker_client` |
| Роль | `service:batch-notify` |
| Dev mode | `KEYCLOAK_ENABLED=false` (в `.env`) |

Получение токена для service account:
```bash
curl -X POST "http://localhost:8080/realms/fastapi_keycloak_integration_realm/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=nat_batch_notify_worker_client" \
  -d "client_secret=<worker_secret>"
```

---

## Отладка

### Полезные команды
```bash
# JWT debug (при KEYCLOAK_ENABLED=true)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8006/aggregation/debug/main-db
curl -H "Authorization: Bearer $TOKEN" http://localhost:8006/aggregation/debug/batches
curl -H "Authorization: Bearer $TOKEN" http://localhost:8006/aggregation/queue

# Проверка файлов
ls -lh ./app/data/aggregated/

# Логи сервисов
docker logs -f spin_backend_real
docker logs -f spin_worker_real

# Прямые запросы к БД очереди
docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT nat_batch_id, status, matched_count, total_to_match, output_files
   FROM aggregation_tasks ORDER BY created_at DESC LIMIT 10;"

docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT nat_batch_id, processing_type, status, attempt_count, worker_id, error_message
   FROM aggregation_queue ORDER BY created_at DESC LIMIT 10;"

# Тестовый файл >300 МБ для проверки разбиения генерируется любым CSV-генератором
# (в репозитории нет готовой утилиты); формат — 6 или 8 полей, разделитель ';'.
```

### Глубокая логика SPIN matching (для разработчика)
Адаптер `InformixSPINAdapter` реализует точную логику выбора партиций (метод `_get_lookup_tables_for_record`), зависящую от даты записи и текущей даты:
1. **Wi-Fi (`region=8`)**: Всегда используется только месячная таблица `wifi_{год}:sb_m{месяц}`.
2. **Архивные годы**: Если год записи < текущего года, используется `spin_3_{год}:sb_m{месяц}`.
3. **День записи $\ge$ 6 и текущий месяц**: Используются 6 дневных таблиц назад, включая день записи (`o_spin_3:sb_d{DD}` ... `sb_d{DD-5}`).
4. **День записи $\ge$ 6 и другой месяц**: Используется одна месячная таблица месяца записи (`spin_3_{год}:sb_m{месяц}`).
5. **Сегодня 1–5 число**: Используются дневные таблицы от дня записи до 1-го числа, плюс месячная таблица предыдущего месяца (для захвата сессий, перешедших через месяц).

При поиске сессии по IP+timestamp выполняется **один оптимизированный SQL-запрос** на каждую целевую таблицу, который ищет:
- Либо последнюю сессию `Start` с `timestamp <= target` (в пределах 6 дней).
- Либо первую сессию `Stop` с `timestamp >= target` (в пределах 6 дней).
Приоритет всегда отдаётся найденному `Start`. Запросы выполняются батчами по 100 записей.

### Алгоритм Retry воркера
Воркер использует метод `is_transient_error` для классификации сбоев:
- **Фатальные ошибки (немедленный `failed`)**: `FileNotFoundError`, `PermissionError`, `ValueError` (например, невалидный CSV, путь вне директории `/app/data/aggregated`, отсутствие валидных строк). Повтор не имеет смысла.
- **Транзитные ошибки (retry)**: Таймауты, ошибки сети (`httpx.HTTPError`), сбои подключения к Informix. Воркер сделает до `WORKER_MAX_ATTEMPTS` попыток с увеличивающейся задержкой (`base * 2^(attempt-1)`, макс. `WORKER_MAX_BACKOFF_SECONDS`).

### Force-перезапуск и downstream (ASSOMI)

`?force=true` на `/aggregation/notify` и `/aggregation/match-spin` сбрасывает
бизнес-статус и счётчики `AggregationTask` и обнуляет `spin_matched_path` в
`output_files`. Это отладочный инструмент. Каскадного сброса downstream нет:

- ASSOMI-задача основного сервиса остаётся в прежнем статусе и не пересоздаётся
  (`ensure_pending` идемпотентен по `aggregation_task_id`);
- итоговое письмо не переотправляется (`result_emailed_at` уже установлен).

После force-перезапуска SPIN обогащение ASSOMI может относиться к прежнему
прогону. Расхождение видно в мониторинге основного сервиса по
`assomi.spin_written_matches_input = false` (T ASSOMI ≠ W SPIN).

### Типичные проблемы
| Проблема | Причина и решение |
|----------|-------------------|
| `401` на всех эндпоинтах | Токен невалиден или `KEYCLOAK_ENABLED=true` без настроенного Keycloak. Для local dev установите `false`. |
| `401`/`403` на notify/match-spin | В токене `azp` не равен `BATCH_NOTIFY_CLIENT_ID` или отсутствует роль `service:batch-notify`. |
| `400` на match-spin | Основной сервис не создал `AggregationTask` или не указал `aggregated_path` в `output_files`. |
| `Path is outside output directory` | Путь в `aggregated_path` не начинается с `/app/data/aggregated`. |
| `matched_count = 0` | Нет сессий в SPIN3 за указанный период; включен `SPIN_TEST_MODE` при реальных данных; или неверно определен `region` (особенно для Wi-Fi). |
| Задача висит в `pending` | Контейнер `spin_worker` не запущен или упал. Проверьте `docker ps`. |
| Задача зависла в `processing` | Воркер упал без graceful shutdown. Через `WORKER_LEASE_SECONDS` (по умолчанию 120с) задача автоматически вернется в `pending` (stale lease recovery). Можно форсировать через `?force=true`. |