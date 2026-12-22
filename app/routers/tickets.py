from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.security import get_current_user, require_roles
from app.config import settings
from app.db.models import Conversation, User
from app.db.postgres import get_db, get_session_factory
from app.routers.chat import stream_reply
from app.services.audit import record_audit
from app.services.generation import is_generating
from app.tickets.hosts import alert_signature
from app.tickets.models import Ticket, TicketSourceError
from app.tickets.provider import CsvTicketProvider, get_ticket_provider, related_tickets

router = APIRouter(tags=["tickets"])

ANALYSIS_PROMPT = "Analyse this ticket."


def is_assigned_to(ticket: Ticket, user: User) -> bool:
    """Match a ticket's "Assigned to" against the user's display name, username or e-mail."""
    assignee = ticket.assigned_to.strip().lower()
    if not assignee:
        return False
    names = {user.username.lower(), user.email.lower(), user.email.split("@")[0].lower()}
    if user.display_name:
        names.add(user.display_name.strip().lower())
    return assignee in names


def _source_error(exc: TicketSourceError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))


def _get_ticket_or_404(number: str) -> Ticket:
    try:
        ticket = get_ticket_provider().get_ticket(number)
    except TicketSourceError as exc:
        raise _source_error(exc) from exc
    if not ticket:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Ticket {number} not found")
    return ticket


async def _ticket_conversations(db: AsyncSession, user: User) -> dict[str, Conversation]:
    """The user's most recent conversation per ticket number."""
    res = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user.id, Conversation.incident_number.is_not(None))
        .order_by(Conversation.updated_at.desc())
    )
    found: dict[str, Conversation] = {}
    for convo in res.scalars().all():
        found.setdefault(convo.incident_number, convo)
    return found


