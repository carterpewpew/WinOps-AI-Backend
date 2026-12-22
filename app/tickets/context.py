"""Turn a ticket, its machine and attached logs into prompt context for the LLM."""

import re
from typing import Any

from app.tickets.models import Ticket

_SIGNAL_RE = re.compile(
    r"\b(error|warn|warning|fail|failed|failure|critical|crit|denied|timed? ?out|unavailable|exhaust|"
    r"retried|stopped|terminated|unexpected|low|full|leak|exceed|threshold|alert|disconnect|refused)\b",
    re.IGNORECASE,
)

NON_INCIDENT_TYPES = {"catalog task", "change task", "problem task", "request", "change"}


def is_incident(ticket: Ticket) -> bool:
    return ticket.task_type.strip().lower() not in NON_INCIDENT_TYPES


def _fmt_machine(host: str, machine: dict[str, Any]) -> str:
    lines = [f"Host: {host}"]
    for label, key in [
        ("OS", "os"),
        ("Role", "role"),
        ("Environment", "environment"),
        ("Site", "site"),
        ("Platform", "platform"),
        ("CPU", "cpu"),
        ("Memory (GB)", "memory_gb"),
        ("IP", "ip"),
        ("Domain", "domain"),
        ("Last patched", "last_patched"),
        ("Uptime (days)", "uptime_days"),
    ]:
        value = machine.get(key)
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    disks = machine.get("disks") or []
    if disks:
        lines.append("Disks:")
        for d in disks:
            lines.append(
                f"  - {d.get('drive', '?')} {d.get('size_gb', '?')} GB, {d.get('free_gb', '?')} GB free"
                + (f" ({d['purpose']})" if d.get("purpose") else "")
            )
    software = machine.get("installed_software") or []
    if software:
        lines.append("Installed software: " + ", ".join(map(str, software)))
    changes = machine.get("recent_changes") or []
    if changes:
        lines.append("Recent changes:")
        for c in changes:
            lines.append(f"  - {c.get('date', '?')}: {c.get('change', '')}")
    if machine.get("notes"):
        lines.append(f"Notes: {machine['notes']}")
    return "\n".join(lines)


def _numbered(lines: list[str], keep: set[int] | None = None) -> str:
    """Prefix each line with its 1-based number; collapse runs of dropped lines into one marker."""
    out: list[str] = []
    skipped = 0
    for idx, line in enumerate(lines, start=1):
        if keep is not None and idx not in keep:
            skipped += 1
            continue
        if skipped:
            out.append(f"   [... {skipped} line(s) omitted ...]")
            skipped = 0
        out.append(f"{idx}| {line.rstrip()[:240]}")
    if skipped:
        out.append(f"   [... {skipped} line(s) omitted ...]")
    return "\n".join(out)


def _trim_to_budget(lines: list[str], budget: int) -> set[int]:
    """Choose which line numbers to keep: header, signal lines with neighbours, then the tail."""
    keep: list[int] = []
    chosen: set[int] = set()
    used = 0

    def add(i: int) -> bool:
        nonlocal used
        if i in chosen or not (1 <= i <= len(lines)):
            return True
        cost = len(lines[i - 1]) + 8
        if used + cost > budget:
            return False
        chosen.add(i)
        keep.append(i)
        used += cost
        return True

    for i in range(1, min(6, len(lines)) + 1):
        add(i)
    for i, line in enumerate(lines, start=1):
        if _SIGNAL_RE.search(line):
            for j in (i - 1, i, i + 1):
                if not add(j):
                    return chosen
    for i in range(len(lines), 0, -1):
        if not add(i):
            break
    return chosen


def format_evidence(files: list[tuple[str, str]], char_budget: int) -> str:
    """Line-numbered attachment text, trimmed to fit the budget while keeping original line numbers."""
    if not files:
        return "No log files are attached to this ticket."
    per_file = max(char_budget // len(files), 1200)
    blocks = []
    for name, text in files:
        lines = text.splitlines()
        total = sum(len(line) + 8 for line in lines)
        keep = None if total <= per_file else _trim_to_budget(lines, per_file)
        note = "" if keep is None else f", trimmed to the most relevant {len(keep)} lines"
        blocks.append(f"--- FILE: {name} ({len(lines)} lines{note}) ---\n{_numbered(lines, keep)}")
    return "\n\n".join(blocks)


def build_ticket_context(
    ticket: Ticket,
    machine: dict[str, Any] | None,
    attachments: list[tuple[str, str]],
    char_budget: int,
) -> str:
    lines = [
        f"Number: {ticket.number}",
        f"Type: {ticket.task_type} | Priority: {ticket.priority} | State: {ticket.state}",
    ]
    if ticket.opened_at:
        lines.append(f"Opened: {ticket.opened_at:%Y-%m-%d %H:%M:%S}")
    if ticket.follow_up:
        lines.append(f"Follow-up due: {ticket.follow_up:%Y-%m-%d %H:%M:%S}")
    if ticket.location:
        lines.append(f"Location: {ticket.location}")
    lines.append(f"Configuration item (host): {ticket.host or 'not identified'}")
    if ticket.opened_by:
        lines.append(f"Opened by: {ticket.opened_by}")
    lines.append(f"Short description: {ticket.short_description}")
    if ticket.description:
        lines.append(f"Description:\n{ticket.description.strip()}")
    if ticket.work_notes:
        lines.append("Work notes (oldest first):")
        lines.extend(f"- [{n.at}] {n.author}: {n.text}" for n in ticket.work_notes)

    sections = ["=== TICKET ===\n" + "\n".join(lines)]

    if ticket.host:
        sections.append(
            "=== MACHINE (configuration item) ===\n"
            + (_fmt_machine(ticket.host, machine) if machine else f"Host: {ticket.host}\nNo inventory record found.")
        )

    sections.append("=== ATTACHED EVIDENCE (line-numbered) ===\n" + format_evidence(attachments, char_budget))
    return "\n\n".join(sections)


def retrieval_query(ticket: Ticket) -> str:
    """Text used to search the knowledge base for a ticket."""
    return f"{ticket.short_description}\n{ticket.description[:400]}"
