from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra='ignore',
        env_file='.env',
        env_file_encoding='utf-8',
    )

    APP_HOST: str = Field(
        default='0.0.0.0',
        validation_alias='NAT_RESULT_AGGREGATOR_APP_HOST',
    )
    APP_PORT: int = Field(
        default=8002,
        validation_alias='NAT_RESULT_AGGREGATOR_APP_PORT',
    )
    APP_RELOAD: bool = Field(
        default=False,
        validation_alias='NAT_RESULT_AGGREGATOR_APP_RELOAD',
    )
    LOG_LEVEL: Literal['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'] = 'INFO'

    informix_url_env: str | None = Field(default=None, validation_alias='INFORMIX_URL')

    INFORMIX_HOST: str | None = None
    INFORMIX_PORT: int | None = None
    INFORMIX_DATABASE: str | None = None
    INFORMIX_USER: str | None = None
    INFORMIX_PASSWORD: str | None = None
    INFORMIX_SERVER_NAME: str = 'informix'

    INFORMIX_POOL_SIZE: int = 5
    INFORMIX_MAX_OVERFLOW: int = 10
    INFORMIX_POOL_RECYCLE: int = 3600
    INFORMIX_ECHO: bool = False

    # Bounded connection pool (INFORMIX_POOL_SIZE is the hard cap on live
    # connections; MAX_OVERFLOW is reserved/unused by the simple bounded pool).
    INFORMIX_POOL_ENABLED: bool = True
    INFORMIX_POOL_BORROW_TIMEOUT: float = 5.0
    # Validate a pooled connection on borrow only if it has been idle longer than
    # this (seconds); hot connections are trusted to avoid an extra round-trip.
    INFORMIX_POOL_VALIDATE_IDLE_SECONDS: float = 5.0

    # JDBC network/lock timeouts and keepalive (see IBM Informix JDBC docs).
    # INFORMIXCONTIME bounds both connect and blocking socket operations (seconds).
    INFORMIX_CONTIME: int = 120
    INFORMIX_CONRETRY: int = 1
    INFORMIX_SOC_KEEPALIVE: bool = True
    INFORMIX_LOCK_MODE_WAIT: int = 10

    main_db_url_env: str | None = Field(default=None, validation_alias='DB_URL')

    MAIN_DB_HOST: str | None = None
    MAIN_DB_PORT: int = 5432
    MAIN_DB_NAME: str | None = None
    MAIN_DB_USER: str | None = None
    MAIN_DB_PASSWORD: str | None = None

    KEYCLOAK_ENABLED: bool = Field(
        default=True,
        validation_alias='NAT_RESULT_AGGREGATOR_KEYCLOAK_ENABLED',
    )

    ENABLE_TEST_FILES: bool = Field(
        default=False,
        validation_alias='NAT_RESULT_AGGREGATOR_ENABLE_TEST_FILES',
    )

    KEYCLOAK_URL: str = ''
    KEYCLOAK_REALM: str = ''
    KEYCLOAK_CLIENT_ID: str = ''
    KEYCLOAK_CLIENT_SECRET: str | None = None

    KEYCLOAK_SWAGGER_CLIENT_ID: str = ''
    KEYCLOAK_SWAGGER_BASE_URL: str = ''

    BATCH_NOTIFY_CLIENT_ID: str = 'nat_batch_notify_worker_client'

    WORKER_POLL_INTERVAL_SECONDS: float = Field(
        default=2.0,
        gt=0,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_POLL_INTERVAL_SECONDS',
    )
    WORKER_HEARTBEAT_INTERVAL_SECONDS: float = Field(
        default=30.0,
        gt=0,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_HEARTBEAT_INTERVAL_SECONDS',
    )
    WORKER_LEASE_SECONDS: float = Field(
        default=120.0,
        gt=0,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_LEASE_SECONDS',
    )
    WORKER_MAX_ATTEMPTS: int = Field(
        default=3,
        ge=1,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_MAX_ATTEMPTS',
    )
    WORKER_BACKOFF_BASE_SECONDS: float = Field(
        default=60.0,
        gt=0,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_BACKOFF_BASE_SECONDS',
    )
    WORKER_MAX_BACKOFF_SECONDS: float = Field(
        default=900.0,
        gt=0,
        validation_alias='NAT_RESULT_AGGREGATOR_WORKER_MAX_BACKOFF_SECONDS',
    )

    @model_validator(mode='after')
    def validate_keycloak_config(self) -> Self:
        if not self.KEYCLOAK_ENABLED:
            return self

        missing = [
            name
            for name, value in {
                'KEYCLOAK_URL': self.KEYCLOAK_URL,
                'KEYCLOAK_REALM': self.KEYCLOAK_REALM,
                'KEYCLOAK_CLIENT_ID': self.KEYCLOAK_CLIENT_ID,
                'KEYCLOAK_SWAGGER_CLIENT_ID': self.KEYCLOAK_SWAGGER_CLIENT_ID,
                'KEYCLOAK_SWAGGER_BASE_URL': self.KEYCLOAK_SWAGGER_BASE_URL,
            }.items()
            if not value
        ]

        if missing:
            raise ValueError(
                'Keycloak configuration incomplete. KEYCLOAK_ENABLED=true requires: '
                f'{", ".join(missing)}'
            )

        return self

    @model_validator(mode='after')
    def validate_informix_config(self) -> Self:
        if self.informix_url_env:
            return self

        missing = [
            name
            for name, value in {
                'INFORMIX_HOST': self.INFORMIX_HOST,
                'INFORMIX_PORT': self.INFORMIX_PORT,
                'INFORMIX_DATABASE': self.INFORMIX_DATABASE,
                'INFORMIX_USER': self.INFORMIX_USER,
                'INFORMIX_PASSWORD': self.INFORMIX_PASSWORD,
            }.items()
            if not value
        ]

        if missing:
            raise ValueError(
                f'Informix configuration incomplete. INFORMIX_URL is not set. '
                f'Required environment variables: {", ".join(missing)}'
            )

        return self

    @model_validator(mode='after')
    def validate_main_db_config(self) -> Self:
        if self.main_db_url_env:
            return self

        missing = [
            name
            for name, value in {
                'MAIN_DB_HOST': self.MAIN_DB_HOST,
                'MAIN_DB_NAME': self.MAIN_DB_NAME,
                'MAIN_DB_USER': self.MAIN_DB_USER,
                'MAIN_DB_PASSWORD': self.MAIN_DB_PASSWORD,
            }.items()
            if not value
        ]

        if missing:
            raise ValueError(
                f'Main DB configuration incomplete. DB_URL is not set. '
                f'Required environment variables: {", ".join(missing)}'
            )
        return self

    @model_validator(mode='after')
    def validate_worker_config(self) -> Self:
        if self.WORKER_HEARTBEAT_INTERVAL_SECONDS >= self.WORKER_LEASE_SECONDS:
            raise ValueError(
                'WORKER_HEARTBEAT_INTERVAL_SECONDS must be less than '
                'WORKER_LEASE_SECONDS'
            )
        return self

    @property
    def INFORMIX_URL(self) -> str:
        if self.informix_url_env:
            return self.informix_url_env

        return (
            f'DATABASE={self.INFORMIX_DATABASE};'
            f'HOSTNAME={self.INFORMIX_HOST};'
            f'PORT={self.INFORMIX_PORT};'
            f'PROTOCOL=onsoctcp;'
            f'SERVER={self.INFORMIX_SERVER_NAME};'
            f'UID={self.INFORMIX_USER};'
            f'PWD={self.INFORMIX_PASSWORD};'
        )

    @property
    def INFORMIX_CONNECTION_STRING(self) -> str:
        return self.INFORMIX_URL

    @property
    def MAIN_DB_URL(self) -> str:
        if self.main_db_url_env:
            return self.main_db_url_env

        return (
            f'postgresql+asyncpg://{self.MAIN_DB_USER}:{self.MAIN_DB_PASSWORD}'
            f'@{self.MAIN_DB_HOST}:{self.MAIN_DB_PORT}/{self.MAIN_DB_NAME}'
        )

    @property
    def DB_URL(self) -> str:
        return self.MAIN_DB_URL


settings = Settings()
