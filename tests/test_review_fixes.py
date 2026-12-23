"""Regression tests for the external code-review findings."""
import pytest
from conftest import FAKE_PNG_BYTES, PNG_BYTES, login, make_user, register, upload_observation

from app.config import Settings, require_jwt_secret
from app.main import create_app
from app.models import Observation, Species
from app.services.ai_client import identify_image


# ---- 1. JWT secret -------------------------------------------------------
@pytest.mark.parametrize("secret", ["", "dev-only-change-me",
                                    "change-me-to-a-long-random-string", "short"])
def test_weak_jwt_secret_refused(secret):
    with pytest.raises(RuntimeError):
        require_jwt_secret(secret)
    with pytest.raises(RuntimeError):
        create_app(Settings(database_url="sqlite://", jwt_secret=secret,
                            upload_dir="/tmp/biotrace-test-weak-secret"))


# ---- 2/9. AI client: key leak, bad responses, NaN -------------------------
def _ai_settings():
    return Settings(
        jwt_secret="test-only-secret-that-is-at-least-32-chars",
        ai_api_url="https://ai.example.test/identify?api-key=SECRETKEY123",
        ai_api_key="SECRETKEY123",
    )


def test_ai_error_raw_contains_no_url_or_key():
    import httpx

    def handler(request):
        return httpx.Response(500, json={"error": "boom"}, request=request)

    result = identify_image(_ai_settings(), PNG_BYTES, "t.png", "image/png", "leaf",
                            transport=httpx.MockTransport(handler))
    assert result["ai_mode"] == "error"
    assert "SECRETKEY123" not in str(result)
    assert "ai.example.test" not in str(result)
    assert result["raw"]["status_code"] == 500


def test_ai_list_response_and_nan_confidence_do_not_crash():
    import httpx

    def list_handler(request):
        return httpx.Response(200, json=[{"species_name": "Neem"}], request=request)

    result = identify_image(_ai_settings(), PNG_BYTES, "t.png", "image/png", "leaf",
                            transport=httpx.MockTransport(list_handler))
    assert result["ai_mode"] == "error" and result["species_name"] is None

    def nan_handler(request):
        return httpx.Response(
            200, content=b'{"species_name": "Neem", "confidence": NaN}',
            headers={"content-type": "application/json"}, request=request)

    result = identify_image(_ai_settings(), PNG_BYTES, "t.png", "image/png", "leaf",
                            transport=httpx.MockTransport(nan_handler))
    assert result["ai_mode"] == "live"
    assert result["confidence"] is None  # NaN must not become 1.0 / 100%


def test_ai_live_raw_is_sanitised():
    import httpx

    def handler(request):
        return httpx.Response(200, json={
            "species_name": "Neem", "scientific_name": "Azadirachta indica",
            "confidence": 87, "api_key": "SECRETKEY123",
            "debug": "called https://ai.example.test/?api-key=SECRETKEY123",
        }, request=request)

    result = identify_image(_ai_settings(), PNG_BYTES, "t.png", "image/png", "leaf",
                            transport=httpx.MockTransport(handler))
    assert result["ai_mode"] == "live" and result["confidence"] == 0.87
    assert "SECRETKEY123" not in str(result)


def test_ai_timeout_is_error_mode():
    import httpx

    def handler(request):
        raise httpx.ConnectTimeout("slow", request=request)

    result = identify_image(_ai_settings(), PNG_BYTES, "t.png", "image/png", "leaf",
                            transport=httpx.MockTransport(handler))
    assert result["ai_mode"] == "error" and result["raw"]["error"] == "ConnectTimeout"


# ---- 3/4/5/6. Verification safety -----------------------------------------
def test_mock_approve_409_and_observation_stays_pending(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs = upload_observation(client, student).json()
    r = client.post(f"/api/v1/verification/{obs['id']}/approve", json={}, headers=reviewer)
    assert r.status_code == 409
    assert client.get(f"/api/v1/observations/{obs['id']}",
                      headers=reviewer).json()["status"] == "pending"
    assert client.get("/api/v1/trees").json() == []


def test_ambiguous_common_name_and_percent_wildcard(client):
    admin = make_user(client, "a@example.com", "admin")
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    for sci in ("Saraca asoca", "Polyalthia longifolia"):
        r = client.post("/api/v1/species", headers=admin,
                        json={"common_name": "Ashoka", "scientific_name": sci})
        assert r.status_code == 201, r.text
    obs = upload_observation(client, student).json()
    # Common name alone is ambiguous -> 409, still pending.
    r = client.post(f"/api/v1/verification/{obs['id']}/correct", headers=reviewer,
                    json={"corrected_species_name": "Ashoka"})
    assert r.status_code == 409
    # "%" is not a wildcard: it creates/matches literally, never an Ashoka.
    r = client.post(f"/api/v1/verification/{obs['id']}/correct", headers=reviewer,
                    json={"corrected_species_name": "%",
                          "corrected_scientific_name": "Polyalthia longifolia"})
    assert r.status_code == 200, r.text
    assert r.json()["verified_scientific_name"] == "Polyalthia longifolia"


def test_self_review_forbidden(client):
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs = upload_observation(client, reviewer).json()
    for action, body in (("approve", {}), ("reject", {}),
                         ("correct", {"corrected_species_name": "Neem"})):
        r = client.post(f"/api/v1/verification/{obs['id']}/{action}",
                        json=body, headers=reviewer)
        assert r.status_code == 403, (action, r.text)


def test_double_review_second_gets_409_and_one_tree(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    reviewer2 = make_user(client, "r2@example.com", "reviewer")
    obs = upload_observation(client, student).json()
    body = {"corrected_species_name": "Neem",
            "corrected_scientific_name": "Azadirachta indica"}
    assert client.post(f"/api/v1/verification/{obs['id']}/correct",
                       json=body, headers=reviewer).status_code == 200
    assert client.post(f"/api/v1/verification/{obs['id']}/correct",
                       json=body, headers=reviewer2).status_code == 409
    assert len(client.get("/api/v1/trees").json()) == 1


# ---- 8. Species / zone integrity ------------------------------------------
def test_species_delete_with_trees_409_and_patch_partial(client):
    admin = make_user(client, "a@example.com", "admin")
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    created = client.post("/api/v1/species", headers=admin, json={
        "common_name": "Neem", "scientific_name": "Azadirachta indica",
        "family": "Meliaceae", "is_medicinal": True}).json()
    # PATCH one field only; the rest must survive.
    patched = client.patch(f"/api/v1/species/{created['id']}", headers=admin,
                           json={"family": "Meliaceae (updated)"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["common_name"] == "Neem"
    assert patched.json()["is_medicinal"] is True
    # Duplicate scientific name -> 409.
    dup = client.post("/api/v1/species", headers=admin, json={
        "common_name": "Neem 2", "scientific_name": "azadirachta indica"})
    assert dup.status_code == 409
    # Give it a verified tree, then deletion must be refused.
    obs = upload_observation(client, student).json()
    client.post(f"/api/v1/verification/{obs['id']}/correct", headers=reviewer,
                json={"corrected_species_name": "Neem",
                      "corrected_scientific_name": "Azadirachta indica"})
    assert client.delete(f"/api/v1/species/{created['id']}",
                         headers=admin).status_code == 409
    assert len(client.get("/api/v1/trees").json()) == 1


def test_duplicate_zone_code_patch_409(client):
    admin = make_user(client, "a@example.com", "admin")
    zones = client.get("/api/v1/zones").json()
    r = client.patch(f"/api/v1/zones/{zones[1]['id']}", headers=admin,
                     json={"code": "Z1"})
    assert r.status_code == 409
    # Partial zone patch keeps the code.
    r = client.patch(f"/api/v1/zones/{zones[1]['id']}", headers=admin,
                     json={"name": "Hostel Zone"})
    assert r.status_code == 200 and r.json()["code"] == "Z2"
    assert r.json()["name"] == "Hostel Zone"


# ---- Auth hardening ---------------------------------------------------------
def test_login_rate_limit_and_unknown_email_401(client):
    register(client)
    client.app_ref.state.login_limiter.limit = 3
    for _ in range(3):
        r = client.post("/api/v1/auth/login", json={
            "email": "student@example.com", "password": "wrong-pass"})
        assert r.status_code == 401
    r = client.post("/api/v1/auth/login", json={
        "email": "student@example.com", "password": "secret123"})
    assert r.status_code == 429
    # Unknown email: same 401 shape as wrong password.
    client.app_ref.state.login_limiter.limit = 100
    r = client.post("/api/v1/auth/login", json={
        "email": "nobody@example.com", "password": "whatever123"})
    assert r.status_code == 401 and r.json()["detail"] == "Wrong email or password"


def test_password_min_length_8(client):
    r = client.post("/api/v1/auth/register", json={
        "name": "Short", "email": "short@example.com", "password": "1234567"})
    assert r.status_code == 422


def test_admin_self_demotion_and_deactivate_blocked(client):
    admin = make_user(client, "a@example.com", "admin")
    me = client.get("/api/v1/auth/me", headers=admin).json()
    assert client.patch(f"/api/v1/admin/users/{me['id']}/role",
                        json={"role": "student"}, headers=admin).status_code == 409
    assert client.patch(f"/api/v1/admin/users/{me['id']}/active",
                        json={"is_active": False}, headers=admin).status_code == 409


def test_deactivate_blocks_existing_token(client):
    admin = make_user(client, "a@example.com", "admin")
    student = make_user(client, "s@example.com", "student")
    assert client.get("/api/v1/auth/me", headers=student).status_code == 200
    users = client.get("/api/v1/admin/users", headers=admin).json()
    sid = [u for u in users if u["email"] == "s@example.com"][0]["id"]
    r = client.patch(f"/api/v1/admin/users/{sid}/active",
                     json={"is_active": False}, headers=admin)
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert client.get("/api/v1/auth/me", headers=student).status_code == 401
    client.patch(f"/api/v1/admin/users/{sid}/active",
                 json={"is_active": True}, headers=admin)
    assert client.get("/api/v1/auth/me", headers=student).status_code == 200


# ---- Uploads / coords / timestamps / pagination -----------------------------
def test_fake_image_that_does_not_decode_rejected(client):
    headers = make_user(client, "s@example.com", "student")
    r = client.post("/api/v1/observations", headers=headers, data={"organ": "leaf"},
                    files={"file": ("tree.png", FAKE_PNG_BYTES, "image/png")})
    assert r.status_code == 400
    assert not list(client.upload_dir.iterdir())


def test_latitude_without_longitude_422(client):
    headers = make_user(client, "s@example.com", "student")
    r = client.post("/api/v1/observations", headers=headers,
                    data={"organ": "leaf", "latitude": "26.843"},
                    files={"file": ("tree.png", PNG_BYTES, "image/png")})
    assert r.status_code == 422
    r = client.post("/api/v1/observations", headers=headers,
                    data={"organ": "leaf", "latitude": "126.843", "longitude": "75.565"},
                    files={"file": ("tree.png", PNG_BYTES, "image/png")})
    assert r.status_code == 422


def test_timestamps_have_utc_offset_and_pagination(client):
    admin = make_user(client, "a@example.com", "admin")
    for i in range(3):
        client.post("/api/v1/species", headers=admin, json={
            "common_name": f"Tree {i}", "scientific_name": f"Species {i}"})
    page = client.get("/api/v1/species", params={"limit": 2, "offset": 0})
    assert len(page.json()) == 2
    assert page.headers["x-total-count"] == "3"
    page2 = client.get("/api/v1/species", params={"limit": 2, "offset": 2})
    assert len(page2.json()) == 1
    me = client.get("/api/v1/auth/me", headers=admin).json()
    assert me["created_at"].endswith("+00:00") or me["created_at"].endswith("Z")


# ---- New endpoints ------------------------------------------------------------
def test_history_reviewed_retry_withdraw(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs = upload_observation(client, student).json()
    # Retry AI in mock mode: still pending, still mock (no API configured).
    r = client.post(f"/api/v1/observations/{obs['id']}/retry-ai", headers=student)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert r.json()["ai_mode"] == "mock"
    # Withdraw own pending observation; photo file is removed.
    obs2 = upload_observation(client, student).json()
    assert client.delete(f"/api/v1/observations/{obs2['id']}",
                         headers=reviewer).status_code == 403
    assert client.delete(f"/api/v1/observations/{obs2['id']}",
                         headers=student).status_code == 204
    assert client.get(f"/api/v1/observations/{obs2['id']}",
                      headers=student).status_code == 404
    # Correct the first, then history + reviewed list show it.
    client.post(f"/api/v1/verification/{obs['id']}/correct", headers=reviewer,
                json={"corrected_species_name": "Neem",
                      "corrected_scientific_name": "Azadirachta indica"})
    history = client.get(f"/api/v1/verification/{obs['id']}/history", headers=student)
    assert history.status_code == 200, history.text
    assert history.json()[0]["action"] == "correct"
    assert history.json()[0]["approved_scientific_name"] == "Azadirachta indica"
    reviewed = client.get("/api/v1/verification/reviewed",
                          params={"status": "corrected"}, headers=reviewer)
    assert [o["id"] for o in reviewed.json()] == [obs["id"]]
    assert client.get("/api/v1/verification/reviewed",
                      headers=student).status_code == 403
    # Retry/withdraw no longer allowed once reviewed.
    assert client.post(f"/api/v1/observations/{obs['id']}/retry-ai",
                       headers=student).status_code == 409
    assert client.delete(f"/api/v1/observations/{obs['id']}",
                         headers=student).status_code == 409


def test_link_existing_tree_and_admin_tree_correction(client):
    admin = make_user(client, "a@example.com", "admin")
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs1 = upload_observation(client, student).json()
    first = client.post(f"/api/v1/verification/{obs1['id']}/correct", headers=reviewer,
                        json={"corrected_species_name": "Neem",
                              "corrected_scientific_name": "Azadirachta indica"}).json()
    tree_id = first["tree_id"]
    # Second photo of the SAME tree: link instead of creating a second tree.
    obs2 = upload_observation(client, student).json()
    linked = client.post(f"/api/v1/verification/{obs2['id']}/correct", headers=reviewer,
                         json={"corrected_species_name": "Neem",
                               "existing_tree_id": tree_id})
    assert linked.status_code == 200, linked.text
    assert linked.json()["tree_id"] == tree_id
    assert linked.json()["verified_species_name"] == "Neem"
    assert len(client.get("/api/v1/trees").json()) == 1
    # Bad existing_tree_id -> 400, observation stays pending.
    obs3 = upload_observation(client, student).json()
    assert client.post(f"/api/v1/verification/{obs3['id']}/approve", headers=reviewer,
                       json={"existing_tree_id": 99999}).status_code == 400
    # Map popup data: photo + verified date present.
    feature = client.get("/api/v1/trees/map").json()["features"][0]
    assert feature["properties"]["image_url"].startswith("/uploads/")
    assert feature["properties"]["verified_at"]
    # Admin can correct, then remove, a wrongly verified tree.
    r = client.patch(f"/api/v1/trees/{tree_id}", headers=admin,
                     json={"status": "removed"})
    assert r.status_code == 200 and r.json()["status"] == "removed"
    assert client.get("/api/v1/trees/map").json()["features"] == []
    assert client.patch(f"/api/v1/trees/{tree_id}", headers=student,
                        json={"status": "verified"}).status_code == 403
    assert client.delete(f"/api/v1/trees/{tree_id}", headers=admin).status_code == 204
    assert client.get("/api/v1/trees",
                      params={"status": "removed"}).json() == []


def test_approve_without_coordinates_warns(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    r = client.post("/api/v1/observations", headers=student, data={"organ": "leaf"},
                    files={"file": ("tree.png", PNG_BYTES, "image/png")})
    obs = r.json()
    corrected = client.post(f"/api/v1/verification/{obs['id']}/correct",
                            headers=reviewer,
                            json={"corrected_species_name": "Neem"})
    assert corrected.status_code == 200
    assert any("map" in w for w in corrected.json()["warnings"])
    assert client.get("/api/v1/trees/map").json()["features"] == []
    assert len(client.get("/api/v1/trees").json()) == 1  # recorded, just not on map


def test_old_password_hash_still_verifies():
    # Hash made with the old 260k iteration count must keep working.
    import base64
    import hashlib
    import os as _os

    from app.security import hash_password, verify_password

    salt = _os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", b"secret123", salt, 260_000)
    old = "pbkdf2_sha256$260000${}${}".format(
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode())
    assert verify_password("secret123", old)
    assert hash_password("secret123").startswith("pbkdf2_sha256$600000$")
