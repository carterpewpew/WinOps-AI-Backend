import json
import time
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.db.models import Conversation, Message, User
from app.db.postgres import AsyncSessionLocal, get_db
from app.llm.ollama_client import stream_chat_completion
from app.rag.prompt import build_rag_messages
from app.rag.retriever import retrieve_relevant_chunks

router = APIRouter(prefix="/chat", tags=["chat"])


class ChatStreamRequest(BaseModel):
    conversation_id: str | None = None
    message: str
    category: str | None = "All"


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
    convos = result.scalars().all()
    return [
        {
            "id": c.id,
            "title": c.title,
            "incident_number": c.incident_number,
            "updated_at": c.updated_at.isoformat(),
        }
        for c in convos
    ]


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == current_user.id)
    )
    convo = result.scalar_one_or_none()
    if not convo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    msgs_res = await db.execute(
        select(Message).where(Message.conversation_id == convo.id).order_by(Message.created_at.asc())
    )
    msgs = msgs_res.scalars().all()
    return {
        "id": convo.id,
        "title": convo.title,
        "incident_number": convo.incident_number,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": m.citations_json or [],
                "latency_ms": m.latency_ms,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ],
    }


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == current_user.id)
    )
    convo = result.scalar_one_or_none()
    if not convo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    await db.delete(convo)
    await db.commit()
    return {"deleted": True}


@router.post("/stream")
async def stream_chat(
    payload: ChatStreamRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_text = payload.message.strip()
    if not user_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message cannot be empty")

    # 1. Load or create conversation
    if payload.conversation_id:
        res = await db.execute(
            select(Conversation).where(
                Conversation.id == payload.conversation_id,
                Conversation.user_id == current_user.id,
            )
        )
        convo = res.scalar_one_or_none()
        if not convo:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    else:
        title = user_text[:56] + ("..." if len(user_text) > 56 else "")
        convo = Conversation(user_id=current_user.id, title=title)
        db.add(convo)
        await db.flush()

    # Load prior messages for context
    hist_res = await db.execute(
        select(Message).where(Message.conversation_id == convo.id).order_by(Message.created_at.asc())
    )
    history = [{"role": m.role, "content": m.content} for m in hist_res.scalars().all()]

    # Persist user message
    user_msg = Message(conversation_id=convo.id, role="user", content=user_text)
    db.add(user_msg)
    await db.commit()

    convo_id = convo.id
    incident_ctx = f"ServiceNow Incident: {convo.incident_number}" if convo.incident_number else None

    async def event_generator():
        started = time.perf_counter()
        yield f"event: meta\ndata: {json.dumps({'conversation_id': convo_id})}\n\n"

        chunks = await retrieve_relevant_chunks(user_text, category=payload.category)
        citations = [
            {
                "doc_id": c["metadata"].get("doc_id"),
                "title": c["metadata"].get("title"),
                "version": c["metadata"].get("version"),
                "category": c["metadata"].get("category"),
                "heading": c["metadata"].get("heading"),
                "snippet": c["text"][:260],
                "score": c.get("rrf_score", c.get("score", 0)),
            }
            for c in chunks
        ]
        yield f"event: citations\ndata: {json.dumps(citations)}\n\n"

        llm_messages = build_rag_messages(
            user_query=user_text,
            retrieved_chunks=chunks,
            history=history,
            incident_context=incident_ctx,
        )

        full_response: list[str] = []
        try:
            async for token in stream_chat_completion(llm_messages):
                full_response.append(token)
                yield f"event: token\ndata: {json.dumps({'token': token})}\n\n"
        except Exception as exc:
            fallback = (
                f"\n\n> **Ollama Connection Notice:** Could not stream from local Ollama "
                f"(`{exc}`). Ensure Ollama is running and the configured model is pulled.\n\n"
                f"Retrieved **{len(citations)}** matching approved knowledge passages."
            )
            full_response.append(fallback)
            yield f"event: token\ndata: {json.dumps({'token': fallback})}\n\n"

        latency_ms = int((time.perf_counter() - started) * 1000)
        assistant_text = "".join(full_response)

        async with AsyncSessionLocal() as save_db:
            assistant_msg = Message(
                conversation_id=convo_id,
                role="assistant",
                content=assistant_text,
                citations_json=citations,
                latency_ms=latency_ms,
            )
            save_db.add(assistant_msg)
            await save_db.commit()

        yield f"event: done\ndata: {json.dumps({'latency_ms': latency_ms})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
