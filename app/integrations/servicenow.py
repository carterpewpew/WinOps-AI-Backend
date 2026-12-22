import logging
import re

import httpx

from app.config import settings

logger = logging.getLogger("winops.servicenow")

INCIDENT_NUMBER_RE = re.compile(r"^[A-Z]{2,10}\d{4,12}$")

_FIELDS = "number,short_description,description,state,priority,impact,urgency,cmdb_ci,assignment_group,opened_at"


def normalise_incident_number(raw: str) -> str:
    """Upper-case and validate an incident number such as INC0012345."""
    value = raw.strip().upper()
    if not INCIDENT_NUMBER_RE.match(value):
        raise ValueError("Incident number must look like INC0012345")
    return value


def servicenow_configured() -> bool:
    return bool(settings.SERVICENOW_ENABLED and settings.SERVICENOW_INSTANCE_URL)


async def fetch_incident_context(number: str) -> str | None:
    """Return a short text summary of a ServiceNow incident, or None if unavailable.

    Uses the Table API with basic auth. Any failure is logged and ignored so chat
    still works when ServiceNow is slow, misconfigured or unreachable.
    """
    if not servicenow_configured():
        return None

    try:
        async with httpx.AsyncClient(
            base_url=settings.SERVICENOW_INSTANCE_URL.rstrip("/"),
            auth=(settings.SERVICENOW_USERNAME, settings.SERVICENOW_PASSWORD),
            timeout=10.0,
        ) as client:
            resp = await client.get(
                "/api/now/table/incident",
                params={
                    "sysparm_query": f"number={number}",
                    "sysparm_limit": "1",
                    "sysparm_fields": _FIELDS,
                    "sysparm_display_value": "true",
                },
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            results = resp.json().get("result", [])
    except Exception as exc:  # noqa: BLE001 - integration is best-effort
        logger.warning("ServiceNow lookup for %s failed: %s", number, exc)
        return None

    if not results:
        return None

    record = results[0]

    def field(name: str) -> str:
        value = record.get(name)
        if isinstance(value, dict):
            value = value.get("display_value") or value.get("value")
        return str(value or "").strip()

    lines = [f"Incident: {field('number') or number}"]
    for label, key in [
        ("Short description", "short_description"),
        ("State", "state"),
        ("Priority", "priority"),
        ("Impact", "impact"),
        ("Urgency", "urgency"),
        ("Configuration item", "cmdb_ci"),
        ("Assignment group", "assignment_group"),
        ("Opened", "opened_at"),
    ]:
        value = field(key)
        if value:
            lines.append(f"{label}: {value}")
    description = field("description")
    if description:
        lines.append(f"Description: {description[:1500]}")
    return "\n".join(lines)
