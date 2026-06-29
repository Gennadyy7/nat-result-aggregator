from datetime import datetime

from pydantic import BaseModel, Field


class RadiusSession(BaseModel):
    login: str
    user_name: str
    timestamp_start: str = Field(
        description='Дата начала в формате DD.MM.YYYY HH:MM:SS'
    )
    timestamp_stop: str | None = Field(
        default=None, description='Дата окончания в формате DD.MM.YYYY HH:MM:SS'
    )
    session_time: int | None = None
    nas_ip: str
    framed_ip: str
    station_id: str
    circuit_id: str | None = None
    input_octets: int = 0
    output_octets: int = 0


class SessionsRequest(BaseModel):
    login: str
    date_from: datetime
    date_to: datetime


class HealthResponse(BaseModel):
    status: str
    database: str
    version: str | None = None
