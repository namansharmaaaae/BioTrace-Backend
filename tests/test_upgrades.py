"""Tests for the 0.3.0 upgrades."""
import io
import json
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import PNG_BYTES, login, make_user, upload_observation
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from app.services import rate_limit
from app.services.geo import bounding_box, distance_m
from app.services.rate_limit import RateLimiter
from app.services.uploads import _reencode

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import check_ai_contract  # noqa: E402
import fake_ai_server  # noqa: E402

ORIGIN = {"Origin": "http://localhost:5173"}
NEEM = {"corrected_species_name": "Neem", "corrected_scientific_name": "Azadirachta indica"}


def correct(client, headers, obs_id, **body):
    return client.post(f"/api/v1/verification/{obs_id}/correct", headers=headers,
                       json={**NEEM, **body})


@pytest.fixture()
def people(client):
    return (make_user(client, "s@example.com", "student"),
            make_user(client, "r@example.com", "reviewer"))


# ---- Duplicate-tree detection ----------------------------------------------
def test_distance_and_bounding_box():
    # One degree of latitude is about 111.2 km everywhere.
    assert distance_m(26, 75, 27, 75) == pytest.approx(111_195, rel=0.001)
    assert distance_m(26.843, 75.565, 26.843, 75.565) == 0
    # The box must contain points right at the radius, in every direction.
    min_lat, max_lat, min_lon, max_lon = bounding_box(26.843, 75.565, 25)
    assert distance_m(26.843, 75.565, max_lat, 75.565) >= 25
    assert distance_m(26.843, 75.565, min_lat, 75.565) >= 25
    assert distance_m(26.843, 75.565, 26.843, max_lon) >= 25
    assert distance_m(26.843, 75.565, 26.843, min_lon) >= 25


def test_nearby_trees_sorted_and_limited_by_radius(client, people):
    student, reviewer = people
    ids = {}
    for name, latitude in (("near", "26.84310"), ("nearest", "26.84302"), ("far", "26.85")):
        obs = upload_observation(client, student, latitude=latitude).json()
        ids[name] = correct(client, reviewer, obs["id"]).json()["tree_id"]
    url = f"/api/v1/verification/{upload_observation(client, student).json()['id']}/nearby-trees"
    found = client.get(url, headers=reviewer).json()
    assert [t["id"] for t in found] == [ids["nearest"], ids["near"]]
    assert found[0]["distance_m"] == pytest.approx(2.2, abs=0.2)
    assert found[0]["species_common_name"] == "Neem"
    assert found[0]["same_species"] is False  # mock AI predicted nothing
    assert client.get(url, headers=student).status_code == 403
    assert client.get(url, headers=reviewer, params={"radius_m": 9999}).status_code == 422


def test_nearby_trees_without_coordinates_is_empty(client, people):
    student, reviewer = people
    obs = client.post("/api/v1/observations", headers=student, data={"organ": "leaf"},
                      files={"file": ("tree.png", PNG_BYTES, "image/png")}).json()
    r = client.get(f"/api/v1/verification/{obs['id']}/nearby-trees", headers=reviewer)
    assert r.status_code == 200 and r.json() == []


def test_linking_refuses_other_species_and_removed_trees(client, people):
    student, reviewer = people
    admin = make_user(client, "a@example.com", "admin")
    tree_id = correct(client, reviewer, upload_observation(client, student).json()["id"]).json()["tree_id"]
    obs_id = upload_observation(client, student).json()["id"]
    r = correct(client, reviewer, obs_id, existing_tree_id=tree_id,
                corrected_species_name="Peepal", corrected_scientific_name="Ficus religiosa")
    assert r.status_code == 409
    client.patch(f"/api/v1/trees/{tree_id}", headers=admin, json={"status": "removed"})
    assert correct(client, reviewer, obs_id, existing_tree_id=tree_id).status_code == 409
    detail = client.get(f"/api/v1/observations/{obs_id}", headers=student).json()
    assert detail["status"] == "pending"


def test_simultaneous_reviews_create_one_tree(client, people):
    student, reviewer = people
    obs_id = upload_observation(client, student).json()["id"]
    barrier = threading.Barrier(4)

    def review(_):
        barrier.wait()
        return correct(client, reviewer, obs_id).status_code

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(review, range(4))) == [200, 409, 409, 409]
    assert len(client.get("/api/v1/trees").json()) == 1


