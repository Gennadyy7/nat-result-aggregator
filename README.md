# 📦 SPIN Service

[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115.0-green.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/docker-✓-2496ed.svg)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-16-336791.svg)](https://www.postgresql.org/)
[![Informix](https://img.shields.io/badge/informix-JDBC-orange.svg)](https://www.ibm.com/products/informix)

> Микросервис для работы с БД SPIN3 (Informix), агрегации результатов NAT и сопоставления их с RADIUS-сессиями.

---

## 📋 Оглавление

- [🎯 Назначение](#-назначение)
- [🚀 Быстрый старт](#-быстрый-старт)
- [🏗 Архитектура](#-архитектура)
- [⚙️ Конфигурация](#️-конфигурация)
- [🐳 Docker](#-docker)
- [🔌 API Reference](#-api-reference)
- [🔄 Пайплайн агрегации и SPIN matching](#-пайплайн-агрегации-и-spin-matching)
- [📈 Polling и прогресс](#-polling-и-прогресс)
- [📄 Формат файлов](#-формат-файлов)
- [🔗 Интеграция с основным сервисом](#-интеграция-с-основным-сервисом)
- [🔐 Аутентификация (Keycloak)](#-аутентификация-keycloak)
- [🛠 Отладка](#-отладка)

---

## 🎯 Назначение

**SPIN Service** выполняет три ключевые функции:

### 1️⃣ Доступ к БД SPIN3 (Informix)
REST API для поиска RADIUS-сессий по:
- 🔹 Логину (`/spin/sessions/login_op`, `/spin/sessions/login_inf`)
- 🔹 MAC-адресу (`/spin/sessions/mac_op`)
- 🔹 IP-адресу (`/spin/sessions/ip_op`)

Поддерживает партиционированные таблицы Informix (дневные `sb_d*` и месячные `sb_m*`).

### 2️⃣ Агрегация результатов NAT
Принимает уведомления от основного сервиса, скачивает файлы результатов, объединяет их в единый CSV и сохраняет для дальнейшей обработки.

### 3️⃣ Сопоставление с сессиями SPIN3 (новая функциональность)
Автоматически обогащает агрегированный NAT-файл данными из SPIN3: для каждой записи с IP+timestamp находит соответствующую RADIUS-сессию (Start/Stop) и добавляет логин пользователя, MAC-адрес оборудования и регион. Результат — итоговый файл в формате SPIN.

```mermaid
graph LR
    A[Основной сервис] -->|POST /notify| B[SPIN Service]
    B -->|1. Скачивает файлы| C[NAT API]
    B -->|2. Агрегирует| D[CSV]
    B -->|3. SPIN matching| E[Informix SPIN3]
    E -->|login, MAC, region| B
    B -->|Итоговый CSV| F[Файловая система]
    B -->|202 Accepted + status URL| A
    A -->|GET /status/{id}| B
```

---

## 🚀 Быстрый старт

### 1. Клонирование и настройка

```bash
git clone <repository-url>
cd nat_result_aggregator

cp .env.example .env.real
# Отредактировать переменные под вашу среду (включая KEYCLOAK_*)
```

### 2. Запуск через Docker Compose

```bash
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build
docker compose ps
docker compose logs -f spin_service
```

### 3. Проверка работоспособности

```bash
# Health check (публичный, без токена)
curl http://localhost:8004/spin/health
# → {"status":"ok","database":"connected"}

# Проверка подключения к БД основного сервиса (требует JWT)
curl -H "Authorization: Bearer <access_token>" \
  http://localhost:8004/aggregation/debug/main-db
```

### 4. Тестовая агрегация с SPIN matching

```bash
# 1. Запустить агрегацию (требует service account токен)
curl -X POST http://localhost:8004/aggregation/notify \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "22222222-2222-2222-2222-222222222222"}'
# → 202 Accepted

# 2. Опросить статус (тот же service account)
curl -H "Authorization: Bearer <service_account_token>" \
  http://localhost:8004/aggregation/status/22222222-2222-2222-2222-222222222222
# → {"status":"processing","progress_percent":79,"matched_count":2100,...}
# → ...
# → {"status":"completed","progress_percent":100,"output_file":"/app/data/aggregated/..._spin_matched.csv",...}

# 3. Проверить результат
cat ./app/data/aggregated/*_spin_matched.csv
```

---

## 🏗 Архитектура

```
┌─────────────────────────────────────────────────────────────────┐
│                        SPIN Service                              │
│  ┌─────────────────────┐  ┌──────────────────────────────────┐ │
│  │ Informix Adapter    │  │ Aggregation Module               │ │
│  │ • 4 режима поиска   │  │ • Download → Aggregate → Match   │ │
│  │ • SPIN3 matching    │  │ • BackgroundTasks + polling      │ │
│  └─────────────────────┘  └──────────────────────────────────┘ │
│           │                            │                         │
│           ▼                            ▼                         │
│  ┌─────────────────────┐  ┌──────────────────────────────────┐ │
│  │ Informix JDBC       │  │ PostgreSQL (asyncpg)             │ │
│  │ (jaydebeapi)        │  │ • aggregation_tasks              │ │
│  │                     │  │ • progress tracking              │ │
│  └─────────────────────┘  └──────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────┘
                              │
         ┌────────────────────┼────────────────────┐
         ▼                    ▼                    ▼
┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐
│ Основной сервис │ │ NAT API         │ │ Файловая система│
│ (PostgreSQL)    │ │ (внешний)       │ │ (CSV output)    │
└─────────────────┘ └─────────────────┘ └─────────────────┘
         │
         ▼
┌─────────────────┐
│ Keycloak        │  ← JWT-валидация (общий realm с nat_request_intake)
└─────────────────┘
```

### Структура проекта

```
nat_result_aggregator/
├── app/
│   ├── main.py                  # Точка входа FastAPI
│   ├── core/
│   │   ├── config.py            # Настройки (pydantic-settings)
│   │   ├── keycloak.py          # Конфигурация Keycloak middleware
│   │   ├── database.py          # Менеджер Informix (jaydebeapi)
│   │   ├── database_main.py     # Менеджер PostgreSQL (asyncpg)
│   │   └── logging.py           # Настройка логирования
│   ├── features/
│   │   ├── auth/                # Аутентификация (User, service deps)
│   │   │   ├── schemas.py
│   │   │   ├── dependencies.py
│   │   │   ├── service_auth.py
│   │   │   └── constants.py
│   │   ├── spin/                # Эндпоинты для работы с Informix
│   │   │   ├── router.py
│   │   │   ├── service.py
│   │   │   └── schemas.py
│   │   └── aggregation/         # Модуль агрегации и SPIN matching
│   │       ├── router.py        # /notify, /status/{id}, /debug/*
│   │       ├── service.py       # AggregationService
│   │       ├── aggregator.py    # CSV-агрегация
│   │       ├── client.py        # HTTP-клиент для NAT API
│   │       └── models.py        # SQLAlchemy модель AggregationTask
│   ├── adapters/
│   │   └── informix_adapter.py  # Адаптер для SPIN3 (4 режима + batch matching)
│   └── models/
│       └── main_service/        # Модели БД основного сервиса
│           ├── models.py        # NatIntake, NatBatch, NatTask
│           └── constants.py     # Enum: NatTaskStatus, InputColumnName
├── scripts/
│   └── init_db.sql              # Схема БД (включая aggregation_tasks)
├── app/data/
│   ├── test_files/              # Входные тестовые файлы
│   └── aggregated/              # Выходные CSV-файлы
├── tests/
│   └── test_service_auth.py     # Unit-тесты проверки service account
├── .env.example                 # Шаблон переменных окружения
├── .env.real                    # Переменные окружения (локально, не в git)
├── docker-compose.real.yml      # Конфигурация Docker
├── Dockerfile                   # Multi-stage сборка
├── pyproject.toml               # Зависимости Python (Poetry)
└── README.md                    # Эта документация
```

---

## ⚙️ Конфигурация

### Файл `.env.real`

```ini
# === Общие настройки приложения ===
APP_HOST=0.0.0.0
APP_PORT=8002
APP_RELOAD=false
LOG_LEVEL=INFO

# === Informix SPIN3 (основная БД) ===
INFORMIX_HOST=10.247.221.113
INFORMIX_PORT=9088
INFORMIX_DATABASE=spin_3_2025
INFORMIX_USER=informix
INFORMIX_PASSWORD=informix
INFORMIX_SERVER_NAME=ids_info3

# === PostgreSQL основного сервиса ===
MAIN_DB_HOST=app_db
MAIN_DB_PORT=5432
MAIN_DB_NAME=app_db
MAIN_DB_USER=app_user
MAIN_DB_PASSWORD=apppasswordexample777

# === NAT API (внешний сервис) ===
NAT_API_BASE_URL=https://nat-api.example.com
NAT_API_USER=operator@example.com
NAT_API_TIMEOUT_SEC=15.0

# === Keycloak (тот же realm, что и nat_request_intake) ===
KEYCLOAK_URL=http://keycloak_service:8080
KEYCLOAK_REALM=fastapi_keycloak_integration_realm
KEYCLOAK_CLIENT_ID=nat_result_aggregator_client
KEYCLOAK_CLIENT_SECRET=your-aggregator-client-secret

KEYCLOAK_SWAGGER_CLIENT_ID=fastapi_keycloak_integration_swagger_client
KEYCLOAK_SWAGGER_BASE_URL=http://localhost:8080

BATCH_NOTIFY_CLIENT_ID=nat_batch_notify_worker_client
```

### Переменные окружения

| Переменная | Описание | Пример | Обязательна |
|------------|----------|--------|-------------|
| `APP_HOST` | Хост для запуска Uvicorn | `0.0.0.0` | ❌ (default) |
| `APP_PORT` | Порт приложения (внутри контейнера) | `8002` | ❌ (default) |
| `LOG_LEVEL` | Уровень логирования | `DEBUG`, `INFO`, `ERROR` | ❌ (default: `INFO`) |
| `INFORMIX_HOST` | Хост Informix SPIN3 | `10.247.221.113` | ✅* |
| `INFORMIX_PORT` | Порт Informix | `9088` | ✅* |
| `INFORMIX_DATABASE` | Имя БД Informix | `spin_3_2025` | ✅* |
| `INFORMIX_USER` | Пользователь Informix | `informix` | ✅* |
| `INFORMIX_PASSWORD` | Пароль Informix | `informix` | ✅* |
| `INFORMIX_SERVER_NAME` | Имя сервера Informix | `ids_info3` | ❌ (default) |
| `MAIN_DB_HOST` | Хост PostgreSQL основного сервиса | `app_db` | ✅ |
| `MAIN_DB_PORT` | Порт PostgreSQL | `5432` | ❌ (default) |
| `MAIN_DB_NAME` | Имя БД PostgreSQL | `app_db` | ✅ |
| `MAIN_DB_USER` | Пользователь PostgreSQL | `app_user` | ✅ |
| `MAIN_DB_PASSWORD` | Пароль PostgreSQL | `apppasswordexample777` | ✅ |
| `NAT_API_BASE_URL` | Базовый URL внешнего NAT API | `https://nat-api.example.com` | ✅ |
| `NAT_API_USER` | Пользователь для NAT API | `operator@example.com` | ✅ |
| `NAT_API_TIMEOUT_SEC` | Таймаут запросов к NAT API | `15.0` | ❌ (default) |
| `KEYCLOAK_URL` | URL Keycloak (внутри Docker-сети) | `http://keycloak_service:8080` | ✅ |
| `KEYCLOAK_REALM` | Realm Keycloak | `fastapi_keycloak_integration_realm` | ✅ |
| `KEYCLOAK_CLIENT_ID` | Client ID backend-сервиса | `nat_result_aggregator_client` | ✅ |
| `KEYCLOAK_CLIENT_SECRET` | Secret backend client | `your-aggregator-client-secret` | ✅ |
| `KEYCLOAK_SWAGGER_CLIENT_ID` | Public client для Swagger OAuth | `fastapi_keycloak_integration_swagger_client` | ✅ |
| `KEYCLOAK_SWAGGER_BASE_URL` | Внешний URL Keycloak для Swagger | `http://localhost:8080` | ✅ |
| `BATCH_NOTIFY_CLIENT_ID` | Ожидаемый `azp` service account воркера | `nat_batch_notify_worker_client` | ❌ (default) |

> \* *Можно заменить одной переменной `INFORMIX_URL` с полным JDBC-connection string.*

---

## 🐳 Docker

### Сборка и запуск

```bash
# Сборка и запуск в фоне
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build

# Просмотр логов
docker compose -f docker-compose.real.yml logs -f spin_service

# Остановка
docker compose -f docker-compose.real.yml down

# Полная очистка (удаляет volumes!)
docker compose -f docker-compose.real.yml down -v --remove-orphans
```

### Сетевая конфигурация

Сервис подключается к двум сетям:

| Сеть | Назначение |
|------|------------|
| `app_network` | Внутренняя сеть (изоляция) |
| `nat_shared_network` | **Общая сеть** с основным сервисом для доступа к `app_db` и взаимодействия с `nat_batch_notify_worker_service` |
| `nat_request_intake_keycloak_network` | **Сеть Keycloak** intake — доступ к `keycloak_service:8080` |

> Сеть `keycloak_network` в compose-файле ссылается на `nat_request_intake_keycloak_network`. Keycloak должен быть запущен в intake (`container_name: keycloak_service`).

### Монтирование томов

| Путь в контейнере | Путь на хосте | Назначение |
|-------------------|---------------|------------|
| `/app/data/test_files` | `./app/data/test_files` | Входные файлы для агрегации |
| `/app/data/aggregated` | `./app/data/aggregated` | Выходные CSV-файлы |

### Healthcheck

```yaml
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8002/spin/health || exit 1
```

---

## 🔌 API Reference

### Уровни доступа

| Уровень | Эндпоинты | Требование |
|---------|-----------|------------|
| Публичные | `/`, `/spin/health`, `/docs`, `/openapi.json` | Без токена |
| Аутентифицированные | `/spin/sessions/*`, `/spin/debug/*`, `/aggregation/debug/*` | `Authorization: Bearer <JWT>` |
| Service account | `POST /aggregation/notify`, `GET /aggregation/status/{id}` | JWT + `azp=BATCH_NOTIFY_CLIENT_ID` + роль `service:batch-notify` |

При отсутствии или невалидном токене — **401 Unauthorized**.

Swagger UI (`/docs`) поддерживает OAuth2 login через Keycloak.

---

### 🟢 Health Check

```http
GET /spin/health
```

**Ответ:**
```json
{"status": "ok", "database": "connected"}
```
**Коды:** `200 OK` | `503 Service Unavailable`

---

### 🔍 Поиск сессий в SPIN3 (Informix)

> **Требует JWT** в заголовке `Authorization: Bearer <token>`.

#### Режим `mac_op` — поиск по MAC за текущий день
```http
GET /spin/sessions/mac_op?mac=00:11:22:33:44:55
```

#### Режим `login_op` — поиск по логину за текущий день
```http
GET /spin/sessions/login_op?login=user@example.com
```

#### Режим `ip_op` — поиск по IP за текущий день
```http
GET /spin/sessions/ip_op?ip=192.168.1.100
```

#### Режим `login_inf` — поиск по логину с диапазоном дат
```http
GET /spin/sessions/login_inf?login=user@example.com&date_from=2026-01-01T00:00:00&date_to=2026-01-31T23:59:59
```

**Ответ (массив `RadiusSession`):**
```json
[
  {
    "login": "user@example.com",
    "user_name": "Иванов Иван",
    "timestamp_start": "07.02.2026 16:06:27",
    "timestamp_stop": "07.02.2026 16:07:15",
    "session_time": 48,
    "nas_ip": "10.0.0.1",
    "framed_ip": "192.168.1.100",
    "station_id": "001122334455",
    "circuit_id": "vlan100",
    "input_octets": 1234567,
    "output_octets": 7654321
  }
]
```

---

### 📊 Агрегация NAT-файлов

> Эндпоинты `/aggregation/notify` и `/aggregation/status/{id}` доступны только service account
> `nat_batch_notify_worker_client` с ролью `service:batch-notify`.

#### Уведомление о готовности batch'а (основной эндпоинт)
```http
POST /aggregation/notify
Authorization: Bearer <service_account_token>
Content-Type: application/json

{
  "batch_id": "22222222-2222-2222-2222-222222222222"
}
```

**Параметры query:**
| Параметр | Тип | Описание |
|----------|-----|----------|
| `force` | `bool` | Если `true` — удаляет старую задачу и запускает заново (default: `false`) |

**Ответ:** `202 Accepted`
```json
{
  "batch_id": "22222222-2222-2222-2222-222222222222",
  "status": "accepted_for_processing",
  "status_url": "/aggregation/status/22222222-2222-2222-2222-222222222222",
  "message": "Processing started. Poll status endpoint for updates."
}
```

**Логика работы (асинхронная):**
1. Создаёт запись в `aggregation_tasks` со статусом `processing`
2. Возвращает `202 Accepted` **сразу** (без ожидания завершения)
3. В фоновой задаче (`BackgroundTasks`):
   - Находит `NatBatch` по `batch_id`
   - Получает все `NatTask` со `status = 30` (COMPLETED)
   - Скачивает файлы по `file_url` через `NATClient`
   - Агрегирует содержимое в CSV через `ResultAggregator`
   - **Запускает SPIN matching** — сопоставляет IP+timestamp с сессиями Informix
   - Сохраняет итоговый файл `*_spin_matched.csv` в `/app/data/aggregated/`
   - Обновляет статус в `aggregation_tasks` → `completed`

---

#### Polling статуса задачи
```http
GET /aggregation/status/{batch_id}
Authorization: Bearer <service_account_token>
```

**Ответ:**
```json
{
  "batch_id": "22222222-2222-2222-2222-222222222222",
  "status": "processing",
  "progress_percent": 79,
  "matched_count": 2100,
  "total_to_match": 3552,
  "created_at": "2026-07-02T08:30:46.123456",
  "completed_at": null
}
```

**Возможные статусы:**
| Статус | Описание |
|--------|----------|
| `pending` | Задача создана, но ещё не запущена |
| `processing` | Идёт обработка (агрегация или SPIN matching) |
| `completed` | Обработка завершена успешно, доступен `output_file` |
| `failed` | Произошла ошибка, см. `error_message` |

**Коды:** `200 OK` | `401 Unauthorized` | `404 Not Found`

---

#### Отладочные эндпоинты

> **Требуют JWT** (любой валидный пользовательский или service token).

| Endpoint | Описание |
|----------|----------|
| `GET /aggregation/debug/main-db` | Проверка подключения к PostgreSQL основного сервиса |
| `GET /aggregation/debug/batches` | Список последних NatBatch с задачами |
| `GET /spin/debug/all_databases` | Список всех БД и таблиц на Informix-сервере |
| `GET /spin/debug/sample_logins` | Примеры реальных логинов из SPIN3 |
| `GET /spin/debug/raw_sample` | Сырые данные для отладки пустых логинов |
| `GET /spin/debug/test_query` | Диагностика запроса `login_inf` с параметрами |
| `GET /spin/debug/table_schema` | Схема таблицы Informix с типами колонок |
| `GET /spin/debug/raw_full_records` | Полные записи из таблицы Informix |

---

## 🔄 Пайплайн агрегации и SPIN matching

### Общая схема

```mermaid
sequenceDiagram
    participant Client as Основной сервис
    participant API as /notify endpoint
    participant BG as Background Task
    participant NAT as NAT API
    participant PG as PostgreSQL
    participant IFX as Informix SPIN3

    Client->>API: POST /aggregation/notify {batch_id}
    API->>PG: Создать AggregationTask (processing)
    API-->>Client: 202 Accepted + status_url
    
    par Фоновая обработка
        BG->>NAT: Скачать файлы (file_url)
        NAT-->>BG: CSV content
        BG->>BG: Агрегация → aggregated_*.csv
        BG->>PG: Обновить прогресс (30-70%)
        
        loop Для каждой записи (батчами по 100)
            BG->>IFX: SELECT FIRST 1 ... WHERE framed_ip=? AND timestamp<=?
            IFX-->>BG: login, MAC, timestamp
            BG->>PG: Обновить matched_count (70-100%)
        end
        
        BG->>BG: Записать *_spin_matched.csv
        BG->>PG: Обновить статус → completed
    end
    
    loop Polling
        Client->>API: GET /status/{batch_id}
        API->>PG: SELECT AggregationTask
        API-->>Client: {status, progress_percent, matched_count, ...}
    end
```

### Логика SPIN matching

Для каждой записи из агрегированного NAT-файла (IP + timestamp):

1. **Конвертация IP** из строки (`100.112.24.162`) в число (`1686055862`)
2. **Конвертация timestamp** из `YYYY-MM-DD HH:MM:SS` в Unix-время
3. **Поиск в Informix** по партиционированным таблицам:
   - Сначала ищем **последнюю Start-сессию** с `timestamp <= target_timestamp`
   - Если не найдено — ищем **первую Stop-сессию** с `timestamp >= target_timestamp`
4. **Извлечение данных**: `login`, `framed_ip`, `timestamp`, `status_type`, `station_id`
5. **Сохранение региона** из исходной NAT-строки (не из SPIN!)
6. **Запись в итоговый файл** в формате SPIN

### Обработка edge-cases

| Ситуация | Поведение |
|----------|-----------|
| IP = `"0"` или пустой | Нормализуется в `0`, запись пропускается в выходном файле |
| Сессия не найдена в SPIN3 | Запись пропускается (не попадает в `*_spin_matched.csv`) |
| Несколько сессий для одного IP | Возвращается ближайшая по времени (Start ≤ ts или Stop ≥ ts) |
| Ошибка подключения к Informix | Задача помечается как `failed`, `error_message` содержит детали |

---

## 📈 Polling и прогресс

### Рекомендации по опросу

| Этап обработки | Интервал опроса |
|----------------|-----------------|
| Сразу после `/notify` | 2-5 сек |
| Во время агрегации (быстро) | 5-10 сек |
| Во время SPIN matching (5-10 мин) | 10-30 сек |
| После `completed` / `failed` | Остановить polling |

### Пример скрипта polling (PowerShell)

```powershell
$batchId = "22222222-2222-2222-2222-222222222222"

while ($true) {
    $resp = curl -s -m 10 -H "Authorization: Bearer $env:TOKEN" `
      "http://localhost:8004/aggregation/status/$batchId" | ConvertFrom-Json
    
    $color = switch ($resp.status) {
        'completed' { 'Green' }
        'failed'    { 'Red' }
        default     { 'Yellow' }
    }
    
    Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $($resp.status) | Progress: $($resp.progress_percent)% | Matched: $($resp.matched_count)/$($resp.total_to_match)" -ForegroundColor $color
    
    if ($resp.status -in @('completed', 'failed')) { 
        if ($resp.output_file) { Write-Host "📁 Output: $($resp.output_file)" -ForegroundColor Cyan }
        if ($resp.error)       { Write-Host "❌ Error: $($resp.error)" -ForegroundColor Red }
        break 
    }
    
    Start-Sleep -Seconds 10
}
```

### Пример скрипта polling (Bash)

```bash
BATCH_ID="22222222-2222-2222-2222-222222222222"
TOKEN="<service_account_token>"

while true; do
    STATUS=$(curl -s -H "Authorization: Bearer $TOKEN" \
      "http://localhost:8004/aggregation/status/$BATCH_ID" | jq -r '.status')
    PROGRESS=$(curl -s -H "Authorization: Bearer $TOKEN" \
      "http://localhost:8004/aggregation/status/$BATCH_ID" | jq -r '.progress_percent')
    MATCHED=$(curl -s -H "Authorization: Bearer $TOKEN" \
      "http://localhost:8004/aggregation/status/$BATCH_ID" | jq -r '.matched_count')
    
    echo "[$(date '+%H:%M:%S')] Status: $STATUS | Progress: $PROGRESS% | Matched: $MATCHED"
    
    if [[ "$STATUS" == "completed" || "$STATUS" == "failed" ]]; then
        break
    fi
    
    sleep 10
done
```

### Частота обновления прогресса

Прогресс обновляется **редко** (каждые ~1000 записей во время SPIN matching) — это компромисс между актуальностью данных и нагрузкой на PostgreSQL. Значения в `/status` могут «прыгать»: `70% → 79% → 87% → 96% → 100%`.

---

## 📄 Формат файлов

### Входные файлы (от NAT API)

Поддерживаются два формата:

#### 8-полевой формат (реальные данные NAT API)
```csv
timestamp;internal_ip;external_ip;src_port;dst_port;resource_ip;protocol?;region
2026-02-07 16:06:27;"100.123.9.191";"37.214.67.192";42980;2886;"159.138.88.58";5223;"7"
```

#### 6-полевой тестовый формат
```csv
date_from;date_to;internal_ip;external_ip;resource_ip;region
start/19.05.2026 00:00:00;19.05.2026 23:59:59;10.20.30.41;178.124.10.56;1.1.1.1;"1"
```

### Промежуточный агрегированный файл

Создаётся после скачивания и объединения всех файлов batch'а:
- Имя: `aggregated_{batch_id}_{timestamp}.csv`
- Кодировка: `UTF-8 with BOM` (`utf-8-sig`)
- Без заголовка
- Все поля очищены от кавычек, префиксов `start/` / `START/`

### Итоговый файл SPIN matching (НОВЫЙ)

Создаётся после сопоставления с Informix SPIN3:
- Имя: `aggregated_{batch_id}_{timestamp}_spin_matched.csv`
- Кодировка: `CP1251` (для совместимости с legacy-системами)
- Формат: `login;framed_ip;timestamp;status_type;station_id;region;`

**Пример:**
```csv
220101630290003@beltel.by;100.112.24.162;08.05.2026 23:03:47;Start;F063F9A0644E;6;
220100229060004@beltel.by;100.113.105.181;07.05.2026 15:59:53;Start;B8DD71DAD1B6;6;
```

| Поле | Источник |
|------|----------|
| `login` | SPIN3: `login` из Start/Stop-сессии |
| `framed_ip` | SPIN3: конвертированный из integer в `x.x.x.x` |
| `timestamp` | SPIN3: `DD.MM.YYYY HH:MM:SS` |
| `status_type` | SPIN3: `Start` или `Stop` |
| `station_id` | SPIN3: MAC-адрес оборудования |
| `region` | **NAT-файл**: последний столбец исходной строки |

### Правила обработки

| Правило | Описание |
|---------|----------|
| ✅ Удаление префиксов | `start/` / `START/` удаляются из начала строки |
| ✅ Очистка кавычек | Окружающие кавычки с полей удаляются |
| ✅ Замена пустых IP | Пустые IP-поля заменяются на `"0"` |
| ✅ Сохранение всех полей | Все поля (6 или 8) сохраняются без обрезки |
| ✅ Без заголовка | В выходных файлах **нет заголовка** |
| ✅ Graceful fallback | Неверные IP (`"0"`, пустые) не прерывают обработку |

---

## 🔗 Интеграция с основным сервисом

### Автоматический запуск агрегации

```mermaid
sequenceDiagram
    participant Main as Основной сервис
    participant Worker as nat_batch_notify_worker
    participant SPIN as SPIN Service
    
    Main->>Main: Создаёт NatBatch (notified_at=NULL)
    Worker->>Main: Опрос БД: WHERE notified_at IS NULL
    Worker->>SPIN: POST /aggregation/notify {batch_id} + Bearer token
    SPIN-->>Worker: 202 Accepted + status_url
    
    Worker->>Main: UPDATE nat_batches SET notified_at=NOW()
    
    loop Polling
        Worker->>SPIN: GET /aggregation/status/{batch_id} + Bearer token
        SPIN-->>Worker: {status, progress_percent, output_file}
    end
    
    Worker->>Worker: Скачивает итоговый файл по output_file
    Worker->>Main: Сохраняет результат
```

### Защита от повторной обработки

- Поле `NatBatch.notified_at` заполняется после успешного `202`
- Воркер больше не найдёт этот batch в выборке `WHERE notified_at IS NULL`
- Для повторного теста:
  ```sql
  UPDATE nat_batches SET notified_at = NULL WHERE id = '...';
  ```

### Принудительный перезапуск (force re-run)

Если нужно запустить агрегацию заново для уже обработанного batch'а:

```bash
curl -X POST "http://localhost:8004/aggregation/notify?force=true" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <service_account_token>" \
  -d '{"batch_id": "22222222-2222-2222-2222-222222222222"}'
```

Параметр `force=true` удаляет старую запись в `aggregation_tasks` и запускает обработку с нуля.

---

## 🔐 Аутентификация (Keycloak)

Сервис использует тот же Keycloak realm, что и `nat_request_intake`, через библиотеку `fastapi-keycloak-middleware`.

### Архитектура

```mermaid
sequenceDiagram
    participant Client as Клиент / Worker
    participant KC as Keycloak
    participant API as SPIN Service

    Client->>KC: client_credentials / password grant
    KC-->>Client: access_token (JWT)
    Client->>API: Authorization: Bearer <token>
    API->>KC: Валидация подписи (JWKS)
    API-->>Client: 200 / 401 / 403
```

### Настройка в Keycloak (один раз)

| Объект | Значение |
|--------|----------|
| Realm | `fastapi_keycloak_integration_realm` (общий с intake) |
| Backend client | `nat_result_aggregator_client` (confidential) |
| Service client | `nat_batch_notify_worker_client` |
| Service role | `service:batch-notify` (назначить client `nat_batch_notify_worker_client`) |
| Protocol mapper | Flat claim `roles` в access token (как для `service:email-poller` в intake) |

### Проверка токена вручную

```bash
# Получить service account token (client_credentials)
curl -X POST "http://localhost:8080/realms/fastapi_keycloak_integration_realm/protocol/openid-connect/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials" \
  -d "client_id=nat_batch_notify_worker_client" \
  -d "client_secret=<worker_secret>"

# Использовать access_token из ответа
export TOKEN="<access_token>"
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/debug/main-db
```

### Unit-тесты

```bash
poetry run pytest tests/ -q
```

---

## 🛠 Отладка

### Полезные команды

```bash
# Проверить подключение к БД (требует JWT)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/debug/main-db

# Посмотреть тестовые batch'и (требует JWT)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8004/aggregation/debug/batches

# Проверить доступность тестового файла
curl http://localhost:8004/test-files/file1.csv

# Посмотреть агрегированный файл
cat ./app/data/aggregated/aggregated_*.csv

# Посмотреть итоговый SPIN-файл
cat ./app/data/aggregated/*_spin_matched.csv

# Логи сервиса
docker logs -f spin_backend_real

# Подключиться к PostgreSQL основного сервиса
docker exec -it app_db psql -U app_user -d app_db

# Проверить статус задач агрегации
docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT nat_batch_id, status, progress_percent, matched_count, output_file_path FROM aggregation_tasks ORDER BY created_at DESC LIMIT 10;"

# Проверить, что batch уже обработан
docker exec -it app_db psql -U app_user -d app_db -c \
  "SELECT id, notified_at FROM nat_batches;"
```

### Типичные проблемы и решения

| Проблема | Возможная причина | Решение |
|----------|-------------------|---------|
| `401 Unauthorized` на всех эндпоинтах | Нет/просрочен токен, неверный realm | Получить новый токен через Keycloak; проверить `KEYCLOAK_*` в `.env.real` |
| `401` на `/aggregation/notify` | Неверный `azp` или нет роли `service:batch-notify` | Проверить `BATCH_NOTIFY_CLIENT_ID` и назначение роли в Keycloak |
| `/status` отвечает медленно или с `TimeoutError` | Пул соединений PostgreSQL исчерпан | Увеличить `pool_size` и `max_overflow` в `database_main.py` |
| `Invalid IPv4 address: 0` в логах | В NAT-файле есть записи с пустым IP | Уже исправлено — IP нормализуется в `0` и пропускается |
| `matched_count = 0` | В тестовой БД SPIN3 нет сессий для этих IP | Проверить `Using TEST lookup tables` в логах |
| Статус `processing` завис | Фоновая задача упала без обновления статуса | Перезапустить с `?force=true` |
| `Database (spin_3_2025) not found` | Нет прав на кросс-базовые запросы в Informix | Проверить `INFORMIX_DATABASE` в `.env` |

### Пересоздание таблицы `aggregation_tasks`

Если нужно пересоздать таблицу с новыми полями:

```bash
docker exec -it app_db psql -U app_user -d app_db << 'EOF'
DROP TABLE IF EXISTS aggregation_tasks CASCADE;
CREATE TABLE aggregation_tasks (
    id SERIAL PRIMARY KEY,
    nat_batch_id VARCHAR(255) NOT NULL UNIQUE,
    status VARCHAR(32) DEFAULT 'pending',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    completed_at TIMESTAMP WITH TIME ZONE,
    output_file_path VARCHAR(512),
    total_lines INTEGER DEFAULT 0,
    error_message TEXT,
    progress_percent INTEGER,
    matched_count INTEGER DEFAULT 0,
    total_to_match INTEGER
);
CREATE INDEX ix_agg_tasks_batch_id ON aggregation_tasks(nat_batch_id);
CREATE INDEX ix_agg_tasks_status ON aggregation_tasks(status);
EOF
```

---
