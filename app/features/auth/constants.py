from enum import StrEnum

BATCH_NOTIFY_SERVICE_ROLE = 'service:batch-notify'


class AuthErrorCode(StrEnum):
    UNAUTHORIZED_SERVICE = 'UNAUTHORIZED_SERVICE'


AUTH_ERROR_MESSAGES: dict[AuthErrorCode, str] = {
    AuthErrorCode.UNAUTHORIZED_SERVICE: 'Unauthorized service account',
}
