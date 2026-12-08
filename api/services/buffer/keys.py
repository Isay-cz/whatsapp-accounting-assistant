KEY_PREFIX = "bot:"


def buffer_key(phone: str) -> str:
    return f"{KEY_PREFIX}buffer:{phone}"


def buffer_lock_key(phone: str) -> str:
    return f"{KEY_PREFIX}locks:buffer:{phone}"


def buffer_marker_key(phone: str) -> str:
    return f"{KEY_PREFIX}markers:buffer:{phone}"


def session_key(phone: str) -> str:
    return f"{KEY_PREFIX}session:{phone}"


def session_lock_key(phone: str, step: str) -> str:
    return f"{KEY_PREFIX}locks:session:{phone}:{step}"


def finish_lock_key(phone: str) -> str:
    return f"{KEY_PREFIX}locks:finish:{phone}"


def phone_from_buffer_key(key: str) -> str:
    return key.removeprefix(f"{KEY_PREFIX}buffer:")


def phone_from_session_key(key: str) -> str:
    return key.removeprefix(f"{KEY_PREFIX}session:")


# La tanda de comprobantes (orden M3): su propio debounce, separado del de texto.
def media_batch_key(phone: str) -> str:
    return f"{KEY_PREFIX}media_batch:{phone}"


def media_batch_marker_key(phone: str) -> str:
    return f"{KEY_PREFIX}markers:media_batch:{phone}"


def media_batch_lock_key(phone: str) -> str:
    return f"{KEY_PREFIX}locks:media_batch:{phone}"


def phone_from_media_batch_key(key: str) -> str:
    return key.removeprefix(f"{KEY_PREFIX}media_batch:")


def media_batch_pending_key(phone: str) -> str:
    """Cuántos archivos de este teléfono se están subiendo o leyendo todavía. No
    empieza con `media_batch:` para que la recuperación no lo tome por una tanda."""
    return f"{KEY_PREFIX}pending:media_batch:{phone}"
