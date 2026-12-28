"""Normalisasi URL untuk deduplikasi dan resolusi link relatif."""

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

TRACKING_PARAMS = {
    "fbclid", "gclid", "gbraid", "wbraid", "ref", "src",
    "source", "from", "via", "output", "amp", "igshid", "mc_cid", "mc_eid",
    "share",
}
_AMP_PATH_RE = re.compile(r"/amp/?$", re.IGNORECASE)


def absolute_url(href: str, base: str) -> str:
    """Menangani link absolut, relatif (/path), protocol-relative (//host), dan '../'."""
    return urljoin(base, (href or "").strip())


def normalize_url(url: str, base: str | None = None) -> str:
    """Buang parameter pelacakan, 'www.'/mobile/AMP, trailing slash, dan fragment."""
    if base:
        url = absolute_url(url, base)
    parts = urlsplit((url or "").strip())
    scheme = parts.scheme.lower()
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    for prefix in ("m.", "amp.", "mobile."):
        if host.startswith(prefix) and "." in host[len(prefix):]:
            host = host[len(prefix):]
            break
    path = parts.path
    while _AMP_PATH_RE.search(path):
        path = _AMP_PATH_RE.sub("", path)
    path = path.rstrip("/") or "/"
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def title_key(title: str) -> str:
    """Kunci pembanding judul untuk dedup antar sumber (AMP/redirect)."""
    return "".join(ch for ch in (title or "").lower() if ch.isalnum())
