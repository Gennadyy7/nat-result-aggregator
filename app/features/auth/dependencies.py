from typing import Annotated

from fastapi import Depends, HTTPException, status

from app.core.config import settings
from app.features.auth.constants import (
    AUTH_ERROR_MESSAGES,
    BATCH_NOTIFY_SERVICE_ROLE,
    AuthErrorCode,
)
from app.features.auth.schemas import AuthErrorResponse, User
from app.features.auth.service_auth import is_batch_notify_service_user

__all__ = ['get_user', 'require_batch_notify_service']

if settings.KEYCLOAK_ENABLED:
    from fastapi_keycloak_middleware import get_user
else:

    async def get_user() -> User:
        return User(
            id='local-dev',
            username='local-dev',
            roles=[BATCH_NOTIFY_SERVICE_ROLE],
            authorized_party=settings.BATCH_NOTIFY_CLIENT_ID,
        )


async def require_batch_notify_service(
    user: Annotated[User, Depends(get_user)],
) -> User:
    if not settings.KEYCLOAK_ENABLED:
        return user

    if is_batch_notify_service_user(
        user,
        expected_client_id=settings.BATCH_NOTIFY_CLIENT_ID,
    ):
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=AuthErrorResponse(
            code=AuthErrorCode.UNAUTHORIZED_SERVICE,
            message=AUTH_ERROR_MESSAGES[AuthErrorCode.UNAUTHORIZED_SERVICE],
        ).model_dump(mode='json'),
    )