@router.get("/tickets")
async def list_tickets(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Every ticket in the source, each flagged with whether it is assigned to the signed-in user."""
    provider = get_ticket_provider()
    try:
        tickets = provider.list_tickets()
    except TicketSourceError as exc:
        raise _source_error(exc) from exc

    convos = await _ticket_conversations(db, current_user)

    hosts: dict[str, int] = {}
    signatures: dict[str, int] = {}
    keyed = []
    for t in tickets:
        sig = alert_signature(t.short_description, t.host)
        keyed.append((t, sig))
        if t.host:
            hosts[t.host.lower()] = hosts.get(t.host.lower(), 0) + 1
        signatures[sig] = signatures.get(sig, 0) + 1

    items = []
    for t, sig in keyed:
        same_host = hosts.get(t.host.lower(), 1) - 1 if t.host else 0
        same_alert = signatures.get(sig, 1) - 1
        convo = convos.get(t.number)
        items.append(
            {
                **t.summary(),
                "assigned_to_me": is_assigned_to(t, current_user),
                "same_host_count": same_host,
                "same_alert_count": same_alert,
                "conversation_id": convo.id if convo else None,
                "last_viewed_at": convo.updated_at.isoformat() if convo else None,
            }
        )
    return {"source": provider.name, "tickets": items}


@router.get("/tickets/recent")
async def recent_tickets(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Tickets the user has opened in the workspace, most recent first."""
    convos = await _ticket_conversations(db, current_user)
    provider = get_ticket_provider()
    items = []
    for number, convo in convos.items():
        try:
            ticket = provider.get_ticket(number)
        except TicketSourceError:
            ticket = None
        items.append(
            {
                "number": number,
                "conversation_id": convo.id,
                "updated_at": convo.updated_at.isoformat(),
                "short_description": ticket.short_description if ticket else convo.title,
                "priority_level": ticket.priority_level if ticket else 9,
                "state": ticket.state if ticket else None,
                "host": ticket.host if ticket else None,
                "available": ticket is not None,
            }
        )
    items.sort(key=lambda i: i["updated_at"], reverse=True)
    return items


@router.get("/tickets/{number}")
async def get_ticket(
    number: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    ticket = _get_ticket_or_404(number)
    provider = get_ticket_provider()
    convo = (await _ticket_conversations(db, current_user)).get(ticket.number)
    return {
        **ticket.summary(),
        "created_by": ticket.created_by,
        "description": ticket.description,
        "work_notes": [{"at": n.at, "author": n.author, "text": n.text} for n in ticket.work_notes],
        "attachments": [
            {"name": a.name, "size_bytes": a.size_bytes, "line_count": a.line_count} for a in ticket.attachments
        ],
        "machine": provider.get_machine(ticket.host),
        "related": related_tickets(provider, ticket),
        "enriched": ticket.enriched,
        "conversation_id": convo.id if convo else None,
        # True while an answer for this ticket is still being written (re-join it with /attach).
        "generating": is_generating(convo.id if convo else None),
    }


@router.get("/tickets/{number}/attachments/{name}", response_class=PlainTextResponse)
async def get_attachment(number: str, name: str, _: User = Depends(get_current_user)):
    ticket = _get_ticket_or_404(number)
    try:
        text = get_ticket_provider().read_attachment(ticket.number, name)
    except TicketSourceError as exc:
        raise _source_error(exc) from exc
    if text is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Attachment {name} not found")
    return PlainTextResponse(text, headers={"Cache-Control": "no-store"})


@router.post("/tickets/{number}/analyze")
async def analyze_ticket(
    number: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> StreamingResponse:
    """Stream an assessment built from everything in the ticket. Reuses the ticket's conversation, so
    re-running adds a fresh assessment under the previous one and follow-ups keep their history."""
    ticket = _get_ticket_or_404(number)
    convo = (await _ticket_conversations(db, current_user)).get(ticket.number)
    if convo is None:
        convo = Conversation(
            user_id=current_user.id,
            title=f"{ticket.number} · {ticket.short_description}"[:255],
            incident_number=ticket.number,
        )
        db.add(convo)
        await db.flush()
    return await stream_reply(db, session_factory, convo, ANALYSIS_PROMPT, analysis=True)


@router.delete("/tickets/{number}/recent")
async def forget_ticket(
    number: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove a ticket from Recent issues, discarding its analysis and follow-ups."""
    res = await db.execute(
        select(Conversation).where(
            Conversation.user_id == current_user.id, Conversation.incident_number == number.strip().upper()
        )
    )
    removed = 0
    for convo in res.scalars().all():
        await db.delete(convo)
        removed += 1
    await db.commit()
    return {"removed": removed}


# ---- Admin: ticket source settings ------------------------------------------------------------------


def _servicenow_settings() -> dict:
    return {
        "enabled": settings.SERVICENOW_ENABLED,
        "instance_url": settings.SERVICENOW_INSTANCE_URL,
        "username": settings.SERVICENOW_USERNAME,
        "password_set": bool(settings.SERVICENOW_PASSWORD),
        "ticket_query": settings.SERVICENOW_TICKET_QUERY,
        "connected": False,
    }


@router.get("/admin/ticket-source")
async def ticket_source_status(_: User = Depends(require_roles("admin"))):
    return {
        **get_ticket_provider().status(),
        "configured_source": settings.TICKET_SOURCE,
        "evidence_char_budget": settings.TICKET_EVIDENCE_CHAR_BUDGET,
        "servicenow": _servicenow_settings(),
    }


@router.post("/admin/ticket-source/csv")
async def upload_ticket_csv(
    file: UploadFile = File(...),
    admin: User = Depends(require_roles("admin")),
    db: AsyncSession = Depends(get_db),
):
    """Replace the ticket export. The previous file is kept as <name>.previous.csv."""
    provider = get_ticket_provider()
    if not isinstance(provider, CsvTicketProvider):
        raise HTTPException(status_code=400, detail="CSV upload only applies when TICKET_SOURCE=csv")

    raw = await file.read(settings.MAX_UPLOAD_BYTES + 1)
    if len(raw) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large")
    try:
        report = provider.replace_csv(raw)
    except TicketSourceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await record_audit(
        db,
        actor_id=admin.id,
        action="TICKET_SOURCE_CSV_REPLACED",
        target_type="ticket_source",
        details={"filename": file.filename, "rows": report["rows"], "unmapped": report["unmapped"]},
    )
    await db.commit()
    return {"rows": report["rows"], "unmapped_columns": report["unmapped"]}
