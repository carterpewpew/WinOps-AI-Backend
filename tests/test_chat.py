import json

from tests.conftest import login, login_new_member


def _parse_sse(text: str) -> list[tuple[str, object]]:
    events = []
    for block in text.strip().split("\n\n"):
        lines = block.split("\n")
        event = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        events.append((event, data))
    return events


def _fake_pipeline(monkeypatch, captured: dict | None = None):
    async def fake_retrieve(query, category=None, top_k=None):
        return [
            {
                "chunk_id": "doc1:v1:0",
                "text": "## Step 1\nTest-NetConnection -Port 3389",
                "metadata": {
                    "doc_id": "doc1",
                    "title": "RDP SOP",
                    "version": 1,
                    "category": "RDP",
                    "os_scope": "Windows Server 2022",
                    "heading": "Step 1",
                },
                "rrf_score": 0.03,
            }
        ]

    async def fake_stream(messages):
        if captured is not None:
            captured["messages"] = messages
        for token in ["Check ", "port ", "3389."]:
            yield token

    monkeypatch.setattr("app.routers.chat.retrieve_relevant_chunks", fake_retrieve)
    monkeypatch.setattr("app.routers.chat.stream_chat_completion", fake_stream)


def test_stream_emits_events_and_persists_both_messages(client, monkeypatch):
    captured: dict = {}
    _fake_pipeline(monkeypatch, captured)
    headers = login(client, "member")

    resp = client.post("/api/chat/stream", json={"message": "RDP 0x204", "category": "All"}, headers=headers)
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert [e for e, _ in events] == ["meta", "citations", "token", "token", "token", "done"]

    convo_id = events[0][1]["conversation_id"]
    assert events[1][1][0]["os_scope"] == "Windows Server 2022"
    assert "Applies to: Windows Server 2022" in captured["messages"][0]["content"]

    convo = client.get(f"/api/chat/conversations/{convo_id}", headers=headers).json()
    assert [m["role"] for m in convo["messages"]] == ["user", "assistant"]
    assert convo["messages"][1]["content"] == "Check port 3389."
    assert convo["messages"][1]["citations"][0]["title"] == "RDP SOP"


def test_follow_up_moves_conversation_to_top(client, monkeypatch):
    _fake_pipeline(monkeypatch)
    headers = login(client, "member")

    first = _parse_sse(client.post("/api/chat/stream", json={"message": "first"}, headers=headers).text)[0][1]
    client.post("/api/chat/stream", json={"message": "second"}, headers=headers)
    client.post(
        "/api/chat/stream", json={"message": "follow-up", "conversation_id": first["conversation_id"]}, headers=headers
    )

    convos = client.get("/api/chat/conversations", headers=headers).json()
    assert convos[0]["id"] == first["conversation_id"]


def test_conversations_are_private(client, monkeypatch):
    _fake_pipeline(monkeypatch)
    member = login(client, "member")
    convo_id = _parse_sse(client.post("/api/chat/stream", json={"message": "hi"}, headers=member).text)[0][1][
        "conversation_id"
    ]
    other = login_new_member(client)
    assert client.get(f"/api/chat/conversations/{convo_id}", headers=other).status_code == 404
    assert client.delete(f"/api/chat/conversations/{convo_id}", headers=other).status_code == 404


def test_incident_linking(client, monkeypatch):
    captured: dict = {}
    _fake_pipeline(monkeypatch, captured)
    headers = login(client, "member")
    convo_id = _parse_sse(client.post("/api/chat/stream", json={"message": "hi"}, headers=headers).text)[0][1][
        "conversation_id"
    ]

    bad = client.patch(f"/api/chat/conversations/{convo_id}", json={"incident_number": "drop table"}, headers=headers)
    assert bad.status_code == 400

    ok = client.patch(f"/api/chat/conversations/{convo_id}", json={"incident_number": " inc0012345 "}, headers=headers)
    assert ok.json()["incident_number"] == "INC0012345"

    client.post("/api/chat/stream", json={"message": "again", "conversation_id": convo_id}, headers=headers)
    # An incident that is not in the ticket source adds nothing to the prompt
    assert "INC0012345" not in captured["messages"][0]["content"]

    cleared = client.patch(f"/api/chat/conversations/{convo_id}", json={"incident_number": ""}, headers=headers)
    assert cleared.json()["incident_number"] is None


def test_ollama_failure_still_answers(client, monkeypatch):
    _fake_pipeline(monkeypatch)

    async def broken_stream(messages):
        raise RuntimeError("connection refused")
        yield  # pragma: no cover

    monkeypatch.setattr("app.routers.chat.stream_chat_completion", broken_stream)
    events = _parse_sse(client.post("/api/chat/stream", json={"message": "hi"}, headers=login(client, "member")).text)
    tokens = "".join(d["token"] for e, d in events if e == "token")
    assert "Ollama Connection Notice" in tokens
    assert events[-1][0] == "done"


def test_pasted_ticket_gets_assumptions_then_follow_ups(client, monkeypatch):
    captured: dict = {}
    calls = []

    async def fake_retrieve(query, category=None, top_k=None):
        calls.append(query)
        return []

    async def fake_stream(messages):
        captured.setdefault("all", []).append(messages)
        yield "ok"

    monkeypatch.setattr("app.routers.chat.retrieve_relevant_chunks", fake_retrieve)
    monkeypatch.setattr("app.routers.chat.stream_chat_completion", fake_stream)
    headers = login(client, "member")

    pasted = "INC123 SRV01 C: drive 2% free\nIIS server, alert from monitoring"
    convo_id = _parse_sse(client.post("/api/chat/stream", json={"message": pasted}, headers=headers).text)[0][1][
        "conversation_id"
    ]
    first_system = captured["all"][0][0]["content"]
    assert "## Assumptions" in first_system and "cannot see the server" in first_system

    client.post("/api/chat/stream", json={"message": "Is it IIS logs?", "conversation_id": convo_id}, headers=headers)
    follow_system = captured["all"][1][0]["content"]
    assert "## Assumptions" not in follow_system and "follow-up" in follow_system
    assert pasted[:20] in calls[1]  # follow-up retrieval still uses the pasted details

    detail = client.get(f"/api/chat/conversations/{convo_id}", headers=headers).json()
    assert detail["generating"] is False and len(detail["messages"]) == 4
