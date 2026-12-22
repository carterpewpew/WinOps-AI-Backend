import json
import logging
import time
from typing import Any

import asyncio
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.security import get_current_user
from app.db.models import Conversation, Message, User, utcnow
from app.db.postgres import get_db, get_session_factory
from app.config import settings
from app.integrations.servicenow import normalise_incident_number
from app.llm.ollama_client import stream_chat_completion
from app.rag.prompt import build_pasted_messages, build_ticket_messages
from app.rag.retriever import retrieve_relevant_chunks
from app.services.generation import Generation, get_generation, is_generating, start_generation, stop_generation
from app.tickets.context import build_ticket_context, is_incident, retrieval_query
from app.tickets.models import Ticket, TicketSourceError
from app.tickets.provider import get_ticket_provider

logger = logging.getLogger("winops.chat")

router = APIRouter(prefix="/chat", tags=["chat"])

STOPPED_MARKER = "\n\n_[Response stopped before completion]_"
STOPPED_EMPTY = "_Stopped before any answer was written._"


class ChatStreamRequest(BaseModel):
    conversation_id: str | None = None
    message: str
    category: str | None = "All"


class ConversationUpdateRequest(BaseModel):
    title: str | None = None
    # Empty string unlinks the incident.
    incident_number: str | None = None


def _conversation_summary(c: Conversation) -> dict[str, Any]:
    return {
        "id": c.id,
        "title": c.title,
        "incident_number": c.incident_number,
        "updated_at": c.updated_at.isoformat(),
    }


async def _get_owned_conversation(db: AsyncSession, conversation_id: str, user: User) -> Conversation:
    res = await db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user.id)
    )
    convo = res.scalar_one_or_none()
    if not convo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    return convo


@router.get("/conversations")
async def list_conversations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == current_user.id)
        .order_by(Conversation.updated_at.desc())
    )
    return [_conversation_summary(c) for c in result.scalars().all()]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    convo = await _get_owned_conversation(db, conversation_id, current_user)
    msgs_res = await db.execute(
        select(Message).where(Message.conversation_id == convo.id).order_by(Message.created_at.asc())
    )
    return {
        **_conversation_summary(convo),
        "generating": is_generating(convo.id),
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": m.citations_json or [],
                "latency_ms": m.latency_ms,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs_res.scalars().all()
        ],
    }


