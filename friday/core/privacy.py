"""Shared privacy filtering for logs, prompts, and durable memory."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

SECRET_KEYS = (
    "password", "passphrase", "secret", "token", "api_key", "api-key",
    "access_key", "credential", "authorization", "cookie", "private_key",
)
_SECRET_LABEL = (
    r"(?:password|passphrase|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|private[_-]?key|authorization|cookie|credential|"
    r"refresh[_-]?token|access[_-]?token)"
)
_PRIVATE_KEY_RE = re.compile(
    r"(?:"
    r"-----BEGIN (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED) )?PRIVATE KEY-----.*?"
    r"-----END (?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED) )?PRIVATE KEY-----"
    r"|-----BEGIN PGP PRIVATE KEY BLOCK-----.*?"
    r"-----END PGP PRIVATE KEY BLOCK-----"
    r")",
    re.DOTALL,
)
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\."
    r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])"
)
_AUTH_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_PREFIXED_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{12,}|"
    r"gh[pousr]_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AKIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{30,}|"
    r"ya29\.[A-Za-z0-9_-]{20,})(?![A-Za-z0-9])"
)
_QUOTED_SECRET_RE = re.compile(
    rf"(?i)(?P<prefix>[\"']?{_SECRET_LABEL}[\"']?\s*[:=]\s*)"
    rf"(?P<quote>[\"'])(?P<value>.*?)(?P=quote)"
)
_BARE_SECRET_RE = re.compile(
    rf"(?i)(?P<prefix>\b{_SECRET_LABEL}\b\s*[:=]\s*)"
    rf"(?P<value>(?![\"'])[^\s,;}}\]]+)"
)
_CLI_SECRET_RE = re.compile(
    rf"(?i)(?P<prefix>--?{_SECRET_LABEL}(?:=|\s+))"
    rf"(?P<value>(?![\"'])[^\s,;]+)"
)
_URL_USERINFO_RE = re.compile(
    r"(?i)\b(?P<scheme>[a-z][a-z0-9+.-]*://)"
    r"(?P<userinfo>[^/\s:@]+(?::[^/\s@]*)?@)"
)
_SECRET_PATTERNS = [
    (_PRIVATE_KEY_RE, "[redacted-private-key]"),
    (_JWT_RE, "[redacted-jwt]"),
    (_AUTH_RE, lambda match: f"{match.group(1)} [redacted]"),
    (_PREFIXED_KEY_RE, "[redacted-api-key]"),
    (
        _URL_USERINFO_RE,
        lambda match: f"{match.group('scheme')}[redacted]@",
    ),
    (
        _QUOTED_SECRET_RE,
        lambda match: (
            f"{match.group('prefix')}{match.group('quote')}"
            f"[redacted]{match.group('quote')}"
        ),
    ),
    (_BARE_SECRET_RE, lambda match: f"{match.group('prefix')}[redacted]"),
    (_CLI_SECRET_RE, lambda match: f"{match.group('prefix')}[redacted]"),
]
_PERSONAL_PATTERNS = [
    (re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"), "[redacted-email]"),
    (re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)"), "[redacted-phone]"),
]
_PATTERNS = _SECRET_PATTERNS + _PERSONAL_PATTERNS
_SAFE_URL_SCHEMES = {"http", "https"}
_PATH_SECRET_TERMINATORS = {
    "auth-callback", "callback", "confirm", "invite", "magic-link",
    "oauth-callback", "password-reset", "redirect", "reset-password",
    "verification", "verify",
}


def _safe_url_path(path: str) -> str:
    """Keep non-secret URL path segments and discard likely callback payloads."""
    if not path:
        return "/"
    safe_segments: list[str] = []
    for raw_segment in path.replace("\\", "/").split("/"):
        if not raw_segment:
            continue
        try:
            segment = unquote(raw_segment, errors="strict")
        except (UnicodeDecodeError, ValueError):
            break
        if not segment or any(ord(char) < 32 or ord(char) == 127 for char in segment):
            break
        if (
            len(segment) > 128
            or _JWT_RE.search(segment)
            or _PREFIXED_KEY_RE.search(segment)
            or _URL_USERINFO_RE.search(segment)
            or _QUOTED_SECRET_RE.search(segment)
            or _BARE_SECRET_RE.search(segment)
            or _CLI_SECRET_RE.search(segment)
        ):
            break
        safe_segments.append(quote(segment, safe="!$&'()*+,-._~;=:@%"))
        if segment.casefold() in _PATH_SECRET_TERMINATORS:
            break
    return "/" + "/".join(safe_segments) if safe_segments else "/"


def sanitize_provider_url(url: str) -> str:
    """Return only an HTTP(S) origin and non-sensitive path for model context."""
    raw = str(url or "").strip()
    try:
        parts = urlsplit(raw)
        if parts.scheme.casefold() not in _SAFE_URL_SCHEMES or not parts.hostname:
            return ""
        hostname = parts.hostname.casefold()
        if any(ord(char) < 33 or ord(char) == 127 for char in hostname):
            return ""
        host = f"[{hostname}]" if ":" in hostname else hostname
        port = parts.port
    except (TypeError, ValueError):
        return ""
    netloc = f"{host}:{port}" if port is not None else host
    return urlunsplit(
        (parts.scheme.casefold(), netloc, _safe_url_path(parts.path), "", "")
    )


def redact_text(text: str, limit: int = 12_000) -> str:
    value = str(text or "")

    # Strip URL userinfo/query/fragment and path-embedded callback payloads.
    def clean_url(match: re.Match[str]) -> str:
        raw_url = match.group(0)
        suffix = ""
        while raw_url and raw_url[-1] in ".,;:!?)]}":
            suffix = raw_url[-1] + suffix
            raw_url = raw_url[:-1]
        return (sanitize_provider_url(raw_url) or "[redacted-url]") + suffix

    value = re.sub(r"(?i)https?://[^\s<>\"]+", clean_url, value)
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    safe_limit = max(0, int(limit))
    return value[:safe_limit] + (
        f"…[{len(value)-safe_limit} chars omitted]"
        if len(value) > safe_limit
        else ""
    )


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[redacted]"
            if any(marker in str(key).lower() for marker in SECRET_KEYS)
            else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if isinstance(value, bytes):
        return f"[{len(value)} bytes omitted]"
    if isinstance(value, str):
        return redact_text(value)
    return value


def sensitivity(text: str) -> str:
    raw = str(text or "")
    if _URL_USERINFO_RE.search(raw) or any(
        pattern.search(raw) for pattern, _ in _SECRET_PATTERNS
    ):
        return "secret"
    if any(pattern.search(raw) for pattern, _ in _PERSONAL_PATTERNS):
        return "personal"
    return "normal"


__all__ = ["redact", "redact_text", "sanitize_provider_url", "sensitivity"]
