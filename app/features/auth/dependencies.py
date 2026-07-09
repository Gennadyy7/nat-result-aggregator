from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi_keycloak_middleware import get_user

from app.core.config import settings
from app.features.auth.constants import AUTH_ERROR_MESSAGES, AuthErrorCode
from app.features.auth.schemas import AuthErrorResponse, User
from app.features.auth.service_auth import is_batch_notify_service_user


async def require_batch_notify_service(
    user: Annotated[User, Depends(get_user)],
) -> User:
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
