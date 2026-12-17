FALLBACK_TITLE_LENGTH = 60


def fallback_title(raw_text: str) -> str:
    """Título determinista: los primeros ~60 caracteres del mensaje crudo.
    No depende del LLM para existir."""
    text = raw_text.strip()
    if len(text) <= FALLBACK_TITLE_LENGTH:
        return text
    return text[:FALLBACK_TITLE_LENGTH].rstrip() + "…"


# El máximo que acepta `POST /internal/tickets` del sistema de tickets
# (`InternalTicketCreate.title`, `max_length=255`). Un título más largo se
# rechaza con 422, y reintentar manda el mismo título: el ticket nunca se crea.
MAX_TITLE_LENGTH = 255


def clamp_title(title: str) -> str:
    """Recorta un título al máximo del sistema de tickets, contando el «…»."""
    text = title.strip()
    if len(text) <= MAX_TITLE_LENGTH:
        return text
    return text[: MAX_TITLE_LENGTH - 1].rstrip() + "…"
