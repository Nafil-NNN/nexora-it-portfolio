"""Rules for account fields, shared by the API and the administrator commands.

Each function returns the cleaned value or raises ValueError with a message safe to show.
"""

import re

_EMAIL = re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+")


def email(value: str) -> str:
    cleaned = value.strip().lower()
    if len(cleaned) > 254 or not _EMAIL.fullmatch(cleaned):
        raise ValueError("Enter a plain email address such as name@example.com")
    return cleaned


def full_name(value: str) -> str:
    cleaned = value.strip()
    if not 1 <= len(cleaned) <= 100 or not cleaned.isprintable():
        raise ValueError("Enter a name of 1 to 100 characters")
    return cleaned
