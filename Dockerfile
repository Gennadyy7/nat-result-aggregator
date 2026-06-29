# ============================================
# ЭТАП 1: Сборка зависимостей
# ============================================
FROM python:3.12-slim AS builder

# Установка JVM и системных зависимостей
# libaio1t64 — новое имя пакета в Debian Trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    python3-dev \
    default-jdk-headless \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Установка Poetry
RUN pip install --no-cache-dir poetry==2.3.4
RUN poetry self add poetry-plugin-export

WORKDIR /app
COPY pyproject.toml poetry.lock ./

# Установка Python-зависимостей
RUN poetry config virtualenvs.create false && \
    poetry lock && \
    poetry export -f requirements.txt --output requirements.txt --without-hashes && \
    pip install --no-cache-dir -r requirements.txt && \
    rm requirements.txt && \
    rm -f pyproject.toml poetry.lock

# Скачивание JDBC-драйвера Informix из Maven Central
# Это официальный JDBC-драйвер от HCL/IBM
RUN mkdir -p /opt/jdbc && \
    curl -L -o /opt/jdbc/jdbc-4.50.10.jar \
    "https://repo1.maven.org/maven2/com/ibm/informix/jdbc/4.50.10/jdbc-4.50.10.jar" && \
     curl -L -o /opt/jdbc/mongo-java-driver-3.12.14.jar \
    "https://repo1.maven.org/maven2/org/mongodb/mongo-java-driver/3.12.14/mongo-java-driver-3.12.14.jar" && \
    chmod 644 /opt/jdbc/*.jar

# ============================================
# ЭТАП 2: Runtime образ
# ============================================
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Установка JVM для JDBC
RUN apt-get update && apt-get install -y --no-install-recommends \
    default-jre-headless \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Копирование Python-пакетов из builder
COPY --from=builder /usr/local/lib/python3.12/site-packages/ /usr/local/lib/python3.12/site-packages/
COPY --from=builder /usr/local/bin/ /usr/local/bin/

# Копирование JDBC-драйвера
COPY --from=builder /opt/jdbc /opt/jdbc

COPY app/ ./app/

RUN useradd --create-home appuser && \
    chown -R appuser:appuser /app
USER appuser

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8002/spin/health || exit 1

CMD ["python", "-m", "app.main"]