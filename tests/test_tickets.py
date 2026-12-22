import json

import pytest

from app.config import settings
from app.tickets.context import format_evidence
from app.tickets.hosts import alert_signature, extract_host
from tests.conftest import login, login_new_member
from tests.test_chat import _parse_sse

CSV = """Number,Priority,Created,Follow up,State,Location,Task type,Short Description,Assigned to,Assignment group,Opened by,Created by
INC0000003,2 - High,2026-12-21 10:55:03 AM,,Active,`-Site A - Denver,Incident,srv-a1 failed check 'win-mem-check',Sam Patel,Infra,API,API
INC0000002,3 - Moderate,2026-12-21 09:10:00 AM,,Active,Site B,Incident,Corp - PROD - SRV-B2 - health service heartbeat failure,member,Infra,API,API
INC0000001,3 - Moderate,2026-12-21 08:00:00 AM,2026-12-22 08:00:00 AM,Active,Site B,Incident,Corp - PROD - SRV-B2 - failed to connect to computer,,Infra,API,API
INC0000004,3 - Moderate,2026-12-21 07:00:00 AM,,Active,,Incident,srv-c3 failed check 'win-mem-check',,Infra,API,API
TASK0000005,4 - Low,2026-12-21 06:00:00 AM,,Open,,Catalog Task,New Access - IT Access Review,,Infra,Someone,someone
"""


@pytest.fixture
def ticket_dir(tmp_path, monkeypatch):
    root = tmp_path / "tickets"
    (root / "machines").mkdir(parents=True)
    (root / "enrichment").mkdir()
    (root / "attachments" / "INC0000003").mkdir(parents=True)
    (root / "tickets.csv").write_text(CSV, encoding="utf-8")
    (root / "machines" / "demo.json").write_text(
        json.dumps({"SRV-A1": {"os": "Windows Server 2019", "role": "SQL Server", "memory_gb": 32}})
    )
    (root / "enrichment" / "demo.json").write_text(
        json.dumps(
            {
                "INC0000003": {
                    "description": "Memory above threshold for 15 minutes.",
                    "work_notes": [{"at": "2026-12-21 11:00:00", "author": "L1", "text": "Checked Task Manager."}],
                }
            }
        )
    )
    (root / "attachments" / "INC0000003" / "System_events.log").write_text(
        "2026-12-21 10:40:00 Information boot ok\n2026-12-21 10:50:00 Warning Resource-Exhaustion-Detector 2004 low memory\n"
    )
    (root / "attachments" / "INC0000003" / "notes.exe").write_text("ignored")
    monkeypatch.setattr(settings, "TICKET_DATA_DIR", str(root))
    return root


def test_host_and_signature_parsing():
    assert extract_host("con-app07 failed check 'win-mem-check'") == "con-app07"
    assert extract_host("Contoso - PROD - CON-FS01 - failed to connect to computer") == "CON-FS01"
    assert extract_host("Fabrikam - TX-WINAPP01 - wmi snmp node polling failing") == "TX-WINAPP01"
    assert extract_host("Health Service Heartbeat Failure") is None
    assert extract_host("SITE154 - Need all 6 servers looked at for efficiency") is None
    assert alert_signature("a1 failed check 'win-mem-check'", "a1") == alert_signature("b2 failed check 'WIN-MEM-CHECK'", "b2")
    assert alert_signature("X - PROD - H1 - health service heartbeat failure", "H1") == alert_signature(
        "Health Service Heartbeat Failure", None
    )


def test_queue_lists_tickets_with_relations(client, ticket_dir):
    data = client.get("/api/tickets", headers=login(client, "member")).json()
    assert data["source"] == "csv"
    by_number = {t["number"]: t for t in data["tickets"]}
    assert list(by_number)[0] == "INC0000003"  # newest first
    assert by_number["INC0000003"]["location"] == "Site A - Denver"
    assert by_number["INC0000003"]["same_alert_count"] == 1
    assert by_number["INC0000002"]["same_host_count"] == 1
    assert by_number["INC0000003"]["attachment_count"] == 1  # .exe is not an allowed attachment
    # "member" is Sam Patel: matched by display name and by username; unassigned and others are not
    mine = {n for n, t in by_number.items() if t["assigned_to_me"]}
    assert mine == {"INC0000003", "INC0000002"}


def test_ticket_detail_includes_machine_notes_related_and_attachments(client, ticket_dir):
    headers = login(client, "member")
    detail = client.get("/api/tickets/inc0000003", headers=headers).json()
    assert detail["host"] == "srv-a1"
    assert detail["machine"]["role"] == "SQL Server"  # host lookup is case-insensitive
    assert detail["work_notes"][0]["text"] == "Checked Task Manager."
    assert [r["number"] for r in detail["related"]] == ["INC0000004"]
    assert detail["attachments"][0]["line_count"] == 2

    text = client.get("/api/tickets/INC0000003/attachments/System_events.log", headers=headers).text
    assert "Resource-Exhaustion-Detector" in text
    assert client.get("/api/tickets/INC0000003/attachments/notes.exe", headers=headers).status_code == 404
    assert client.get("/api/tickets/INC0000003/attachments/..%2Ftickets.csv", headers=headers).status_code == 404
    assert client.get("/api/tickets/INC9999999", headers=headers).status_code == 404