@router.patch("/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: str,
    payload: ConversationUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    convo = await _get_owned_conversation(db, conversation_id, current_user)

    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title cannot be empty")
        convo.title = title[:255]

    if payload.incident_number is not None:
        raw = payload.incident_number.strip()
        if raw:
            try:
                convo.incident_number = normalise_incident_number(raw)
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        else:
            convo.incident_number = None

    convo.updated_at = utcnow()
    await db.commit()
    return _conversation_summary(convo)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    convo = await _get_owned_conversation(db, conversation_id, current_user)
    await db.delete(convo)
    await db.commit()
    return {"deleted": True}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def load_ticket(number: str | None) -> Ticket | None:
    """The ticket a conversation is about, or None if it has none or the source cannot supply it."""
    if not number:
        return None
    try:
        return get_ticket_provider().get_ticket(number)
    except TicketSourceError as exc:
        logger.warning("Ticket %s unavailable: %s", number, exc)
        return None


def ticket_prompt_context(ticket: Ticket) -> str:
    provider = get_ticket_provider()
    files = []
    for att in ticket.attachments:
        text = provider.read_attachment(ticket.number, att.name)
        if text is not None:
            files.append((att.name, text))
    return build_ticket_context(
        ticket,
        provider.get_machine(ticket.host),
        files,
        settings.TICKET_EVIDENCE_CHAR_BUDGET,
    )


async def stream_reply(
    db: AsyncSession,
    session_factory: async_sessionmaker[AsyncSession],
    convo: Conversation,
    user_text: str,
    category: str | None = "All",
    *,
    analysis: bool = False,
) -> StreamingResponse:
    """Persist the user's message, start writing the reply in the background, and stream it as SSE.

    The reply is saved when it finishes, even if the browser has gone; `attach` re-joins it.

    Conversations linked to a ticket get the whole ticket (record, machine and logs)
    in the prompt; others are free-form questions over the knowledge base.
    """
    if is_generating(convo.id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An answer is still being written.")

    # Prior messages become LLM history
    hist_res = await db.execute(
        select(Message).where(Message.conversation_id == convo.id).order_by(Message.created_at.asc())
    )
    history = [{"role": m.role, "content": m.content} for m in hist_res.scalars().all()]

    # Persist the user message and bump the conversation so it sorts to the top
    db.add(Message(conversation_id=convo.id, role="user", content=user_text))
    convo.updated_at = utcnow()
    await db.commit()

    convo_id = convo.id
    incident_number = convo.incident_number

    async def save_assistant_message(content: str, citations: list[dict], latency_ms: int) -> None:
        async with session_factory() as save_db:
            save_db.add(
                Message(
                    conversation_id=convo_id,
                    role="assistant",
                    content=content,
                    citations_json=citations,
                    latency_ms=latency_ms,
                )
            )
            res = await save_db.execute(select(Conversation).where(Conversation.id == convo_id))
            saved_convo = res.scalar_one_or_none()
            if saved_convo:
                saved_convo.updated_at = utcnow()
            await save_db.commit()

    async def work(gen: Generation) -> None:
        """Produce the reply. Runs in the background, so leaving the page does not stop it."""
        started = time.perf_counter()
        full_response: list[str] = []
        citations: list[dict] = []

        try:
            await gen.emit(_sse("meta", {"conversation_id": convo_id}))

            ticket = load_ticket(incident_number)
            if ticket:
                query = retrieval_query(ticket) if analysis else f"{user_text}\n{ticket.short_description}"
                chunks = await retrieve_relevant_chunks(query)
            else:
                # Pasted ticket: search with the pasted details, plus the follow-up question if any.
                query = user_text if not history else f"{user_text}\n{history[0]['content'][:400]}"
                chunks = await retrieve_relevant_chunks(query, category=category)

            citations = [
                {
                    "doc_id": c["metadata"].get("doc_id"),
                    "title": c["metadata"].get("title"),
                    "version": c["metadata"].get("version"),
                    "category": c["metadata"].get("category"),
                    "os_scope": c["metadata"].get("os_scope"),
                    "heading": c["metadata"].get("heading"),
                    "snippet": c["text"][:260],
                    "score": c.get("rrf_score", c.get("score", 0)),
                }
                for c in chunks
            ]
            await gen.emit(_sse("citations", citations))

            if ticket:
                llm_messages = build_ticket_messages(
                    user_query=user_text,
                    ticket_context=ticket_prompt_context(ticket),
                    retrieved_chunks=chunks,
                    history=history,
                    analysis=analysis,
                    incident=is_incident(ticket),
                )
            else:
                llm_messages = build_pasted_messages(
                    user_query=user_text,
                    retrieved_chunks=chunks,
                    history=history,
                )

            try:
                async for token in stream_chat_completion(llm_messages):
                    full_response.append(token)
                    await gen.emit(_sse("token", {"token": token}))
            except Exception as exc:  # noqa: BLE001 - surface LLM failures in the chat
                fallback = (
                    f"\n\n> **Ollama Connection Notice:** Could not stream from local Ollama "
                    f"(`{exc}`). Ensure Ollama is running and the configured model is pulled.\n\n"
                    f"Retrieved **{len(citations)}** matching approved knowledge passages."
                )
                full_response.append(fallback)
                await gen.emit(_sse("token", {"token": fallback}))

            latency_ms = int((time.perf_counter() - started) * 1000)
            await save_assistant_message("".join(full_response), citations, latency_ms)
            await gen.emit(_sse("done", {"latency_ms": latency_ms}))
        except asyncio.CancelledError:
            # Stopped by the user: keep what was written so far, clearly marked as incomplete.
            latency_ms = int((time.perf_counter() - started) * 1000)
            content = "".join(full_response) + STOPPED_MARKER if full_response else STOPPED_EMPTY
            try:
                await save_assistant_message(content, citations, latency_ms)
            except Exception:  # noqa: BLE001
                logger.exception("Could not save stopped assistant response")
            await gen.emit(_sse("token", {"token": STOPPED_MARKER if full_response else STOPPED_EMPTY}))
            await gen.emit(_sse("done", {"latency_ms": latency_ms}))
            raise

    try:
        gen = start_generation(convo_id, work)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _event_stream(gen)


def _event_stream(gen: Generation) -> StreamingResponse:
    return StreamingResponse(
        gen.subscribe(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/conversations/{conversation_id}/attach")
async def attach_to_reply(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Re-join an answer that is still being written (or just finished): replays it from the start."""
    convo = await _get_owned_conversation(db, conversation_id, current_user)
    gen = get_generation(convo.id)
    if gen is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No answer is being written")
    return _event_stream(gen)


@router.post("/conversations/{conversation_id}/stop")
async def stop_reply(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Stop the answer being written. What was written so far is saved, marked as incomplete."""
    convo = await _get_owned_conversation(db, conversation_id, current_user)
    return {"stopped": stop_generation(convo.id)}


@router.post("/stream")
async def stream_chat(
    payload: ChatStreamRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
):
    user_text = payload.message.strip()
    if not user_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message cannot be empty")

    if payload.conversation_id:
        convo = await _get_owned_conversation(db, payload.conversation_id, current_user)
    else:
        title = user_text[:56] + ("..." if len(user_text) > 56 else "")
        convo = Conversation(user_id=current_user.id, title=title)
        db.add(convo)
        await db.flush()

    return await stream_reply(db, session_factory, convo, user_text, payload.category)
