"""Web search and page-fetch tools for Friday."""

from __future__ import annotations

import html
import ipaddress
import re
import socket
from urllib.parse import quote_plus, urljoin, urlparse

import requests


def _maybe_mirror_to_browser(url: str, *, label: str = "") -> None:
    """If `mirror_search_to_browser` is enabled, open `url` in the default browser.

    Failures here are intentionally swallowed: the *tool result* (text to the
    model) is the primary deliverable, and a browser glitch must never break
    the call. Uses `friday.tools.browser.open_url` so it goes through the same
    AppleScript path as the model-callable `open_url` tool.
    """
    try:
        from friday.core.settings import get as _get_settings

        if not _get_settings().mirror_search_to_browser:
            return
    except Exception:  # noqa: BLE001 - never crash a tool on a settings read
        return
    try:
        from friday.tools.browser import open_url as _open_url

        _open_url(url)
    except Exception:  # noqa: BLE001 - browser open is best-effort
        return


def _topic_text(topic: dict) -> list[str]:
    items: list[str] = []
    if "Text" in topic and topic["Text"]:
        items.append(str(topic["Text"]))
    for nested in topic.get("Topics", []) or []:
        if isinstance(nested, dict) and nested.get("Text"):
            items.append(str(nested["Text"]))
    return items


def search_web(query: str, num_results: int = 5) -> str:
    """Search the web using DuckDuckGo Instant Answers, with a simple HTML fallback."""
    if not query.strip():
        return "No search query provided."
    num_results = max(1, min(int(num_results or 5), 10))

    # Optional visual mirror: if the user enabled `mirror_search_to_browser`,
    # open the same DDG SERP in the default browser so they can SEE what
    # Friday is searching while the tool also returns text to the model.
    _maybe_mirror_to_browser(
        f"https://duckduckgo.com/?q={quote_plus(query)}",
        label=f"search: {query}",
    )

    try:
        response = requests.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": 1, "skip_disambig": 1},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001 - tools should return errors as strings
        return f"Web search failed: {exc}"

    results: list[str] = []
    abstract = data.get("AbstractText")
    if abstract:
        results.append(str(abstract))

    for topic in data.get("RelatedTopics", []) or []:
        if not isinstance(topic, dict):
            continue
        for text in _topic_text(topic):
            if text not in results:
                results.append(text)
            if len(results) >= num_results:
                break
        if len(results) >= num_results:
            break

    if results:
        lines = [f"Search results for {query!r}:"]
        lines.extend(f"{idx}. {text}" for idx, text in enumerate(results[:num_results], start=1))
        return "\n".join(lines)

    # DuckDuckGo's JSON Instant Answers API is empty for ~80% of natural-language
    # queries. Fall back to scraping their HTML SERP, which gives us real title +
    # snippet + URL triples. Same brand, no API key, no Google rate limit.
    html_results = _duckduckgo_html_search(query, num_results)
    if html_results:
        lines = [f"Search results for {query!r}:"]
        for idx, (title, snippet, url) in enumerate(html_results, start=1):
            lines.append(f"{idx}. {title}\n   {snippet}\n   {url}")
        return "\n".join(lines)

    return (
        f"No search results found for {query!r}. "
        f"Try fetch_url('https://duckduckgo.com/?q={quote_plus(query)}') "
        "or refine the query."
    )


_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>'
    r'.*?<a[^>]+class="result__snippet"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)


def _duckduckgo_html_search(query: str, num_results: int) -> list[tuple[str, str, str]]:
    """Scrape DuckDuckGo's HTML search page. Returns list of (title, snippet, url)."""
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
        ),
        "Accept": "text/html",
    }
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers=headers,
            timeout=12,
        )
    except Exception:  # noqa: BLE001
        return []
    if not resp.ok:
        return []

    body = resp.text or ""
    out: list[tuple[str, str, str]] = []
    for match in _DDG_RESULT_RE.finditer(body):
        raw_url, raw_title, raw_snippet = match.group(1), match.group(2), match.group(3)
        title = _strip_html(raw_title)
        snippet = _strip_html(raw_snippet)
        # DuckDuckGo wraps outbound URLs in a redirector; extract the real target.
        real_url = _unwrap_ddg_url(raw_url)
        if title and real_url:
            out.append((title, snippet, real_url))
        if len(out) >= num_results:
            break
    return out


def _unwrap_ddg_url(href: str) -> str:
    """DuckDuckGo wraps result URLs as `/l/?uddg=ENCODED_URL`. Pull out the target."""
    from urllib.parse import parse_qs, unquote, urlparse as _urlparse

    href = (href or "").strip()
    if not href:
        return ""
    parsed = _urlparse(href if href.startswith("http") else f"https://duckduckgo.com{href}")
    qs = parse_qs(parsed.query)
    if "uddg" in qs:
        return unquote(qs["uddg"][0])
    return href


# ---------------------------------------------------------------------------
# fetch_url — read a page's text so the model can synthesise content without
# needing the user to open a browser. Generic; works on any HTML page.
# ---------------------------------------------------------------------------

_DROP_TAGS = re.compile(
    r"<(script|style|noscript|svg|nav|footer|header|form|iframe)\b[^>]*>.*?"
    r"</\1>",
    re.IGNORECASE | re.DOTALL,
)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n{3,}")


