"""Short-code generation and validation for LinkPulse."""

import re
import secrets
import string

BASE62_ALPHABET = string.ascii_letters + string.digits
_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{4,32}$")

# Codes that would clash with application routes.
RESERVED_CODES = {"health", "docs", "redoc", "openapi", "api", "shorten", "static", "bio", "login", "admin", "dashboard"}

# Aliases that would look like phishing or impersonation.
BANNED_ALIASES = {"paypal", "google", "instagram", "facebook", "whatsapp", "amazon", "bank", "login-verify", "verify-account", "free-money"}


def generate_code(length: int = 6) -> str:
    """Return a random Base62 code, e.g. 'aZ3kP9'.

    With 62 characters and length 6 there are 62**6 (~56 billion) possible
    codes, so collisions are rare; the caller still retries on collision.
    `secrets` is used instead of `random` so codes are not predictable.
    """
    if length < 4:
        raise ValueError("code length must be at least 4")
    return "".join(secrets.choice(BASE62_ALPHABET) for _ in range(length))


def is_valid_code(code: str) -> bool:
    """True if `code` is a usable short code or custom alias."""
    return bool(_CODE_PATTERN.match(code)) and code.lower() not in RESERVED_CODES and code.lower() not in BANNED_ALIASES
