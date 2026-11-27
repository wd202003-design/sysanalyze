"""Recognize common credentials and personal contact details before storing or sending text."""

import re

_SENSITIVE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,})\b|"
    r"(?:password|api[_-]?key|access[_-]?token)\s*[:=]\s*[\x22\x27][^\x22\x27\s]{6,}",
    re.IGNORECASE,
)


def sensitive_text(value: str) -> bool:
    return _SENSITIVE.search(value) is not None
