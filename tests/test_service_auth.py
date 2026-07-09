from app.features.auth.schemas import User
from app.features.auth.service_auth import is_batch_notify_service_user


def test_batch_notify_service_user_accepts_valid_client_and_role() -> None:
    user = User(
        id='svc-1',
        roles=['service:batch-notify'],
        authorized_party='nat_batch_notify_worker_client',
    )

    assert is_batch_notify_service_user(
        user,
        expected_client_id='nat_batch_notify_worker_client',
    )


def test_batch_notify_service_user_rejects_wrong_client() -> None:
    user = User(
        id='svc-1',
        roles=['service:batch-notify'],
        authorized_party='other_client',
    )

    assert not is_batch_notify_service_user(
        user,
        expected_client_id='nat_batch_notify_worker_client',
    )


def test_batch_notify_service_user_rejects_missing_role() -> None:
    user = User(
        id='svc-1',
        roles=[],
        authorized_party='nat_batch_notify_worker_client',
    )

    assert not is_batch_notify_service_user(
        user,
        expected_client_id='nat_batch_notify_worker_client',
    )
