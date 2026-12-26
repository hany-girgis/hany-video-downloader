import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app import create_app

URL = "https://youtu.be/lX5iVyfF3N0"
URL2 = "https://www.facebook.com/watch/?v=2047215991973618"
URL3 = "https://youtu.be/RKDu0B24pS0"
BASE = "http://127.0.0.1:8764"
ONLINE = "https://test.invalid"
HEADERS = {"Origin": BASE, "X-VideoDrop": "1"}


def client(tmp_path, download=None, opener=None, online=False):
    app = create_app(
        tmp_path / "dest",
        download=download or Mock(),
        opener=opener or Mock(),
        online_origin=ONLINE if online else None,
        db_path=tmp_path / "state.db",
    )
    app.config["SERVER_NAME"] = "test.invalid" if online else "127.0.0.1:8764"
    app.config["PREFERRED_URL_SCHEME"] = "https" if online else "http"
    app.testing = True
    c = app.test_client()
    c.get("/api/status")
    return c


def post(c, endpoint, **data):
    return c.post(
        "/api/" + endpoint,
        json=data,
        headers={
            **HEADERS,
            "Origin": ONLINE
            if c.application.config["SERVER_NAME"] == "test.invalid"
            else BASE,
        },
    )


def wait(c, state, count=1):
    for _ in range(200):
        jobs = c.get("/api/status").json["jobs"]
        if len([j for j in jobs if j["state"] == state]) >= count:
            return next(j for j in jobs if j["state"] == state)
        time.sleep(0.025)
    pytest.fail(str(jobs))


def test_access_boundary(tmp_path):
    c = client(tmp_path)
    assert c.get("/api/status").json["jobs"] == []
    assert c.get("/api/status", headers={"Host": "foreign.test"}).status_code == 403
    assert c.post("/api/download", json={"url": URL}).status_code == 403
    assert (
        c.post(
            "/api/folder", json={}, headers={**HEADERS, "Origin": "https://example.com"}
        ).status_code
        == 403
    )
    assert c.post("/api/download", headers=HEADERS, json=[]).status_code == 400
    assert post(c, "download", urls=123).status_code == 400
    assert c.get("/").headers["X-Frame-Options"] == "DENY"


def test_queue_and_cancel(tmp_path):
    from engine import Cancelled

    def work(url, directory, update, cancel):
        update(state="downloading", progress=55)
        assert cancel.wait(6)
        raise Cancelled()

    c = client(tmp_path, work)
    req = str(uuid4())
    sent = [URL, URL2, URL3, URL, "https://example.com/"]
    data = post(c, "download", urls=sent, requestId=req).json
    assert data["accepted"] == 3 and len(data["rejected"]) == 2
    assert len(post(c, "download", urls=sent, requestId=req).json["jobs"]) == 3
    one = wait(c, "downloading", 2)
    assert one["progress"] == 55
    wait(c, "queued")
    assert post(c, "cancel", id="stale").status_code == 409
    assert post(c, "cancel", id=one["id"]).status_code == 200
    wait(c, "cancelled")
    wait(c, "downloading", 2)
    c.application.extensions["videodrop"].shutdown()
    wait(c, "cancelled", 3)


def write_video(url, directory, update, cancel):
    file = directory / ("movie-" + uuid4().hex + ".mp4")
    file.write_bytes(b"test")
    update(title="Demo", quality="1080p")
    return file


def test_persist_and_open(tmp_path):
    opened = []
    c = client(tmp_path, write_video, opened.append)
    assert post(c, "download", urls=[URL, URL2]).status_code == 202
    wait(c, "done", 2)
    assert post(c, "folder", path="D:/").json == {"ok": True}
    assert opened == [tmp_path / "dest"]
    c.application.extensions["videodrop"].shutdown()
    c = client(tmp_path, write_video)
    assert len(c.get("/api/status").json["jobs"]) == 2


def test_online_privacy_expiry(tmp_path):
    c = client(tmp_path, write_video, online=True)
    other = c.application.test_client()
    other.get("/api/status")
    assert post(c, "download", urls=[URL]).status_code == 202
    job = wait(c, "done")
    route = "/api/file/" + job["id"]
    assert other.get("/api/status").json["jobs"] == []
    assert other.get(route).status_code == 404
    assert post(other, "cancel", id=job["id"]).status_code == 409
    assert post(c, "folder").status_code == 404
    with c.get(route) as resp:
        assert resp.data == b"test"
        assert "attachment" in resp.headers["Content-Disposition"]
    c.application.extensions["videodrop"].expire(time.time() + 3700)
    assert c.get(route).status_code == 404
    assert not list((tmp_path / "dest").rglob("*.mp4"))


def test_unexpected_errors_are_private(tmp_path):
    c = client(tmp_path, Mock(side_effect=RuntimeError("sensitive.example")))
    assert post(c, "download", urls=[URL]).status_code == 202
    assert "sensitive" not in wait(c, "error")["error"]


@pytest.mark.parametrize(
    "online,size,state",
    [
        (True, 1024**3, "done"),
        (True, 1024**3 + 1, "error"),
        (False, 1024**3 + 1, "done"),
    ],
)
def test_final_file_size_boundary(tmp_path, monkeypatch, online, size, state):
    import queue_store

    monkeypatch.setattr(
        queue_store.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3)
    )

    def work(url, directory, update, cancel):
        saved = write_video(url, directory, update, cancel)
        # Exercise queue admission and the final size check without a GiB allocation.
        return SimpleNamespace(
            name=saved.name, stat=lambda: SimpleNamespace(st_size=size)
        )

    c = client(tmp_path, work, online=online)
    worker = c.application.extensions["videodrop"]
    try:
        assert post(c, "download", urls=[URL]).status_code == 202
        job = wait(c, state)
        if state == "done":
            assert worker.jobs[job["id"]]["size"] == size
            assert len(list((tmp_path / "dest").rglob("*.mp4"))) == 1
            if online:
                with c.get("/api/file/" + job["id"]) as resp:
                    assert resp.status_code == 200 and resp.data == b"test"
        else:
            assert "1 GB" in job["error"]
            assert c.get("/api/file/" + job["id"]).status_code == 404
            assert not (tmp_path / "dest" / job["id"]).exists()
    finally:
        worker.shutdown()


def test_online_file_expires_at_exactly_one_hour(tmp_path, monkeypatch):
    import queue_store

    now = [time.time()]
    monkeypatch.setattr(queue_store.time, "time", lambda: now[0])
    monkeypatch.setattr(
        queue_store.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3)
    )
    c = client(tmp_path, write_video, online=True)
    worker = c.application.extensions["videodrop"]
    try:
        assert post(c, "download", urls=[URL]).status_code == 202
        job = wait(c, "done")
        stored = worker.jobs[job["id"]]
        assert stored["expires"] == stored["ended"] + 3600
        route = "/api/file/" + job["id"]
        folder = tmp_path / "dest" / job["id"]

        now[0] = stored["ended"] + 3599.999
        worker.expire(now[0])
        assert folder.exists() and stored["state"] == "done"
        with c.get(route) as resp:
            assert resp.status_code == 200 and resp.data == b"test"

        now[0] = stored["ended"] + 3600
        assert c.get(route).status_code == 404
        worker.expire(now[0])
        assert not folder.exists()
        assert stored["state"] == "expired" and stored["size"] == 0
    finally:
        worker.shutdown()


def test_expiry_retries_after_filesystem_failure(tmp_path, monkeypatch):
    import queue_store

    c = client(tmp_path, write_video, online=True)
    post(c, "download", urls=[URL])
    j = wait(c, "done")
    folder = tmp_path / "dest" / j["id"]
    worker = c.application.extensions["videodrop"]
    with monkeypatch.context() as patch:
        patch.setattr(queue_store.shutil, "rmtree", Mock(side_effect=OSError()))
        worker.expire(time.time() + 3700)
        assert folder.exists() and worker.jobs[j["id"]]["size"] > 0
    worker.expire(time.time() + 3702)
    assert not folder.exists() and worker.jobs[j["id"]]["state"] == "expired"


def test_queue_immediately_fills_free_slot(tmp_path):
    first = threading.Event()
    second = threading.Event()
    three = threading.Event()

    def work(url, directory, update, cancel):
        if "lX5iVyfF3N0" in url:
            first.wait(4)
        elif "facebook.com" in url:
            second.wait(4)
        else:
            three.set()
        return write_video(url, directory, update, cancel)

    c = client(tmp_path, work)
    try:
        resp = post(c, "download", urls=[URL, URL2, URL3]).json
        assert resp["accepted"] == 3
        assert not three.is_set()
        first.set()
        assert three.wait(3)
        assert not second.is_set()
    finally:
        second.set()
    wait(c, "done", 3)


def test_restart_cleans_interrupted_upload(tmp_path):
    import queue_store

    c = client(tmp_path, write_video, online=True)
    service = c.application.extensions["videodrop"]
    job = queue_store.new_job("owner", URL, "YouTube")
    job.update(state="downloading")
    service.save(job)
    folder = tmp_path / "dest" / job["id"]
    folder.mkdir()
    (folder / "segment.part").write_bytes(b"partial")
    service.shutdown()
    c2 = client(tmp_path, write_video, online=True)
    assert not folder.exists()
    assert c2.application.extensions["videodrop"].jobs[job["id"]]["state"] == "error"


def test_attempt_limit(tmp_path):
    c = client(tmp_path, write_video, online=True)
    assert post(c, "download", urls=["bad"] * 95).json["accepted"] == 0
    assert post(c, "download", urls=["bad"] * 95).status_code == 429
