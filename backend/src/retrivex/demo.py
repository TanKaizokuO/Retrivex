"""The demo account: its address and password are published, so production refuses them."""

from retrivex.config import Settings

DEMO_EMAIL = "demo@retrivex.local"
DEFAULT_DEMO_PASSWORD = "retrivex-demo"


def demo_login_refused(settings: Settings, email: str, password: str) -> bool:
    """Whether this is the published pair on a server that must not accept it. `email` is the
    normalised address."""
    return (
        settings.environment == "production"
        and not settings.allow_demo_credentials
        and email == DEMO_EMAIL
        and password == DEFAULT_DEMO_PASSWORD
    )
