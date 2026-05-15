"""Runtime context block injected into Friday's system prompt.

Gathers small facts Friday should know on every connect: today's date, the
user's timezone and probable city, the locale, the macOS username, machine
info. All of this is collected locally (no network calls by default) and
prepended to the prompt at `session.update` time so the model can ground
date/place-aware reasoning without hallucinating.

Set `FRIDAY_SHARE_IP_LOCATION=1` to opt in to a one-shot reverse-geolocation
lookup (best-effort, 2s timeout, no API key). Otherwise we derive the user's
likely city from the system timezone (e.g. `Europe/Amsterdam` → Amsterdam),
which is free, offline, and good enough for "what's the weather like here".

The legacy `ARIA_SHARE_IP_LOCATION` env var name is still honoured by the
settings store for users who had it exported from before the package rename.
"""

from __future__ import annotations

import getpass
import locale
import logging
import os
import platform
import socket
import time
from datetime import datetime, timezone
from typing import Any

LOGGER = logging.getLogger(__name__)

_CACHE: dict[str, Any] = {}
_CACHE_TTL_SECONDS = 60 * 60  # refresh static-ish bits each hour


def _system_timezone_name() -> str:
    """Local timezone abbrev (e.g. 'CEST', 'PST'). Falls back to UTC offset.

    Uses ``strftime('%Z')`` on an aware datetime rather than the previous
    ``tzinfo.tzname(naive_dt)``, which was a latent bug: ``tzname()`` expects
    the datetime it formats to be *aware* of the same timezone. Passing a
    naive ``datetime.now()`` to an already-aware tzinfo would silently drop
    the offset or trip the tzinfo implementation.
    """
    try:
        return datetime.now().astimezone().strftime("%Z") or _utc_offset()
    except Exception:  # noqa: BLE001
        return _utc_offset()


def _utc_offset() -> str:
    try:
        offset = datetime.now(timezone.utc).astimezone().utcoffset()
        if offset is None:
            return "UTC"
        total = int(offset.total_seconds())
        sign = "+" if total >= 0 else "-"
        h, m = divmod(abs(total) // 60, 60)
        return f"UTC{sign}{h:02d}:{m:02d}"
    except Exception:  # noqa: BLE001
        return "UTC"


def _iana_timezone() -> str:
    """Best-effort IANA zone (e.g. 'Europe/Amsterdam'). Reads /etc/localtime symlink on macOS."""
    try:
        path = os.readlink("/etc/localtime")
    except OSError:
        return ""
    # /var/db/timezone/zoneinfo/Europe/Amsterdam → 'Europe/Amsterdam'
    parts = path.split("zoneinfo/", 1)
    return parts[1] if len(parts) == 2 else ""


def _city_from_timezone(iana_zone: str) -> str:
    """'Europe/Amsterdam' → 'Amsterdam'. Empty if zone is generic ('UTC', 'GMT')."""
    if not iana_zone or "/" not in iana_zone:
        return ""
    last = iana_zone.rsplit("/", 1)[-1]
    return last.replace("_", " ") if last not in {"UTC", "GMT"} else ""


def _locale_lang() -> str:
    try:
        lang, _enc = locale.getlocale()
        if lang:
            return lang
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get("LANG", "") or "en_US"


def _ip_location() -> dict[str, str]:
    """Opt-in coarse geolocation via ipapi.co. Honour settings.share_ip_location
    (toggle from the gear menu) and FRIDAY_SHARE_IP_LOCATION as a fallback
    (the pre-rename ARIA_SHARE_IP_LOCATION is also accepted)."""
    try:
        from friday.core import settings as _settings  # local import to avoid cycles

        opt_in = bool(_settings.get().share_ip_location)
    except Exception:  # noqa: BLE001 - if settings module breaks, fall back to env
        opt_in = (
            os.environ.get("FRIDAY_SHARE_IP_LOCATION")
            or os.environ.get("ARIA_SHARE_IP_LOCATION")
            or ""
        ).strip().lower() in {"1", "true", "yes"}
    if not opt_in:
        return {}
    cached = _CACHE.get("ip_location")
    if cached and (time.time() - cached.get("_at", 0)) < _CACHE_TTL_SECONDS:
        return cached
    try:
        import requests

        resp = requests.get("https://ipapi.co/json/", timeout=2)
        if resp.ok:
            data = resp.json() or {}
            out = {
                "city": str(data.get("city") or ""),
                "region": str(data.get("region") or ""),
                "country": str(data.get("country_name") or ""),
                "country_code": str(data.get("country_code") or ""),
                "_at": time.time(),  # type: ignore[dict-item]
            }
            _CACHE["ip_location"] = out
            return out
    except Exception as exc:  # noqa: BLE001
        LOGGER.debug("IP geolocation failed: %s", exc)
    return {}


def build_runtime_context() -> dict[str, Any]:
    """Collect everything Friday should know about the runtime environment."""
    now_local = datetime.now().astimezone()
    iana = _iana_timezone()
    tz_city = _city_from_timezone(iana)
    user = ""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    host = ""
    try:
        host = socket.gethostname()
    except Exception:  # noqa: BLE001
        pass
    machine = f"{platform.system()} {platform.release()} ({platform.machine()})"

    location_bits: list[str] = []
    if tz_city:
        location_bits.append(tz_city)
    ip_loc = _ip_location()
    if ip_loc.get("city") and ip_loc["city"] != tz_city:
        location_bits.append(ip_loc["city"])
    if ip_loc.get("country"):
        location_bits.append(ip_loc["country"])
    location = ", ".join(location_bits)

    return {
        "now_local_iso": now_local.isoformat(timespec="seconds"),
        "now_local_human": now_local.strftime("%A %d %B %Y, %H:%M %Z"),
        "timezone": iana or _system_timezone_name(),
        "utc_offset": _utc_offset(),
        "language": _locale_lang(),
        "user": user,
        "hostname": host,
        "machine": machine,
        "location": location,
        "location_source": "ip+timezone" if ip_loc else "timezone",
    }


def to_prompt_block(ctx: dict[str, Any] | None = None) -> str:
    """Render the context as a single text block to prepend to the system prompt."""
    if ctx is None:
        ctx = build_runtime_context()
    lines = ["RUNTIME CONTEXT (gathered locally each session — use this to ground your answers):"]
    lines.append(f"- Current date and time: {ctx['now_local_human']}  ({ctx['now_local_iso']})")
    lines.append(f"- Timezone: {ctx['timezone']}  ({ctx['utc_offset']})")
    if ctx.get("location"):
        lines.append(f"- User location (best-effort, {ctx['location_source']}): {ctx['location']}")
    else:
        lines.append("- User location: unknown — ask the user if location matters for the task.")
    if ctx.get("user"):
        lines.append(f"- macOS user: {ctx['user']}@{ctx.get('hostname') or 'mac'}")
    lines.append(f"- Machine: {ctx['machine']}")
    lines.append(f"- System language: {ctx['language']}")
    lines.append(
        "Treat these facts as ground truth for date/place reasoning. If the user contradicts "
        "any of them, trust the user — they may be travelling or be at another machine."
    )
    return "\n".join(lines)


__all__ = ["build_runtime_context", "to_prompt_block"]
