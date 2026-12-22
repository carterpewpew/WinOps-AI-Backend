"""Ticket sources.

The app only talks to a `TicketProvider`. Today that is `CsvTicketProvider`, which reads a ticket-list
export (the columns ServiceNow's list view exports) plus optional demo enrichment that stands in for
the parts of a real ticket an export does not contain:

    <TICKET_DATA_DIR>/
        tickets.csv                     ticket rows (required)
        machines/*.json                 {host: {os, role, disks, ...}}       stands in for the CMDB CI
        enrichment/*.json               {number: {description, work_notes, ci}}
        attachments/<NUMBER>/<file>     log files attached to the ticket

`ServiceNowTicketProvider` is the placeholder for the live integration (TICKET_SOURCE=servicenow).
"""

import csv
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from app.config import settings
from app.tickets.hosts import alert_signature, extract_host
from app.tickets.models import AttachmentInfo, Ticket, TicketSourceError, WorkNote

logger = logging.getLogger("winops.tickets")

ATTACHMENT_EXTENSIONS = {".log", ".txt", ".json", ".csv"}
MAX_ATTACHMENT_BYTES = 512 * 1024

# Canonical field -> accepted column headers (lower-cased). Covers ServiceNow list-view exports
# ("Short Description") and raw table exports ("short_description").
CSV_COLUMNS: dict[str, list[str]] = {
    "number": ["number"],
    "priority": ["priority"],
    "opened_at": ["created", "opened", "opened_at", "sys_created_on"],
    "follow_up": ["follow up", "follow_up"],
    "state": ["state"],
    "location": ["location"],
    "task_type": ["task type", "type", "sys_class_name"],
    "short_description": ["short description", "short_description"],
    "assigned_to": ["assigned to", "assigned_to"],
    "assignment_group": ["assignment group", "assignment_group"],
    "opened_by": ["opened by", "opened_by"],
    "created_by": ["created by", "sys_created_by"],
    "description": ["description"],
    "host": ["configuration item", "cmdb_ci", "ci"],
}
REQUIRED_COLUMNS = ("number", "short_description")

_DATE_FORMATS = (
    "%Y-%m-%d %I:%M:%S %p",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%m/%d/%Y %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
)


