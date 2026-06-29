<<<<<<< HEAD
# 📦 SPIN Service 

[![Python](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115.0-green.svg)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/docker-✓-2496ed.svg)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-16-336791.svg)](https://www.postgresql.org/)
[![Informix](https://img.shields.io/badge/informix-JDBC-orange.svg)](https://www.ibm.com/products/informix)

> Микросервис для работы с БД SPIN3 (Informix) и агрегации результатов NAT в CSV-формат.

---

## 📋 Оглавление

- [🎯 Назначение](#-назначение)
- [🚀 Быстрый старт](#-быстрый-старт)
- [🏗 Архитектура](#-архитектура)
- [⚙️ Конфигурация](#️-конфигурация)
- [🐳 Docker](#-docker)
- [🔌 API Reference](#-api-reference)
- [📄 Формат агрегации CSV](#-формат-агрегации-csv)
- [🔄 Интеграция с основным сервисом](#-интеграция-с-основным-сервисом)
- [🛠 Отладка](#-отладка)

---

## 🎯 Назначение

**SPIN Service** выполняет две ключевые функции:

### 1️⃣ Доступ к БД SPIN3 (Informix)
REST API для поиска RADIUS-сессий по:
- 🔹 Логину (`/spin/sessions/login_op`, `/spin/sessions/login_inf`)
- 🔹 MAC-адресу (`/spin/sessions/mac_op`)
- 🔹 IP-адресу (`/spin/sessions/ip_op`)

Поддерживает партиционированные таблицы Informix (дневные `sb_d*` и месячные `sb_m*`).

### 2️⃣ Агрегация результатов NAT
Принимает уведомления от основного сервиса, скачивает файлы результатов, объединяет их в CSV и сохраняет для дальнейшей обработки.

```mermaid
graph LR
    A[Основной сервис] -->|POST /notify| B[SPIN Service]
    B -->|Скачивает файлы| C[NAT API / файловая система]
    B -->|Агрегирует| D[CSV файл]
    B -->|202 Accepted| A
```

---

## 🚀 Быстрый старт

### 1. Клонирование и настройка

```bash
# Клонировать репозиторий
git clone <repository-url>
cd nat_result_aggregator

# Создать .env.real из шаблона
cp .env.real.example .env.real
# Отредактировать переменные под вашу среду
```

### 2. Запуск через Docker Compose

```bash
# Сборка и запуск в фоне
docker compose -f docker-compose.real.yml --env-file .env.real up -d --build

# Проверить статус
docker compose ps

# Просмотр логов
docker compose logs -f spin_service
```

### 3. Проверка работоспособности

```bash
# Health check
curl http://localhost:8004/spin/health
# Ответ: {"status":"ok","database":"connected"}

# Проверка подключения к БД основного сервиса
curl http://localhost:8004/aggregation/debug/main-db
```

### 4. Тестовая агрегация

```bash
# Создать тестовые файлы
mkdir -p ./app/data/test_files
echo 'start/2026-02-07 16:06:27;"100.123.9.191";"37.214.67.192";42980;2886;"159.138.88.58";5223;"7"' > ./app/data/test_files/file1.csv

# Вставить тестовые данные в БД (см. раздел "Отладка")

# Запустить агрегацию вручную
curl -X POST http://localhost:8004/aggregation/notify \
  -H "Content-Type: application/json" \
  -d '{"batch_id": "22222222-2222-2222-2222-222222222222"}'

# Проверить результат
cat ./app/data/aggregated/aggregated_*.csv
```

---

## 🏗 Архитектура

```
┌─────────────────────────────────────────────────────────┐
│                    SPIN Service                          │
│  ┌─────────────────┐  ┌─────────────────┐              │
│  │  Informix Adapter│  │ Aggregation    │              │
│  │  (SPIN3 БД)     │  │ Module         │              │
│  └─────────────────┘  └─────────────────┘              │
│           │                    │                        │
│           ▼                    ▼                        │
│  ┌─────────────────┐  ┌─────────────────┐              │
│  │ Informix JDBC   │  │ PostgreSQL     │              │
│  │ (jaydebeapi)    │  │ (asyncpg)      │              │
│  └─────────────────┘  └─────────────────┘              │
└─────────────────────────────────────────────────────────┘
                              │
         ┌────────────────────┼────────────────────┐
         ▼                    ▼                    ▼
┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐
│ Основной сервис │ │ NAT API         │ │ Файловая система│
│ (PostgreSQL)    │ │ (внешний)       │ │ (CSV output)    │
└─────────────────┘ └─────────────────┘ └─────────────────┘
```

### Структура проекта

```
nat_result_aggregator/
├── app/
│   ├── main.py                 # Точка входа FastAPI
│   ├── core/
│   │   ├── config.py          # Настройки (pydantic-settings)
│   │   ├── database.py        # Менеджер Informix (jaydebeapi)
│   │   ├── database_main.py   # Менеджер PostgreSQL (asyncpg)
│   │   └── logging.py         # Настройка логирования
│   ├── adapters/
│   │   └── informix_adapter.py # Адаптер для SPIN3 (4 режима поиска)
│   ├── features/
│   │   ├── spin/              # Эндпоинты для работы с Informix
│   │   │   ├── router.py
│   │   │   ├── service.py
│   │   │   └── schemas.py
│   │   └── aggregation/       # Модуль агрегации NAT-файлов
│   │       ├── router.py
│   │       ├── service.py
│   │       ├── aggregator.py  # Логика CSV-агрегации
│   │       ├── client.py      # HTTP-клиент для скачивания файлов
│   │       └── models.py      # SQLAlchemy модель aggregation_tasks
│   └── models/
│       └── main_service/      # Модели БД основного сервиса
│           ├── models.py      # NatIntake, NatBatch, NatTask
│           └── constants.py   # Enum: NatTaskStatus, InputColumnName
├── scripts/
│   └── init_db.sql            # Схема БД для основного сервиса
├── app/data/
│   ├── test_files/            # Входные тестовые файлы (монтируется)
│   └── aggregated/            # Выходные CSV-файлы (монтируется)
├── .env.real                  # Переменные окружения
├── docker-compose.real.yml    # Конфигурация Docker
├── Dockerfile                 # Multi-stage сборка
├── pyproject.toml             # Зависимости Python (Poetry)
└── README.md                  # Эта документация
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

#### Уведомление о готовности batch'а (вызывается основным сервисом)
```http
POST /aggregation/notify
Content-Type: application/json

{
  "batch_id": "22222222-2222-2222-2222-222222222222"
}
```

**Логика работы:**
1. Сервис находит `NatBatch` по `batch_id`
2. Получает все `NatTask` со `status = 30` (COMPLETED)
3. Скачивает файлы по `file_url` через `NATClient`
4. Агрегирует содержимое в CSV через `ResultAggregator`
5. Сохраняет файл в `/app/data/aggregated/`
6. Обновляет запись в `aggregation_tasks`
7. Возвращает `202 Accepted`

**Ответ:** `202 Accepted` (при успехе) | `500 Internal Server Error` (при ошибке)

---

#### Запуск агрегации вручную (для тестов)
```http
POST /aggregation/trigger/{batch_id}
```
Запускает агрегацию в фоне (через `BackgroundTasks`).

---

#### Отладочные эндпоинты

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

## 📄 Формат агрегации CSV

### Входные файлы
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

### Правила обработки

| Правило | Описание |
|---------|----------|
| ✅ Удаление префиксов | `start/` / `START/` удаляются из начала строки |
| ✅ Очистка кавычек | Окружающие кавычки с полей удаляются (чтобы `csv.writer` не дублировал) |
| ✅ Замена пустых IP | Пустые IP-поля заменяются на `"0"` |
| ✅ Сохранение всех полей | Все поля (6 или 8) сохраняются без обрезки |
| ✅ Без заголовка | В выходном файле **нет заголовка** (по требованию) |

### Выходной файл
```csv
2026-02-07 16:06:27;100.123.9.191;37.214.67.192;42980;2886;159.138.88.58;5223;7
2026-02-07 16:06:36;100.123.9.191;37.214.67.192;41138;8644;194.158.198.22;443;7
19.05.2026 00:00:00;19.05.2026 23:59:59;10.20.30.41;178.124.10.56;1.1.1.1;1
```

> **Кодировка:** `UTF-8 with BOM` (`utf-8-sig`) — корректное открытие в Excel с кириллицей.

---

## 🔄 Интеграция с основным сервисом

### Автоматический запуск агрегации

```mermaid
sequenceDiagram
    participant Main as Основной сервис
    participant Worker as nat_batch_notify_worker
    participant SPIN as SPIN Service
    
    Main->>Main: Создаёт NatBatch (notified_at=NULL)
    Worker->>Main: Опрос БД: WHERE notified_at IS NULL
    Worker->>SPIN: POST /aggregation/notify {batch_id}
    SPIN->>SPIN: Агрегирует файлы → CSV
    SPIN->>Worker: 202 Accepted
    Worker->>Main: UPDATE nat_batches SET notified_at=NOW()
```

### Защита от повторной обработки

- Поле `NatBatch.notified_at` заполняется после успешного `202`
- Воркер больше не найдёт этот batch в выборке `WHERE notified_at IS NULL`
- Для повторного теста: 
  ```sql
  UPDATE nat_batches SET notified_at = NULL WHERE id = '...';
  ```

---

## 🛠 Отладка

### Полезные команды

```bash
# Проверить подключение к БД
curl http://localhost:8004/aggregation/debug/main-db

# Посмотреть тестовые batch'и
curl http://localhost:8004/aggregation/debug/batches

# Проверить доступность тестового файла
curl http://localhost:8004/test-files/file1.csv

# Посмотреть агрегированный файл
cat ./app/data/aggregated/aggregated_*.csv

# Логи сервиса
docker logs -f spin_backend_real

# Подключиться к PostgreSQL основного сервиса
docker exec -it app_db psql -U app_user -d app_db

# Проверить, что batch уже обработан
docker exec -it app_db psql -U app_user -d app_db -c "SELECT id, notified_at FROM nat_batches;"
```
=======
# nat-result-aggregator



## Getting started

To make it easy for you to get started with GitLab, here's a list of recommended next steps.

Already a pro? Just edit this README.md and make it your own. Want to make it easy? [Use the template at the bottom](#editing-this-readme)!

## Add your files

- [ ] [Create](https://docs.gitlab.com/ee/user/project/repository/web_editor.html#create-a-file) or [upload](https://docs.gitlab.com/ee/user/project/repository/web_editor.html#upload-a-file) files
- [ ] [Add files using the command line](https://docs.gitlab.com/topics/git/add_files/#add-files-to-a-git-repository) or push an existing Git repository with the following command:

```
cd existing_repo
git remote add origin https://gitlab.datacenter.by/gichan_ar/nat-result-aggregator.git
git branch -M main
git push -uf origin main
```

## Integrate with your tools

- [ ] [Set up project integrations](https://gitlab.datacenter.by/gichan_ar/nat-result-aggregator/-/settings/integrations)

## Collaborate with your team

- [ ] [Invite team members and collaborators](https://docs.gitlab.com/ee/user/project/members/)
- [ ] [Create a new merge request](https://docs.gitlab.com/ee/user/project/merge_requests/creating_merge_requests.html)
- [ ] [Automatically close issues from merge requests](https://docs.gitlab.com/ee/user/project/issues/managing_issues.html#closing-issues-automatically)
- [ ] [Enable merge request approvals](https://docs.gitlab.com/ee/user/project/merge_requests/approvals/)
- [ ] [Set auto-merge](https://docs.gitlab.com/user/project/merge_requests/auto_merge/)

## Test and Deploy

Use the built-in continuous integration in GitLab.

- [ ] [Get started with GitLab CI/CD](https://docs.gitlab.com/ee/ci/quick_start/)
- [ ] [Analyze your code for known vulnerabilities with Static Application Security Testing (SAST)](https://docs.gitlab.com/ee/user/application_security/sast/)
- [ ] [Deploy to Kubernetes, Amazon EC2, or Amazon ECS using Auto Deploy](https://docs.gitlab.com/ee/topics/autodevops/requirements.html)
- [ ] [Use pull-based deployments for improved Kubernetes management](https://docs.gitlab.com/ee/user/clusters/agent/)
- [ ] [Set up protected environments](https://docs.gitlab.com/ee/ci/environments/protected_environments.html)

***

# Editing this README

When you're ready to make this README your own, just edit this file and use the handy template below (or feel free to structure it however you want - this is just a starting point!). Thanks to [makeareadme.com](https://www.makeareadme.com/) for this template.

## Suggestions for a good README

Every project is different, so consider which of these sections apply to yours. The sections used in the template are suggestions for most open source projects. Also keep in mind that while a README can be too long and detailed, too long is better than too short. If you think your README is too long, consider utilizing another form of documentation rather than cutting out information.

## Name
Choose a self-explaining name for your project.

## Description
Let people know what your project can do specifically. Provide context and add a link to any reference visitors might be unfamiliar with. A list of Features or a Background subsection can also be added here. If there are alternatives to your project, this is a good place to list differentiating factors.

## Badges
On some READMEs, you may see small images that convey metadata, such as whether or not all the tests are passing for the project. You can use Shields to add some to your README. Many services also have instructions for adding a badge.

## Visuals
Depending on what you are making, it can be a good idea to include screenshots or even a video (you'll frequently see GIFs rather than actual videos). Tools like ttygif can help, but check out Asciinema for a more sophisticated method.

## Installation
Within a particular ecosystem, there may be a common way of installing things, such as using Yarn, NuGet, or Homebrew. However, consider the possibility that whoever is reading your README is a novice and would like more guidance. Listing specific steps helps remove ambiguity and gets people to using your project as quickly as possible. If it only runs in a specific context like a particular programming language version or operating system or has dependencies that have to be installed manually, also add a Requirements subsection.

## Usage
Use examples liberally, and show the expected output if you can. It's helpful to have inline the smallest example of usage that you can demonstrate, while providing links to more sophisticated examples if they are too long to reasonably include in the README.

## Support
Tell people where they can go to for help. It can be any combination of an issue tracker, a chat room, an email address, etc.

## Roadmap
If you have ideas for releases in the future, it is a good idea to list them in the README.

## Contributing
State if you are open to contributions and what your requirements are for accepting them.

For people who want to make changes to your project, it's helpful to have some documentation on how to get started. Perhaps there is a script that they should run or some environment variables that they need to set. Make these steps explicit. These instructions could also be useful to your future self.

You can also document commands to lint the code or run tests. These steps help to ensure high code quality and reduce the likelihood that the changes inadvertently break something. Having instructions for running tests is especially helpful if it requires external setup, such as starting a Selenium server for testing in a browser.

## Authors and acknowledgment
Show your appreciation to those who have contributed to the project.

## License
For open source projects, say how it is licensed.

## Project status
If you have run out of energy or time for your project, put a note at the top of the README saying that development has slowed down or stopped completely. Someone may choose to fork your project or volunteer to step in as a maintainer or owner, allowing your project to keep going. You can also make an explicit request for maintainers.
>>>>>>> 2fb134ae16c5b0376390e6d81cf57b10e9520b85
