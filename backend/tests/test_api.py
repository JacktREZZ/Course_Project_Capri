from pathlib import Path

import pytest

def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok" and isinstance(body["telegram"], bool)


def test_task_crud(client):
    r = client.post("/api/tasks", json={"title": "Write report", "priority": "high"})
    assert r.status_code == 201
    tid = r.json()["id"]
    assert client.patch(f"/api/tasks/{tid}", json={"status": "done"}).json()["status"] == "done"
    assert len(client.get("/api/tasks?status=done").json()) == 1
    assert client.delete(f"/api/tasks/{tid}").status_code == 204
    assert client.get(f"/api/tasks/{tid}").status_code == 404


def test_chat_keeps_memory(client):
    first = client.post("/api/chat", json={"message": "hello"}).json()
    cid = first["conversation_id"]
    second = client.post("/api/chat", json={"message": "again", "conversation_id": cid}).json()
    assert second["reply"].startswith("echo(3)")  # 2 prior messages + the new one
    assert len(client.get(f"/api/chat/{cid}/messages").json()) == 4
    assert client.post("/api/chat", json={"message": "x", "conversation_id": 999}).status_code == 404


def test_reports(client):
    for path, body in [
        ("outline", {"topic": "Microservices vs monoliths"}),
        ("proofread", {"text": "i has a apple"}),
        ("summarize", {"text": "Meeting notes ..."}),
    ]:
        assert client.post(f"/api/reports/{path}", json=body).status_code == 200



DIST_INDEX = Path(__file__).resolve().parents[2] / "frontend" / "dist" / "index.html"


@pytest.mark.skipif(not DIST_INDEX.exists(), reason="frontend not built (npm run build)")
def test_frontend_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Capri" in r.text