def test_deleting_linked_tree_always_works(client, people):
    # Used to fail at random with a foreign key error.
    student, reviewer = people
    admin = make_user(client, "a@example.com", "admin")
    for _ in range(12):
        obs_id = upload_observation(client, student).json()["id"]
        tree_id = correct(client, reviewer, obs_id).json()["tree_id"]
        assert client.delete(f"/api/v1/trees/{tree_id}", headers=admin).status_code == 204
        obs = client.get(f"/api/v1/observations/{obs_id}", headers=student).json()
        assert obs["status"] == "corrected" and obs["tree_id"] is None


# ---- Species CSV import ------------------------------------------------------
def import_csv(client, headers, text, encoding="utf-8", **params):
    return client.post("/api/v1/species/import", headers=headers, params=params,
                       files={"file": ("species.csv", text.encode(encoding), "text/csv")})


def test_species_import(client, people):
    admin = make_user(client, "a@example.com", "admin")
    text = ("common_name,scientific_name,family,is_native\n"
            'Test Tree A,Testus alpha,"Family, with comma",yes\n'
            "\n"
            "Test Tree B,Testus beta,,\n"
            "Again,TESTUS ALPHA,,\n")
    preview = import_csv(client, admin, text, "utf-8-sig", dry_run=True).json()
    assert preview["new_species"] == 2 and preview["saved"] is False
    assert client.get("/api/v1/species").json() == []

    done = import_csv(client, admin, text, "utf-8-sig").json()
    assert done["saved"] is True and done["errors"] == []
    assert [s["line"] for s in done["skipped"]] == [5]
    first, second = client.get("/api/v1/species").json()
    assert first["family"] == "Family, with comma" and first["is_native"] is True
    assert second["family"] is None and second["is_native"] is False

    again = import_csv(client, admin, text).json()  # safe to repeat
    assert again["new_species"] == 0 and len(again["skipped"]) == 3
    assert import_csv(client, people[0], text).status_code == 403
    assert import_csv(client, people[1], text).status_code == 403


def test_species_import_is_all_or_nothing(client):
    admin = make_user(client, "a@example.com", "admin")
    r = import_csv(client, admin, "common_name,is_native\nGood,yes\n,yes\nBad,maybe\nX,yes,extra\n").json()
    assert r["saved"] is False and [e["line"] for e in r["errors"]] == [3, 4, 5]
    assert client.get("/api/v1/species").json() == []


@pytest.mark.parametrize("data", [
    b"", b"scientific_name\nX\n", b"common_name,tree_count\nA,5\n",
    b"common_name,common_name\nA,B\n", b"common_name\n\xff\xfe\n",
    b"common_name\n" + b"A\n" * 2001,
])
def test_species_import_rejects_bad_files(client, data):
    admin = make_user(client, "a@example.com", "admin")
    r = client.post("/api/v1/species/import", headers=admin,
                    files={"file": ("species.csv", data, "text/csv")})
    assert r.status_code == 400 and isinstance(r.json()["detail"], str)


def test_species_template_matches_schema():
    from app.services.species_import import COLUMNS
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "species_template.csv")
    with open(path, encoding="utf-8") as fh:
        assert tuple(fh.read().strip().split(",")) == COLUMNS


# ---- Change password ----------------------------------------------------------
def test_change_password_revokes_old_tokens(client, people):
    student, reviewer = people
    other_device = login(client, email="s@example.com")
    url = "/api/v1/auth/change-password"
    body = {"current_password": "secret123", "new_password": "new-secret-456"}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, headers=student,
                       json={**body, "current_password": "wrong-pass"}).status_code == 400
    assert client.post(url, headers=student,
                       json={**body, "new_password": "secret123"}).status_code == 400
    assert client.post(url, headers=student,
                       json={**body, "new_password": "short"}).status_code == 422
    r = client.post(url, headers=student, json=body)
    assert r.status_code == 200
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=fresh).status_code == 200
    for old in (student, other_device):
        assert client.get("/api/v1/auth/me", headers=old).status_code == 401
    assert client.get("/api/v1/auth/me", headers=reviewer).status_code == 200
    login(client, email="s@example.com", password="new-secret-456")