def test_missing_source_is_reported(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "TICKET_DATA_DIR", str(tmp_path / "nothing-here"))
    resp = client.get("/api/tickets", headers=login(client, "member"))
    assert resp.status_code == 503
    assert "No ticket export" in resp.json()["detail"]


def _fake_llm(monkeypatch, captured: dict):
    async def fake_retrieve(query, category=None, top_k=None):
        captured.setdefault("queries", []).append(query)
        return []

    async def fake_stream(messages):
        captured.setdefault("messages", []).append(messages)
        for token in ["Memory ", "is ", "high [System_events.log:2]."]:
            yield token

    monkeypatch.setattr("app.routers.chat.retrieve_relevant_chunks", fake_retrieve)
    monkeypatch.setattr("app.routers.chat.stream_chat_completion", fake_stream)


def test_analyze_sends_whole_ticket_and_follow_ups_keep_it(client, ticket_dir, monkeypatch):
    captured: dict = {}
    _fake_llm(monkeypatch, captured)
    headers = login(client, "member")

    events = _parse_sse(client.post("/api/tickets/INC0000003/analyze", headers=headers).text)
    assert events[-1][0] == "done"
    convo_id = events[0][1]["conversation_id"]

    system = captured["messages"][0][0]["content"]
    assert "## Likely causes" in system
    assert "Number: INC0000003" in system
    assert "Memory above threshold" in system  # description
    assert "Checked Task Manager." in system  # work notes
    assert "Role: SQL Server" in system  # machine
    assert "INC0000004" not in system  # other tickets are not sent
    assert "2| 2026-12-21 10:50:00 Warning Resource-Exhaustion-Detector" in system  # numbered log line
    assert "win-mem-check" in captured["queries"][0]

    # The ticket now appears in Recent issues and links to the conversation
    recent = client.get("/api/tickets/recent", headers=headers).json()
    assert recent[0]["number"] == "INC0000003" and recent[0]["conversation_id"] == convo_id
    assert client.get("/api/tickets/INC0000003", headers=headers).json()["conversation_id"] == convo_id

    # Follow-up through the normal chat endpoint still carries the ticket, but not the analysis format
    client.post("/api/chat/stream", json={"conversation_id": convo_id, "message": "Is it SQL?"}, headers=headers)
    follow_system = captured["messages"][1][0]["content"]
    assert "Number: INC0000003" in follow_system and "## Likely causes" not in follow_system
    assert [m["role"] for m in captured["messages"][1][1:]] == ["user", "assistant", "user"]

    # Re-running reuses the same conversation
    again = _parse_sse(client.post("/api/tickets/INC0000003/analyze", headers=headers).text)
    assert again[0][1]["conversation_id"] == convo_id

    # Another user has their own, separate recent list
    assert client.get("/api/tickets/recent", headers=login_new_member(client)).json() == []

    assert client.delete("/api/tickets/INC0000003/recent", headers=headers).json() == {"removed": 1}
    assert client.get("/api/tickets/recent", headers=headers).json() == []


def test_tasks_get_a_work_plan_format(client, ticket_dir, monkeypatch):
    captured: dict = {}
    _fake_llm(monkeypatch, captured)
    client.post("/api/tickets/TASK0000005/analyze", headers=login(client, "member"))
    system = captured["messages"][0][0]["content"]
    assert "## Plan" in system and "## Likely causes" not in system


def test_evidence_trimming_keeps_original_line_numbers():
    lines = [f"2026-12-21 10:{i:02d}:00 Information routine heartbeat ok padding padding padding" for i in range(60)]
    lines[41] = "2026-12-21 10:41:00 Error Disk 153 The IO operation was retried"
    text = format_evidence([("big.log", "\n".join(lines))], char_budget=1200)
    assert "42| 2026-12-21 10:41:00 Error Disk 153" in text
    assert "omitted" in text and "trimmed" in text


def test_ticket_source_admin(client, ticket_dir):
    admin = login(client, "admin")
    assert client.get("/api/admin/ticket-source", headers=login(client, "member")).status_code == 403

    status = client.get("/api/admin/ticket-source", headers=admin).json()
    assert status["ticket_count"] == 5 and status["machines"] == 1 and status["enriched_tickets"] == 1
    assert status["servicenow"]["connected"] is False

    bad = client.post(
        "/api/admin/ticket-source/csv", files={"file": ("x.csv", b"Foo,Bar\n1,2\n", "text/csv")}, headers=admin
    )
    assert bad.status_code == 400 and "Number" in bad.json()["detail"]

    new_csv = b"number,short_description,priority\nINC7,Disk low on srv-9,3 - Moderate\n"
    ok = client.post("/api/admin/ticket-source/csv", files={"file": ("x.csv", new_csv, "text/csv")}, headers=admin)
    assert ok.json()["rows"] == 1
    assert [t["number"] for t in client.get("/api/tickets", headers=admin).json()["tickets"]] == ["INC7"]
    assert (ticket_dir / "tickets.previous.csv").exists()
