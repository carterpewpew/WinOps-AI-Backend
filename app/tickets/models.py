from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class WorkNote:
    at: str
    author: str
    text: str


@dataclass
class AttachmentInfo:
    name: str
    size_bytes: int
    line_count: int


@dataclass
class Ticket:
    """A ticket in ServiceNow terms. Field names follow ServiceNow's so a live source can fill them directly."""

    number: str
    task_type: str
    priority: str
    state: str
    short_description: str
    opened_at: datetime | None = None
    follow_up: datetime | None = None
    location: str = ""
    assigned_to: str = ""
    assignment_group: str = ""
    opened_by: str = ""
    created_by: str = ""
    # Configuration item (host). From the source record, else parsed from the short description.
    host: str | None = None
    description: str = ""
    work_notes: list[WorkNote] = field(default_factory=list)
    attachments: list[AttachmentInfo] = field(default_factory=list)
    enriched: bool = False

    @property
    def priority_level(self) -> int:
        """1 (critical) .. 5 (planning); 9 when unknown."""
        head = self.priority.strip()[:1]
        return int(head) if head.isdigit() else 9

    def summary(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "task_type": self.task_type,
            "priority": self.priority,
            "priority_level": self.priority_level,
            "state": self.state,
            "short_description": self.short_description,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
            "follow_up": self.follow_up.isoformat() if self.follow_up else None,
            "location": self.location,
            "assigned_to": self.assigned_to,
            "assignment_group": self.assignment_group,
            "opened_by": self.opened_by,
            "host": self.host,
            "attachment_count": len(self.attachments),
        }


class TicketSourceError(Exception):
    """The ticket source is missing, misconfigured or unreadable."""
