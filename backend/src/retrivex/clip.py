"""Bounds on what an error says back about a request (pure: no framework imports)."""

# A validation error lists this many problems and counts the rest, and cuts what it quotes from the
# request to these lengths.
MAX_LISTED_ERRORS = 20
MAX_ECHOED_KEY_CHARS = 100
MAX_ERROR_MESSAGE_CHARS = 500


def clipped(text: str, limit: int = MAX_ECHOED_KEY_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "..."