def test_change_password_guessing_is_limited(client, people):
    client.app_ref.state.login_limiter.limit = 2
    codes = [client.post("/api/v1/auth/change-password", headers=people[0], json={
        "current_password": "wrong-pass", "new_password": "new-secret-456"}).status_code
        for _ in range(3)]
    assert codes == [400, 400, 429]


# ---- Limits ---------------------------------------------------------------------
def test_upload_limit_is_per_user_and_shared_by_ai_endpoints(client, people):
    client.app_ref.state.ai_limiter.limit = 2
    student, reviewer = people
    obs = upload_observation(client, student)
    assert obs.status_code == 201
    files = {"file": ("tree.png", PNG_BYTES, "image/png")}
    assert client.post("/api/v1/identify", headers=student, files=files).status_code == 200
    blocked = upload_observation(client, student)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    assert client.post(f"/api/v1/observations/{obs.json()['id']}/retry-ai",
                       headers=student).status_code == 429
    assert upload_observation(client, reviewer).status_code == 201


def test_rate_limiter_window_and_pruning(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(rate_limit, "_PRUNE_ABOVE_KEYS", 5)
    limiter = RateLimiter(1, 60, "slow down")
    limiter.hit("a")
    with pytest.raises(HTTPException):
        limiter.hit("a")
    now[0] += 61
    limiter.hit("a")  # window has passed
    now[0] += 61
    for i in range(6):
        limiter.hit(i)
    assert "a" not in limiter._events  # idle keys are forgotten


def test_oversized_request_refused_early(client):
    r = client.post("/api/v1/observations", headers=ORIGIN, content=b"x" * (6 * 1024 * 1024 + 1))
    assert r.status_code == 413  # before authentication: nothing was read
    assert r.headers["access-control-allow-origin"] == ORIGIN["Origin"]


# ---- What the browser sees ---------------------------------------------------------
def test_pagination_header_readable_by_frontend(client):
    r = client.get("/api/v1/zones", headers=ORIGIN)
    assert r.headers["x-total-count"] == "8"
    assert "X-Total-Count" in r.headers["access-control-expose-headers"]
    assert r.headers["x-request-id"] and r.headers["x-content-type-options"] == "nosniff"


def test_unexpected_error_is_json_with_cors_and_no_details(client, caplog):
    @client.app_ref.get("/boom")
    def boom():
        raise ValueError("internal detail")

    r = TestClient(client.app_ref).get("/boom", headers=ORIGIN)
    assert r.status_code == 500 and "internal detail" not in r.text
    assert r.json()["request_id"] == r.headers["x-request-id"]
    assert r.headers["access-control-allow-origin"] == ORIGIN["Origin"]
    assert "internal detail" in caplog.text  # but the server log has it


def test_health_reports_database(client, monkeypatch):
    assert client.get("/health").json()["database"] == "ok"

    def broken():
        raise RuntimeError("down")
    monkeypatch.setattr(client.app_ref.state.engine, "connect", broken)
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["database"] == "unavailable"


# ---- Audit log -----------------------------------------------------------------------
def test_audit_log_has_events_but_no_personal_data(client, people, caplog):
    caplog.set_level(logging.INFO, logger="app")
    student, reviewer = people
    obs_id = upload_observation(client, student).json()["id"]
    correct(client, reviewer, obs_id)
    client.post("/api/v1/auth/login", json={"email": "s@example.com", "password": "wrong-pass"})
    login(client, email="s@example.com")
    events = [json.loads(r.message) for r in caplog.records if r.name == "app.audit"]
    assert [e["event"] for e in events] == ["observation_reviewed", "login_failed", "login_ok"]
    assert events[0]["observation_id"] == obs_id and events[0]["action"] == "correct"
    for secret in ("s@example.com", "secret123", "wrong-pass", student["Authorization"][7:]):
        assert secret not in caplog.text


def test_log_lines_cannot_be_forged(client, caplog):
    caplog.set_level(logging.INFO, logger="app")
    client.get("/nothing%0AFAKE-LOG-LINE")
    assert all("\n" not in r.message for r in caplog.records if r.name == "app.requests")


# ---- Photo metadata -------------------------------------------------------------------
def test_photo_metadata_removed():
    exif = Image.Exif()
    exif[0x010E] = "SECRET"
    source = Image.new("RGB", (32, 32), "green")
    for fmt, ext, extra in (("JPEG", ".jpg", {"comment": b"SECRET", "xmp": b"<x>SECRET</x>"}),
                            ("WEBP", ".webp", {"xmp": b"<x>SECRET</x>"}), ("PNG", ".png", {})):
        buffer = io.BytesIO()
        source.save(buffer, fmt, exif=exif.tobytes(), **extra)
        assert b"SECRET" in buffer.getvalue()
        assert b"SECRET" not in _reencode(buffer.getvalue(), ext)


def test_png_transparency_survives():
    source = Image.new("P", (8, 8), 0)
    buffer = io.BytesIO()
    source.save(buffer, "PNG", transparency=0)
    result = Image.open(io.BytesIO(_reencode(buffer.getvalue(), ".png")))
    assert result.convert("RGBA").getpixel((0, 0))[3] == 0


# ---- AI: fake server, contract check, whole workflow ------------------------------------
@pytest.fixture()
def fake_ai():
    servers = []

    def start(**options):
        server = fake_ai_server.make_server(0, options.pop("species", "Neem (FAKE AI)"),
                                            options.pop("scientific", None), 0.5, **options)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/identify"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_whole_workflow_with_live_ai(client, people, fake_ai):
    student, reviewer = people
    settings = client.app_ref.state.settings
    settings.ai_api_url = fake_ai(fail=True)
    obs = upload_observation(client, student, zone_id="1").json()
    assert obs["ai_mode"] == "error" and obs["status"] == "pending"

    settings.ai_api_url = fake_ai()
    retried = client.post(f"/api/v1/observations/{obs['id']}/retry-ai", headers=student).json()
    assert retried["ai_mode"] == "live" and retried["ai_confidence"] == 0.5
    approved = client.post(f"/api/v1/verification/{obs['id']}/approve", headers=reviewer).json()
    assert approved["verified_species_name"] == "Neem (FAKE AI)"

    # A second photo of the same tree: suggested as a duplicate, then linked.
    second = upload_observation(client, student).json()
    nearby = client.get(f"/api/v1/verification/{second['id']}/nearby-trees", headers=reviewer).json()
    assert nearby[0]["id"] == approved["tree_id"] and nearby[0]["same_species"] is True
    client.post(f"/api/v1/verification/{second['id']}/approve", headers=reviewer,
                json={"existing_tree_id": approved["tree_id"]})
    assert len(client.get("/api/v1/trees/map").json()["features"]) == 1


def test_review_during_ai_retry_is_not_overwritten(client, people, monkeypatch):
    from app.routers import observations
    student, reviewer = people
    obs_id = upload_observation(client, student).json()["id"]

    def ai_while_reviewer_decides(*_args):
        assert correct(client, reviewer, obs_id).status_code == 200
        return {"species_name": "Late answer", "scientific_name": None, "confidence": 0.9,
                "ai_mode": "live", "message": None, "raw": {}}

    monkeypatch.setattr(observations, "identify_image", ai_while_reviewer_decides)
    assert client.post(f"/api/v1/observations/{obs_id}/retry-ai", headers=student).status_code == 409
    after = client.get(f"/api/v1/observations/{obs_id}", headers=student).json()
    assert after["status"] == "corrected" and after["predicted_species_name"] is None


def test_contract_checker(tmp_path, fake_ai, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("AI_API_URL", raising=False)
    image = tmp_path / "leaf.png"
    image.write_bytes(PNG_BYTES)
    run = lambda *extra: check_ai_contract.main(["--image", str(image), *extra])  # noqa: E731
    assert run("--url", fake_ai()) == 0 and "CONTRACT OK" in capsys.readouterr().out
    assert run("--url", fake_ai(species="")) == 1 and "No species_name" in capsys.readouterr().out
    assert run("--url", fake_ai(fail=True)) == 1
    assert run() == 1
