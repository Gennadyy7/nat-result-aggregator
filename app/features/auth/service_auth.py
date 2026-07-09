from app.features.auth.constants import BATCH_NOTIFY_SERVICE_ROLE
from app.features.auth.schemas import User


def is_batch_notify_service_user(user: User, *, expected_client_id: str) -> bool:
    if user.authorized_party != expected_client_id:
        return False
    return BATCH_NOTIFY_SERVICE_ROLE in user.roles
