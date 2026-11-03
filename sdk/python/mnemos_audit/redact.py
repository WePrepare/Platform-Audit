"""Edge redaction. Idempotent: placeholders never match any pattern."""
from __future__ import annotations

import re

SENSITIVE_KEYS = {
    "password", "passwd", "secret", "api_key", "apikey", "authorization", "token",
    "access_token", "email", "phone", "mobile", "identity", "candidate_name", "full_name",
}
_KEYVAL = re.compile(r"(?i)\b(api[_-]?key|token|secret|password)(\s*[=:]\s*)(?!\[REDACTED)\S+")
_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[REDACTED:email]"),
    (re.compile(r"\b(?:sk-|pk-)[A-Za-z0-9_-]{16,}"), "[REDACTED:key]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:key]"),
    (re.compile(r"(?i)\bbearer\s+[\w.~+/-]{16,}"), "[REDACTED:key]"),
    # +CC numbers, Indian mobiles (6-9 + 9 digits, or 5-5 grouped). Dates/epochs/hex ids don't match.
    (re.compile(r"(?<![\w:.-])(?:\+\d[\d\s-]{8,14}\d|[6-9]\d{9}|[6-9]\d{4}[\s-]\d{5})(?![\w:])"),
     "[REDACTED:phone]"),
]


def redact_str(s: str) -> str:
    s = _KEYVAL.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED:key]", s)
    for pat, repl in _PATTERNS:
        s = pat.sub(repl, s)
    return s


def redact(obj):
    if isinstance(obj, str):
        return redact_str(obj)
    if isinstance(obj, dict):
        return {
            k: (f"[REDACTED:{k}]" if isinstance(k, str) and k.lower() in SENSITIVE_KEYS
                else redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj
