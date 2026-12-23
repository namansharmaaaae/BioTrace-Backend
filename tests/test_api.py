from conftest import PNG_BYTES, login, make_user, register, upload_observation

from app.models import Observation


def test_health_and_zones_seeded(client):
    assert client.get("/health").json()["ai_mode"] == "mock"
    zones = client.get("/api/v1/zones").json()
    assert [z["code"] for z in zones] == [f"Z{i}" for i in range(1, 9)]


def test_register_login_me_and_wrong_password(client):
    user = register(client)
    assert user["role"] == "student"
    headers = login(client)
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["email"] == "student@example.com"
    bad = client.post("/api/v1/auth/login",
                      json={"email": "student@example.com", "password": "wrong-pass"})
    assert bad.status_code == 401
    dup = client.post("/api/v1/auth/register",
                      json={"name": "X", "email": "student@example.com", "password": "secret123"})
    assert dup.status_code == 409
    assert client.get("/api/v1/auth/me").status_code == 401


def test_role_enforcement_and_admin_species_crud(client):
    student = make_user(client, "s@example.com", "student")
    admin = make_user(client, "a@example.com", "admin")
    payload = {"common_name": "Neem", "scientific_name": "Azadirachta indica",
               "family": "Meliaceae", "is_native": True, "is_medicinal": True}
    assert client.post("/api/v1/species", json=payload, headers=student).status_code == 403
    created = client.post("/api/v1/species", json=payload, headers=admin)
    assert created.status_code == 201, created.text
    # admin promotes the student to reviewer
    users = client.get("/api/v1/admin/users", headers=admin).json()
    sid = [u for u in users if u["email"] == "s@example.com"][0]["id"]
    r = client.patch(f"/api/v1/admin/users/{sid}/role", json={"role": "reviewer"}, headers=admin)
    assert r.status_code == 200 and r.json()["role"] == "reviewer"
    assert client.patch(f"/api/v1/admin/users/{sid}/role",
                        json={"role": "admin"}, headers=student).status_code == 403


def test_species_search_and_filters(client):
    admin = make_user(client, "a@example.com", "admin")
    for payload in [
        {"common_name": "Neem", "scientific_name": "Azadirachta indica",
         "family": "Meliaceae", "is_native": True, "is_medicinal": True},
        {"common_name": "Gulmohar", "scientific_name": "Delonix regia",
         "family": "Fabaceae", "is_native": False, "is_medicinal": False},
    ]:
        assert client.post("/api/v1/species", json=payload, headers=admin).status_code == 201
    assert [s["common_name"] for s in client.get("/api/v1/species", params={"q": "azadi"}).json()] == ["Neem"]
    assert [s["common_name"] for s in client.get("/api/v1/species", params={"family": "Fabaceae"}).json()] == ["Gulmohar"]
    assert [s["common_name"] for s in client.get("/api/v1/species", params={"is_medicinal": True}).json()] == ["Neem"]
    assert len(client.get("/api/v1/species", params={"is_native": False}).json()) == 1