def _strip_html(raw: str) -> str:
    """Best-effort HTML → plain text. No external dependency on bs4 so this
    works in a minimal-deps environment; readability is good enough for the
    model to summarise a normal article or listing page."""
    cleaned = _DROP_TAGS.sub(" ", raw)
    # Promote block-level tags into newlines so the result has line structure.
    cleaned = re.sub(r"</(p|div|section|article|li|tr|h[1-6])>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
    text = _TAG.sub("", cleaned)
    text = html.unescape(text)
    # Normalise whitespace.
    text = _WS.sub(" ", text)
    text = _BLANK_LINES.sub("\n\n", text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def fetch_url(url: str, max_chars: int = 6000) -> str:
    """Fetch a URL and return readable text content (HTML stripped).

    Useful when the model needs to actually *read* a page rather than just
    open it in a browser. Output is truncated to `max_chars` to keep the
    realtime context manageable (default 6000 characters ≈ a few k tokens).
    """
    if not url or not isinstance(url, str):
        return "Error: a non-empty URL string is required."
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return f"Error: only http/https URLs are supported (got {parsed.scheme or 'no scheme'})."
    safety_error = _url_safety_error(url)
    if safety_error:
        return f"Error: URL is not allowed: {safety_error}."
    try:
        cap = max(500, min(int(max_chars or 6000), 20000))
    except (TypeError, ValueError):
        cap = 6000

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    current_url = url
    try:
        for _redirect in range(6):
            resp = requests.get(
                current_url,
                headers=headers,
                timeout=15,
                allow_redirects=False,
            )
            if resp.is_redirect or resp.is_permanent_redirect:
                location = resp.headers.get("Location", "")
                if not location:
                    return "Error: redirect response omitted a Location header."
                next_url = urljoin(current_url, location)
                safety_error = _url_safety_error(next_url)
                if safety_error:
                    return (
                        "Error: redirect target is not allowed: "
                        f"{safety_error}."
                    )
                current_url = next_url
                continue
            break
        else:
            return "Error: URL exceeded the maximum redirect count."
    except Exception as exc:  # noqa: BLE001 - return errors as strings
        return f"Error fetching {url}: {exc}"

    if resp.status_code in {401, 403, 429}:
        return (
            f"Error: {url} returned HTTP {resp.status_code} (blocked/rate-limited). "
            "Try a different URL from search results, prefer publisher-owned pages "
            "over aggregator SPAs, or if the data truly requires paid/authenticated "
            "access call `request_capability(<name>, <reason>, <suggested_action>)` "
            "and use the user-provided credentials via fetch_url."
        )
    if not resp.ok:
        return f"Error: {url} returned HTTP {resp.status_code}."
    ctype = resp.headers.get("Content-Type", "")
    body = resp.text or ""
    if "html" in ctype.lower() or "<html" in body[:500].lower():
        text = _strip_html(body)
    else:
        text = body
    text = text.strip()
    if not text:
        return f"Fetched {url} but body is empty or only contained tags/whitespace."

    # Detect the common bot-block / SPA / consent-wall fingerprints so the
    # caller (the model) knows the page is not actually readable. These
    # patterns return clean human text but no real content — the worst case,
    # because the model would otherwise assume the fetch succeeded.
    block_signal = _classify_block(text)
    if block_signal:
        return (
            f"Error: {url} returned a {block_signal} — page content is not "
            "readable from a plain HTTP fetch. Recommended pivots: pick a "
            "different URL from your search results, prefer publisher-owned "
            "pages over aggregator SPAs, or if the data is gated behind paid "
            "or authenticated access call `request_capability(<name>, <reason>, "
            "<suggested_action>)` so the user can provide credentials."
        )

    truncated = len(text) > cap
    snippet = text[:cap]
    suffix = (
        f"\n\n[truncated — showing first {cap} of {len(text)} characters]"
        if truncated
        else ""
    )
    return f"Fetched {url} ({len(text)} chars, type={ctype or 'unknown'}):\n\n{snippet}{suffix}"


def _url_safety_error(url: str) -> str:
    """Reject credentials and addresses that could reach local/internal services."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return "only http and https are supported"
        if parsed.username or parsed.password:
            return "embedded URL credentials are forbidden"
        hostname = (parsed.hostname or "").strip().rstrip(".")
        if not hostname:
            return "hostname is missing"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(
                hostname, port, type=socket.SOCK_STREAM
            )
        }
        if not addresses:
            return "hostname did not resolve"
        for raw in addresses:
            address = ipaddress.ip_address(raw.split("%", 1)[0])
            if (
                address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_multicast
                or address.is_reserved
                or address.is_unspecified
            ):
                return f"hostname resolves to non-public address {address}"
    except (OSError, ValueError) as exc:
        return f"URL validation failed: {exc}"
    return ""


_BLOCK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Cloudflare bot challenge", re.compile(r"\b(challenge[- ]validation|just a moment|cf[-_]ray|attention required|enable javascript and cookies)\b", re.IGNORECASE)),
    ("cookie/consent wall", re.compile(r"\b(before you continue|we use cookies|accept all cookies|i agree to the terms|consent required)\b", re.IGNORECASE)),
    ("JS-only SPA shell", re.compile(r"^[\s]*[A-Za-z][A-Za-z\s\.,]{0,40}\s*$")),  # tiny single-line text only
    ("captcha gate", re.compile(r"\b(captcha|recaptcha|hcaptcha|please verify you are human)\b", re.IGNORECASE)),
    ("login wall", re.compile(r"\b(sign in to (?:continue|view|see)|please log in)\b", re.IGNORECASE)),
]


def _classify_block(text: str) -> str:
    """Return a short human label if `text` looks like a bot-block/SPA/consent wall, else ''."""
    if len(text) < 60 and len(text.split()) < 8:
        return "near-empty JS-only response"
    head = text[:1500]
    for label, pattern in _BLOCK_PATTERNS:
        if pattern.search(head):
            return label
    return ""
