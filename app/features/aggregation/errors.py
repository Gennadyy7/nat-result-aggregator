from collections.abc import Mapping

from app.adapters.spin_errors import SpinLookupError

GENERIC_ERROR_MESSAGE = 'Ошибка обработки'
PERMISSION_DENIED_MESSAGE = 'Отказано в доступе'
FILE_NOT_FOUND_MESSAGE = 'Файл не найден'
DOWNLOAD_FAILED_MESSAGE = 'Ошибка загрузки файла'
NO_VALID_LINES_MESSAGE = 'Нет валидных строк в файле'
NO_OUTPUT_FILE_MESSAGE = 'Не удалось создать итоговый файл'
SPIN_MATCH_FAILED_MESSAGE = 'Ошибка сопоставления с SPIN3'
SPIN_CONNECTION_FAILED_MESSAGE = 'Ошибка подключения к SPIN3'
FILE_DECODE_FAILED_MESSAGE = 'Не удалось прочитать файл'
FILE_SPLIT_FAILED_MESSAGE = 'Ошибка разбиения файла'
TIMEOUT_MESSAGE = 'Превышено время ожидания'
DISK_FULL_MESSAGE = 'Недостаточно места на диске'
BATCH_NOT_FOUND_MESSAGE = 'Пакет не найден'


class AggregationUserError(Exception):
    """Исключение с готовым сообщением для пользователя."""


ERROR_PATTERNS: tuple[tuple[str, str], ...] = (
    ('permission denied', PERMISSION_DENIED_MESSAGE),
    ('access is denied', PERMISSION_DENIED_MESSAGE),
    ('errno 13', PERMISSION_DENIED_MESSAGE),
    ('aggregated file not found', FILE_NOT_FOUND_MESSAGE),
    ('input file not found', FILE_NOT_FOUND_MESSAGE),
    ('no such file or directory', FILE_NOT_FOUND_MESSAGE),
    ('natbatch', BATCH_NOT_FOUND_MESSAGE),
    ('not found', FILE_NOT_FOUND_MESSAGE),
    ('failed to download', DOWNLOAD_FAILED_MESSAGE),
    ('http error', DOWNLOAD_FAILED_MESSAGE),
    ('no valid lines', NO_VALID_LINES_MESSAGE),
    ('no aggregated output file found', NO_OUTPUT_FILE_MESSAGE),
    ('unable to decode', FILE_DECODE_FAILED_MESSAGE),
    ('decode', FILE_DECODE_FAILED_MESSAGE),
    ('failed to split', FILE_SPLIT_FAILED_MESSAGE),
    ('file split produced no chunks', FILE_SPLIT_FAILED_MESSAGE),
    ('spin3', SPIN_MATCH_FAILED_MESSAGE),
    ('informix', SPIN_CONNECTION_FAILED_MESSAGE),
    ('connection refused', SPIN_CONNECTION_FAILED_MESSAGE),
    ('connection reset', SPIN_CONNECTION_FAILED_MESSAGE),
    ('timeout', TIMEOUT_MESSAGE),
    ('timed out', TIMEOUT_MESSAGE),
)

EXCEPTION_TYPE_MESSAGES: dict[type[BaseException], str] = {
    PermissionError: PERMISSION_DENIED_MESSAGE,
    FileNotFoundError: FILE_NOT_FOUND_MESSAGE,
    TimeoutError: TIMEOUT_MESSAGE,
    SpinLookupError: SPIN_CONNECTION_FAILED_MESSAGE,
}

OSERROR_ERRNO_MESSAGES: dict[int, str] = {
    13: PERMISSION_DENIED_MESSAGE,
    2: FILE_NOT_FOUND_MESSAGE,
    28: DISK_FULL_MESSAGE,
}


def _message_from_os_error(error: OSError) -> str | None:
    if error.errno is None:
        return None
    return OSERROR_ERRNO_MESSAGES.get(error.errno)


def _message_from_patterns(message: str) -> str | None:
    lowered_message = message.lower()
    for pattern, localized_message in ERROR_PATTERNS:
        if pattern in lowered_message:
            return localized_message
    return None


def to_user_error_message(error: BaseException | str) -> str:
    """Преобразует техническую ошибку в короткое русское сообщение."""
    if isinstance(error, AggregationUserError):
        message = str(error).strip()
        return message or GENERIC_ERROR_MESSAGE

    if isinstance(error, BaseException):
        for exc_type, message in EXCEPTION_TYPE_MESSAGES.items():
            if isinstance(error, exc_type):
                return message
        if isinstance(error, OSError):
            os_message = _message_from_os_error(error)
            if os_message is not None:
                return os_message

    message = str(error).strip()
    if not message:
        return GENERIC_ERROR_MESSAGE

    return _message_from_patterns(message) or GENERIC_ERROR_MESSAGE


def get_error_catalog() -> Mapping[str, str]:
    """Возвращает набор поддерживаемых пользовательских сообщений."""
    return {
        'generic': GENERIC_ERROR_MESSAGE,
        'permission_denied': PERMISSION_DENIED_MESSAGE,
        'file_not_found': FILE_NOT_FOUND_MESSAGE,
        'download_failed': DOWNLOAD_FAILED_MESSAGE,
        'no_valid_lines': NO_VALID_LINES_MESSAGE,
        'no_output_file': NO_OUTPUT_FILE_MESSAGE,
        'spin_match_failed': SPIN_MATCH_FAILED_MESSAGE,
        'spin_connection_failed': SPIN_CONNECTION_FAILED_MESSAGE,
        'file_decode_failed': FILE_DECODE_FAILED_MESSAGE,
        'file_split_failed': FILE_SPLIT_FAILED_MESSAGE,
        'timeout': TIMEOUT_MESSAGE,
        'disk_full': DISK_FULL_MESSAGE,
        'batch_not_found': BATCH_NOT_FOUND_MESSAGE,
    }
