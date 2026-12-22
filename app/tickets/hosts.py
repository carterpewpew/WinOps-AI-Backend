"""Heuristics for pulling a host name and an alert "signature" out of a ticket's short description.

Monitoring integrations write short descriptions in a few recognisable shapes:
  "<host> failed check '<check>'"
  "<Customer> - <ENV> - <host> - <alert text>"
  "<Customer> - <host> - <alert text>"
A live ServiceNow source would use the record's configuration item (cmdb_ci) instead.
"""

import re

ENVIRONMENTS = {"PROD", "PRD", "DEV", "UAT", "QA", "TEST", "STG", "STAGE", "DR"}

_CHECK_RE = re.compile(r"^\s*(?P<host>[A-Za-z0-9][\w.-]*)\s+failed check\s+'(?P<check>[^']+)'", re.IGNORECASE)
_HOSTLIKE_RE = re.compile(r"^[A-Za-z0-9][\w.-]*\d[\w.-]*$")


def _looks_like_host(token: str) -> bool:
    return bool(_HOSTLIKE_RE.match(token)) and " " not in token


def extract_host(short_description: str) -> str | None:
    text = short_description.strip()
    m = _CHECK_RE.match(text)
    if m:
        return m.group("host")

    parts = [p.strip() for p in text.split(" - ")]
    if len(parts) >= 4 and parts[1].upper() in ENVIRONMENTS and _looks_like_host(parts[2]):
        return parts[2]
    if len(parts) >= 3 and _looks_like_host(parts[1]):
        return parts[1]
    return None


def alert_signature(short_description: str, host: str | None) -> str:
    """A normalised description of *what* fired, independent of *where* it fired."""
    text = short_description.strip()
    m = _CHECK_RE.match(text)
    if m:
        return f"check:{m.group('check').lower()}"

    parts = [p.strip() for p in text.split(" - ")]
    if host and host in parts:
        text = " - ".join(parts[parts.index(host) + 1 :])
    text = text.lower()
    text = re.sub(r"\(cut off on screen\)", "", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()
