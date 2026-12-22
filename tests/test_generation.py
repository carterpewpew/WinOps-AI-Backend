"""Answers keep generating after the browser leaves; only an explicit stop cuts them short."""

import asyncio

import httpx

from app.main import app
from app.routers.chat import STOPPED_MARKER
from app.services.generation import start_generation
from tests.conftest import login, login_new_member
from tests.test_chat import _parse_sse


def test_reply_survives_subscriber_leaving():
    async def scenario():
        finished = asyncio.Event()

        async def work(gen):
            for i in range(5):
                await gen.emit(f"t{i}")
                await asyncio.sleep(0.01)
            finished.set()

        gen = start_generation("convo-leave", work)
        async for event in gen.subscribe():
            break  # the browser leaves after the first event

        await asyncio.wait_for(finished.wait(), 2)
        replay = [e async for e in gen.subscribe()]  # a returning browser gets everything
        assert replay == [f"t{i}" for i in range(5)]

    asyncio.run(scenario())


def _slow_llm(monkeypatch, started: asyncio.Event | None = None, tokens: int = 40):
    async def fake_retrieve(query, category=None, top_k=None):
        return []

    async def slow_stream(messages):
        for i in range(tokens):
            if i == 2 and started is not None:
                started.set()
            await asyncio.sleep(0.02)
            yield f"tok{i} "

    monkeypatch.setattr("app.routers.chat.retrieve_relevant_chunks", fake_retrieve)
    monkeypatch.setattr("app.routers.chat.stream_chat_completion", slow_stream)


def test_attach_replays_and_stop_saves_partial(client, monkeypatch):
    headers = login(client, "member")
    # A conversation to work in
    _slow_llm(monkeypatch, tokens=1)
    convo_id = _parse_sse(client.post("/api/chat/stream", json={"message": "hi"}, headers=headers).text)[0][1][
        "conversation_id"
    ]

    async def scenario():
        started = asyncio.Event()
        _slow_llm(monkeypatch, started)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as ac:
            first = asyncio.create_task(
                ac.post("/api/chat/stream", json={"message": "long one", "conversation_id": convo_id})
            )
            await asyncio.wait_for(started.wait(), 5)

            # A second request while it is still writing is refused
            busy = await ac.post("/api/chat/stream", json={"message": "again", "conversation_id": convo_id})
            assert busy.status_code == 409

            attached = asyncio.create_task(ac.post(f"/api/chat/conversations/{convo_id}/attach"))
            await asyncio.sleep(0.05)
            stop = await ac.post(f"/api/chat/conversations/{convo_id}/stop")
            assert stop.json() == {"stopped": True}

            for resp in (await first, await attached):
                events = _parse_sse(resp.text)
                text = "".join(d["token"] for e, d in events if e == "token")
                assert text.startswith("tok0 tok1 ") and text.endswith(STOPPED_MARKER)
                assert events[-1][0] == "done"

    asyncio.run(scenario())

    messages = client.get(f"/api/chat/conversations/{convo_id}", headers=headers).json()["messages"]
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["content"].endswith(STOPPED_MARKER)
    assert "tok0" in messages[-1]["content"] and "tok39" not in messages[-1]["content"]

    # Nothing is running any more
    assert client.post(f"/api/chat/conversations/{convo_id}/stop", headers=headers).json() == {"stopped": False}
    other = login_new_member(client)
    assert client.post(f"/api/chat/conversations/{convo_id}/attach", headers=other).status_code == 404
