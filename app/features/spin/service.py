from datetime import datetime

from app.adapters.informix_adapter import InformixSPINAdapter
from app.core.logging import get_logger
from app.features.spin.schemas import RadiusSession

logger = get_logger(__name__)


class SPINService:
    def __init__(self) -> None:
        self._adapter = InformixSPINAdapter()

    def get_sessions_mac_op(self, mac_address: str) -> list[RadiusSession]:
        """Режим mac_op: поиск по MAC за текущий день."""
        try:
            raw_sessions = self._adapter.get_sessions_mac_op(mac_address)
            return [RadiusSession(**session) for session in raw_sessions]  # type: ignore[arg-type]
        except Exception:
            logger.exception('Failed to get sessions for mac_op={}', mac_address)
            raise

    def get_sessions_login_op(self, login: str) -> list[RadiusSession]:
        """Режим login_op: поиск по логину за текущий день."""
        try:
            raw_sessions = self._adapter.get_sessions_login_op(login)
            return [RadiusSession(**session) for session in raw_sessions]  # type: ignore[arg-type]
        except Exception:
            logger.exception('Failed to get sessions for login_op={}', login)
            raise

    def get_sessions_ip_op(self, ip_address: str) -> list[RadiusSession]:
        """Режим ip_op: поиск по IP за текущий день."""
        try:
            raw_sessions = self._adapter.get_sessions_ip_op(ip_address)
            return [RadiusSession(**session) for session in raw_sessions]  # type: ignore[arg-type]
        except Exception:
            logger.exception('Failed to get sessions for ip_op={}', ip_address)
            raise

    def get_sessions_login_inf(
        self,
        login: str,
        date_from: datetime,
        date_to: datetime,
    ) -> list[RadiusSession]:
        """Режим login_inf: поиск по логину с диапазоном дат."""
        try:
            raw_sessions = self._adapter.get_sessions_login_inf(
                login, date_from, date_to
            )
            return [RadiusSession(**session) for session in raw_sessions]  # type: ignore[arg-type]
        except Exception:
            logger.exception('Failed to get sessions for login_inf={}', login)
            raise


spin_service = SPINService()
