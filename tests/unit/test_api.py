"""HTTP behaviour that is decided before any database access."""
from fastapi.testclient import TestClient

from app.api import decode_cursor, encode_cursor
from app.main import app

client = TestClient(app)
GV_KEY = "gv_live_7f3a9c51e2"
PROBLEM = "application/problem+json"


def test_missing_api_key_is_401_problem():
    r = client.get("/v1/tenants/green_valley/datasets/students/versions")
    assert r.status_code == 401 and r.headers["content-type"].startswith(PROBLEM)
    assert {"type", "title", "status", "detail"} <= r.json().keys()


def test_unknown_api_key_is_401():
    r = client.get("/v1/tenants/green_valley/datasets/students/versions", headers={"X-Api-Key": "nope"})
    assert r.status_code == 401


def test_key_on_another_tenants_path_is_404_not_403():
    r = client.get("/v1/tenants/sunrise/datasets/students/versions", headers={"X-Api-Key": GV_KEY})
    assert r.status_code == 404 and r.headers["content-type"].startswith(PROBLEM)


def test_unknown_tenant_is_404():
    r = client.post("/v1/tenants/nobody/suggestions", headers={"X-Api-Key": GV_KEY}, json={})
    assert r.status_code == 404


def test_every_response_has_a_request_id():
    r = client.get("/v1/tenants/green_valley/datasets/x/versions", headers={"X-Request-Id": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"


def test_invalid_suggestion_is_422_problem():
    r = client.post("/v1/tenants/green_valley/suggestions", headers={"X-Api-Key": GV_KEY}, json={
        "dataset": "students",
        "columns": [{"source_name": "Roll_No", "meaning": "student_id", "type": "number",
                     "can_be_empty": False, "part_of_id": True}]})
    assert r.status_code == 422 and r.headers["content-type"].startswith(PROBLEM)
    assert "number" in r.json()["detail"]


def test_tenant_id_in_body_must_match_path():
    r = client.post("/v1/tenants/green_valley/suggestions", headers={"X-Api-Key": GV_KEY},
                    json={"tenant_id": "sunrise", "dataset": "students", "columns": []})
    assert r.status_code == 422


def test_body_that_is_not_an_object_is_422():
    r = client.post("/v1/tenants/green_valley/suggestions", headers={"X-Api-Key": GV_KEY}, json=[1])
    assert r.status_code == 422 and r.headers["content-type"].startswith(PROBLEM)


def test_build_version_must_be_an_integer():
    r = client.post("/v1/tenants/green_valley/datasets/x/builds", headers={"X-Api-Key": GV_KEY},
                    json={"version": "1"})
    assert r.status_code == 422


def test_cursor_round_trip_and_tampering():
    assert decode_cursor(encode_cursor([2, "a.csv", 7]), (int, str, int)) == (2, "a.csv", 7)
    r = client.get("/v1/tenants/green_valley/datasets/x/rows", headers={"X-Api-Key": GV_KEY},
                   params={"cursor": "not-a-cursor"})
    assert r.status_code == 422 and r.json()["type"].endswith("invalid_cursor")
