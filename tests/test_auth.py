from tests.conftest import login


def test_protected_routes_require_a_token(client):
    for path in ["/api/auth/me", "/api/chat/conversations", "/api/knowledge", "/api/notifications"]:
        resp = client.get(path)
        assert resp.status_code == 401, path
        assert resp.headers.get("www-authenticate") == "Bearer"


def test_invalid_token_is_rejected(client):
    resp = client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert resp.status_code == 401


def test_login_and_me(client):
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401

    headers = login(client, "member")
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "member"
    assert me.json()["role"] == "member"


def test_audit_is_admin_only(client):
    assert client.get("/api/audit", headers=login(client, "member")).status_code == 403
    resp = client.get("/api/audit", headers=login(client, "admin"))
    assert resp.status_code == 200
    assert any(entry["action"] == "USER_LOGIN" for entry in resp.json())


def test_health_is_public(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ollama"]["reachable"] is False
    assert "unindexed_docs" in body["vector_db"]