def test_identify_mock_mode(client):
    headers = make_user(client, "s@example.com", "student")
    r = client.post("/api/v1/identify", headers=headers, data={"organ": "leaf"},
                    files={"file": ("tree.png", PNG_BYTES, "image/png")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ai_mode"] == "mock"
    assert body["species_name"] is None and body["confidence"] == 0.0


def test_upload_observation_mock_pending_and_invalid_file(client):
    headers = make_user(client, "s@example.com", "student")
    zones = client.get("/api/v1/zones").json()
    r = upload_observation(client, headers, zone_id=str(zones[0]["id"]), notes="near gate")
    assert r.status_code == 201, r.text
    obs = r.json()
    assert obs["status"] == "pending" and obs["ai_mode"] == "mock"
    assert obs["zone_code"] == "Z1" and obs["image_url"].startswith("/uploads/")
    assert list(client.upload_dir.iterdir()), "uploaded file should be saved"
    assert client.get(obs["image_url"]).status_code == 200
    mine = client.get("/api/v1/observations/mine", headers=headers).json()
    assert [o["id"] for o in mine] == [obs["id"]]

    bad = client.post("/api/v1/observations", headers=headers, data={"organ": "leaf"},
                      files={"file": ("notes.txt", b"hello", "text/plain")})
    assert bad.status_code == 400
    fake = client.post("/api/v1/observations", headers=headers, data={"organ": "leaf"},
                       files={"file": ("tree.png", b"not really a png", "image/png")})
    assert fake.status_code == 400


def test_verification_approve_creates_map_tree(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    zones = client.get("/api/v1/zones").json()
    obs = upload_observation(client, student, zone_id=str(zones[0]["id"])).json()

    # student cannot see queue or approve
    assert client.get("/api/v1/verification/queue", headers=student).status_code == 403
    assert client.post(f"/api/v1/verification/{obs['id']}/approve",
                       json={}, headers=student).status_code == 403
    queue = client.get("/api/v1/verification/queue", headers=reviewer).json()
    assert [o["id"] for o in queue] == [obs["id"]]

    # Mock mode gave no species: approving "nothing" must be refused (409),
    # not create a verified tree with no species.
    assert client.post(f"/api/v1/verification/{obs['id']}/approve",
                       json={}, headers=reviewer).status_code == 409
    # Simulate a live AI result, then approval works.
    db = client.app_ref.state.session_factory()
    row = db.get(Observation, obs["id"])
    row.predicted_species_name = "Neem"
    row.predicted_scientific_name = "Azadirachta indica"
    row.ai_mode = "live"
    db.commit()
    db.close()

    approved = client.post(f"/api/v1/verification/{obs['id']}/approve",
                           json={"note": "looks right"}, headers=reviewer)
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert approved.json()["verified_species_name"] == "Neem"
    assert approved.json()["verified_scientific_name"] == "Azadirachta indica"
    assert approved.json()["tree_id"] is not None
    # cannot review twice
    assert client.post(f"/api/v1/verification/{obs['id']}/approve",
                       json={}, headers=reviewer).status_code == 409

    geojson = client.get("/api/v1/trees/map").json()
    assert geojson["type"] == "FeatureCollection"
    assert len(geojson["features"]) == 1
    feature = geojson["features"][0]
    assert feature["geometry"]["coordinates"] == [75.565, 26.843]
    assert feature["properties"]["zone_code"] == "Z1"
    trees = client.get("/api/v1/trees", params={"zone_code": "Z1"}).json()
    assert len(trees) == 1 and trees[0]["source_observation_id"] == obs["id"]


def test_verification_reject_and_correct(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs1 = upload_observation(client, student).json()
    rejected = client.post(f"/api/v1/verification/{obs1['id']}/reject",
                           json={"note": "blurry"}, headers=reviewer)
    assert rejected.json()["status"] == "rejected"

    obs2 = upload_observation(client, student).json()
    corrected = client.post(
        f"/api/v1/verification/{obs2['id']}/correct", headers=reviewer,
        json={"corrected_species_name": "Neem",
              "corrected_scientific_name": "Azadirachta indica", "note": "AI was unsure"})
    assert corrected.status_code == 200 and corrected.json()["status"] == "corrected"
    species = client.get("/api/v1/species", params={"q": "Neem"}).json()
    assert len(species) == 1 and species[0]["tree_count"] == 1
    # rejected observation created no tree; corrected created exactly one
    assert len(client.get("/api/v1/trees/map").json()["features"]) == 1


def test_observation_detail_privacy(client):
    owner = make_user(client, "owner@example.com", "student")
    other = make_user(client, "other@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs = upload_observation(client, owner).json()
    assert client.get(f"/api/v1/observations/{obs['id']}", headers=owner).status_code == 200
    assert client.get(f"/api/v1/observations/{obs['id']}", headers=other).status_code == 403
    assert client.get(f"/api/v1/observations/{obs['id']}", headers=reviewer).status_code == 200


def test_stats(client):
    student = make_user(client, "s@example.com", "student")
    reviewer = make_user(client, "r@example.com", "reviewer")
    obs = upload_observation(client, student).json()
    client.post(f"/api/v1/verification/{obs['id']}/correct", headers=reviewer,
                json={"corrected_species_name": "Neem"})
    stats = client.get("/api/v1/stats").json()
    assert stats["total_zones"] == 8
    assert stats["total_trees"] == 1
    assert stats["total_observations"] == 1
    assert stats["observations_by_status"]["corrected"] == 1
    assert stats["observations_by_status"]["pending"] == 0
    assert stats["ai_mode"] == "mock"
