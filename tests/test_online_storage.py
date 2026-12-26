import threading
from types import SimpleNamespace

import engine
import queue_store


def test_online_reserves_space_for_two_merges_and_resumes(tmp_path, monkeypatch):
    disk = SimpleNamespace(free=queue_store.DISK_FLOOR + engine.ONLINE_WORKSPACE - 1)
    monkeypatch.setattr(queue_store.shutil, "disk_usage", lambda _: disk)
    monkeypatch.setattr(threading.Thread, "start", lambda _: None)
    worker = queue_store.Downloads(tmp_path, tmp_path / "jobs.db", None, True)
    try:
        for i in range(3):
            worker.save(
                queue_store.new_job("owner", f"https://example.org/{i}", "Test")
            )
        worker.pump()
        assert not worker.live
        disk.free += 1
        worker.pump()
        assert len(worker.live) == 1
        disk.free += engine.ONLINE_WORKSPACE - 1
        active = tmp_path / next(iter(worker.live)) / "transfer"
        active.mkdir(parents=True)
        (active / "track.part").write_bytes(b"v" * 4096)
        disk.free -= 4096
        worker.pump()
        assert len(worker.live) == 1
        disk.free += 1
        worker.pump()
        assert len(worker.live) == 2
    finally:
        worker.shutdown()
        worker.db.close()
