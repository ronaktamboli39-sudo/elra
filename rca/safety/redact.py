"""Remove secrets and e-mail addresses from anything returned to the agent."""
from __future__ import annotations

import re
from typing import Any

_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[SECRET]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{16,}|gh[pousr]_[0-9A-Za-z]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|ya29\.[0-9A-Za-z_\-]+|xox[abprs]-[0-9A-Za-z\-]{10,})"), "[SECRET]"),
    (re.compile(r"\beyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]{8,}"), "[SECRET]"),
    (re.compile(r"(?i)\b(bearer)\s+[\w.\-~+/=]{12,}"), r"\1 [SECRET]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]+):[^/\s@]+@"), r"\1:[SECRET]@"),
    (re.compile(r"""(?i)((?:password|passwd|secret|api[_\-]?key|access[_\-]?token|auth[_\-]?token|client[_\-]?secret|token)["']?\s*[:=]\s*["']?)(?!\[SECRET\])[^\s"',;&]{4,}"""), r"\1[SECRET]"),
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
]
_PATTERNS += [  # personal data
    (re.compile(r"(?<![\w.\-])(?:\+91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?![\w\-]|\.\d)"), "[PHONE]"),
    (re.compile(r"(?<!\w)\+\d{1,3}[\s\-]?\d{3,5}[\s\-]?\d{3}[\s\-]?\d{3,4}\b"), "[PHONE]"),
    (re.compile(r"\b\d{4}[ \-]\d{4}[ \-]\d{4}(?:[ \-]\d{4})?\b"), "[ID]"),
    (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"), "[ID]"),
]
_PII_KEY = re.compile(r"(?i)^(\w+_)?(phone|mobile|aadhaar|aadhar|pan|ssn|passport|dob|date_of_birth|address|"
                      r"first_name|last_name|full_name|customer_name|driver_name|rider_name)(_number|_no)?$")
_SECRET_KEY = re.compile(r"(?i)(password|passwd|secret|api[_\-]?key|token|authorization|private[_\-]?key|credential)")


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, str) and item and _SECRET_KEY.search(str(key)):
                out[redact_text(str(key))] = "[SECRET]"
            elif isinstance(item, (str, int)) and item != "" and _PII_KEY.match(str(key)):
                out[redact_text(str(key))] = "[PII]"
            else:
                out[redact_text(str(key))] = redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value
