from tests.conftest import login, login_new_member


def test_admin_creates_a_user_who_can_sign_in(client):
    admin = login(client, "admin")
    resp = client.post(
        "/api/admin/users",
        json={"username": "priya", "display_name": "Priya Nair", "role": "admin", "password": "s3cret-pass"},
        headers=admin,
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "priya@winops.local"
    assert "password_hash" not in body

    assert any(u["username"] == "priya" for u in client.get("/api/admin/users", headers=admin).json())

    signed_in = client.post("/api/auth/login", json={"username": "priya", "password": "s3cret-pass"})
    assert signed_in.status_code == 200
    assert signed_in.json()["user"]["display_name"] == "Priya Nair"
    assert signed_in.json()["user"]["role"] == "admin"


def test_user_creation_is_admin_only_and_validated(client):
    for headers in (login(client, "member"), login_new_member(client)):
        assert client.get("/api/admin/users", headers=headers).status_code == 403
        assert client.post(
            "/api/admin/users", json={"username": "x-user", "password": "longenough"}, headers=headers
        ).status_code == 403

    admin = login(client, "admin")
    post = lambda **kw: client.post("/api/admin/users", json={"username": "newbie", "password": "longenough", **kw}, headers=admin)
    assert post(password="short").status_code == 400
    assert post(role="superuser").status_code == 400
    assert post(role="reviewer").status_code == 400  # the roles are admin and member
    assert post(username="a b").status_code == 400
    assert post(username="MEMBER").status_code == 409  # usernames are unique regardless of case
    assert post().status_code == 201