def parse_datetime(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _clean_location(value: str) -> str:
    # ServiceNow exports sometimes prefix values with "`-" to force sort order.
    return re.sub(r"^[`'\-\s]+", "", value or "").strip()


def map_columns(headers: list[str]) -> tuple[dict[str, str], list[str]]:
    """Return ({field: header}, [unmapped headers])."""
    by_lower = {h.strip().lower(): h for h in headers if h}
    mapping: dict[str, str] = {}
    for field_name, aliases in CSV_COLUMNS.items():
        for alias in aliases:
            if alias in by_lower:
                mapping[field_name] = by_lower[alias]
                break
    used = set(mapping.values())
    return mapping, [h for h in headers if h and h not in used]


def validate_csv_bytes(raw: bytes) -> dict[str, Any]:
    """Check an uploaded export before it replaces the current one. Raises TicketSourceError."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text))
    headers = reader.fieldnames or []
    mapping, unmapped = map_columns(headers)
    missing = [c for c in REQUIRED_COLUMNS if c not in mapping]
    if missing:
        raise TicketSourceError(
            "The file is missing required column(s): "
            + ", ".join(CSV_COLUMNS[c][0].title() for c in missing)
            + f". Found: {', '.join(headers) or 'no header row'}"
        )
    rows = [r for r in reader if (r.get(mapping["number"]) or "").strip()]
    if not rows:
        raise TicketSourceError("The file has a header row but no tickets.")
    return {"rows": len(rows), "mapped": mapping, "unmapped": unmapped}


class TicketProvider(Protocol):
    name: str

    def list_tickets(self) -> list[Ticket]: ...

    def get_ticket(self, number: str) -> Ticket | None: ...

    def get_machine(self, host: str | None) -> dict[str, Any] | None: ...

    def read_attachment(self, number: str, name: str) -> str | None: ...

    def status(self) -> dict[str, Any]: ...


@dataclass
class _Snapshot:
    fingerprint: tuple
    tickets: list[Ticket]
    by_number: dict[str, Ticket]
    machines: dict[str, dict[str, Any]]
    mapping: dict[str, str]
    unmapped: list[str]
    loaded_at: datetime
    warnings: list[str]


class CsvTicketProvider:
    name = "csv"

    def __init__(self, data_dir: str, csv_filename: str):
        self.data_dir = Path(data_dir)
        self.csv_path = self.data_dir / csv_filename
        self._snapshot: _Snapshot | None = None

    # ---- loading -------------------------------------------------------------------------------

    def _json_files(self, sub: str) -> list[Path]:
        folder = self.data_dir / sub
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def _attachment_dir(self, number: str) -> Path:
        return self.data_dir / "attachments" / number

    def _fingerprint(self) -> tuple:
        paths = [self.csv_path, *self._json_files("machines"), *self._json_files("enrichment")]
        attach_root = self.data_dir / "attachments"
        if attach_root.is_dir():
            paths.extend(sorted(p for p in attach_root.glob("*/*") if p.is_file()))
        return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p.exists())

    def _load_json_dicts(self, sub: str, warnings: list[str]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for path in self._json_files(sub):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                warnings.append(f"Skipped {sub}/{path.name}: {exc}")
                continue
            if isinstance(data, dict):
                merged.update(data)
        return merged

    def _list_attachments(self, number: str) -> list[AttachmentInfo]:
        folder = self._attachment_dir(number)
        if not folder.is_dir():
            return []
        items = []
        for path in sorted(folder.iterdir()):
            if not path.is_file() or path.suffix.lower() not in ATTACHMENT_EXTENSIONS:
                continue
            size = path.stat().st_size
            if size > MAX_ATTACHMENT_BYTES:
                continue
            with path.open("rb") as fh:
                lines = sum(1 for _ in fh)
            items.append(AttachmentInfo(name=path.name, size_bytes=size, line_count=lines))
        return items

    def _load(self) -> _Snapshot:
        if not self.csv_path.exists():
            raise TicketSourceError(
                f"No ticket export found at {self.csv_path}. Upload a CSV in Settings or copy one there."
            )
        fingerprint = self._fingerprint()
        if self._snapshot and self._snapshot.fingerprint == fingerprint:
            return self._snapshot

        warnings: list[str] = []
        raw = self.csv_path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        reader = csv.DictReader(io.StringIO(text))
        mapping, unmapped = map_columns(reader.fieldnames or [])
        missing = [c for c in REQUIRED_COLUMNS if c not in mapping]
        if missing:
            raise TicketSourceError(f"{self.csv_path.name} is missing required column(s): {', '.join(missing)}")

        machines_raw = self._load_json_dicts("machines", warnings)
        machines = {k.lower(): v for k, v in machines_raw.items() if isinstance(v, dict)}
        enrichment = self._load_json_dicts("enrichment", warnings)

        def col(row: dict[str, str], name: str) -> str:
            header = mapping.get(name)
            return (row.get(header) or "").strip() if header else ""

        tickets: list[Ticket] = []
        seen: set[str] = set()
        for row in reader:
            number = col(row, "number").upper()
            if not number or number in seen:
                continue
            seen.add(number)
            short = col(row, "short_description")
            extra = enrichment.get(number) if isinstance(enrichment.get(number), dict) else {}
            host = col(row, "host") or extra.get("ci") or extract_host(short)
            notes = [
                WorkNote(at=str(n.get("at", "")), author=str(n.get("author", "")), text=str(n.get("text", "")))
                for n in extra.get("work_notes", [])
                if isinstance(n, dict)
            ]
            tickets.append(
                Ticket(
                    number=number,
                    task_type=col(row, "task_type") or "Incident",
                    priority=col(row, "priority") or "Unknown",
                    state=col(row, "state") or "Unknown",
                    short_description=short,
                    opened_at=parse_datetime(col(row, "opened_at")),
                    follow_up=parse_datetime(col(row, "follow_up")),
                    location=_clean_location(col(row, "location")),
                    assigned_to=col(row, "assigned_to"),
                    assignment_group=col(row, "assignment_group"),
                    opened_by=col(row, "opened_by"),
                    created_by=col(row, "created_by"),
                    host=host or None,
                    description=str(extra.get("description") or col(row, "description") or ""),
                    work_notes=notes,
                    attachments=self._list_attachments(number),
                    enriched=bool(extra),
                )
            )

        tickets.sort(key=lambda t: t.opened_at or datetime.min, reverse=True)
        snapshot = _Snapshot(
            fingerprint=fingerprint,
            tickets=tickets,
            by_number={t.number: t for t in tickets},
            machines=machines,
            mapping=mapping,
            unmapped=unmapped,
            loaded_at=datetime.now(),
            warnings=warnings,
        )
        self._snapshot = snapshot
        logger.info("Loaded %d tickets from %s (%d machines).", len(tickets), self.csv_path, len(machines))
        return snapshot

    # ---- TicketProvider --------------------------------------------------------------------------

    def list_tickets(self) -> list[Ticket]:
        return list(self._load().tickets)

    def get_ticket(self, number: str) -> Ticket | None:
        return self._load().by_number.get(number.strip().upper())

    def get_machine(self, host: str | None) -> dict[str, Any] | None:
        if not host:
            return None
        return self._load().machines.get(host.lower())

    def read_attachment(self, number: str, name: str) -> str | None:
        ticket = self.get_ticket(number)
        if not ticket or name not in {a.name for a in ticket.attachments}:
            return None
        path = self._attachment_dir(ticket.number) / name
        return path.read_text(encoding="utf-8", errors="replace")

    def status(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "source": self.name,
            "data_dir": str(self.data_dir),
            "csv_file": self.csv_path.name,
            "csv_exists": self.csv_path.exists(),
        }
        try:
            snap = self._load()
        except TicketSourceError as exc:
            info["error"] = str(exc)
            return info
        info.update(
            {
                "ticket_count": len(snap.tickets),
                "csv_modified_at": datetime.fromtimestamp(self.csv_path.stat().st_mtime).isoformat(),
                "loaded_at": snap.loaded_at.isoformat(),
                "column_mapping": snap.mapping,
                "unmapped_columns": snap.unmapped,
                "machines": len(snap.machines),
                "enriched_tickets": sum(1 for t in snap.tickets if t.enriched),
                "tickets_with_attachments": sum(1 for t in snap.tickets if t.attachments),
                "warnings": snap.warnings,
            }
        )
        return info

    def replace_csv(self, raw: bytes) -> dict[str, Any]:
        report = validate_csv_bytes(raw)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if self.csv_path.exists():
            self.csv_path.replace(self.csv_path.with_suffix(".previous.csv"))
        self.csv_path.write_bytes(raw)
        self._snapshot = None
        return report


class ServiceNowTicketProvider:
    """Placeholder for the live integration. Selected with TICKET_SOURCE=servicenow."""

    name = "servicenow"
    _MESSAGE = (
        "The ServiceNow ticket source is not connected yet. Set TICKET_SOURCE=csv in the backend .env "
        "to use the exported ticket list."
    )

    def list_tickets(self) -> list[Ticket]:
        raise TicketSourceError(self._MESSAGE)

    def get_ticket(self, number: str) -> Ticket | None:
        raise TicketSourceError(self._MESSAGE)

    def get_machine(self, host: str | None) -> dict[str, Any] | None:
        return None

    def read_attachment(self, number: str, name: str) -> str | None:
        raise TicketSourceError(self._MESSAGE)

    def status(self) -> dict[str, Any]:
        return {"source": self.name, "error": self._MESSAGE}


_providers: dict[tuple, TicketProvider] = {}


def get_ticket_provider() -> TicketProvider:
    """Provider for the current settings (cached; settings changes in tests produce a new one)."""
    key = (settings.TICKET_SOURCE.lower(), settings.TICKET_DATA_DIR, settings.TICKET_CSV_FILENAME)
    provider = _providers.get(key)
    if provider is None:
        if key[0] == "servicenow":
            provider = ServiceNowTicketProvider()
        else:
            provider = CsvTicketProvider(settings.TICKET_DATA_DIR, settings.TICKET_CSV_FILENAME)
        _providers[key] = provider
    return provider


def related_tickets(provider: TicketProvider, ticket: Ticket) -> list[dict[str, Any]]:
    """Other tickets on the same host, and the same alert firing on other hosts."""
    signature = alert_signature(ticket.short_description, ticket.host)
    related: list[dict[str, Any]] = []
    for other in provider.list_tickets():
        if other.number == ticket.number:
            continue
        relation = None
        if ticket.host and other.host and other.host.lower() == ticket.host.lower():
            relation = "same_host"
        elif signature and alert_signature(other.short_description, other.host) == signature:
            relation = "same_alert"
        if relation:
            related.append({**other.summary(), "relation": relation})
    related.sort(key=lambda r: r["opened_at"] or "", reverse=True)
    related.sort(key=lambda r: r["relation"] != "same_host")  # stable: same host first, newest first within
    return related
