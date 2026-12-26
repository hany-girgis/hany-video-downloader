"""Durable FIFO. Active slots are process-local and each owns a cancellation event."""

import json
import shutil
import sqlite3
import stat
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import engine
from catalog import identify, resolve

ACTIVE = {"checking", "downloading", "merging", "cancelling"}
PENDING = ACTIVE | {"queued"}
TOTAL = 8 * 1024**3
DISK_FLOOR = 4 * 1024**3


def _occupied(folder):
    # The filesystem already deducted these blocks from free space. Never
    # credit sparse holes, symlinks or the same inode twice during a rename.
    seen = set()
    used = 0
    for path in folder.rglob("*"):
        try:
            entry = path.lstat()
        except OSError:
            continue
        key = (entry.st_dev, entry.st_ino)
        if stat.S_ISREG(entry.st_mode) and key not in seen:
            seen.add(key)
            allocated = getattr(entry, "st_blocks", None)
            used += (
                min(entry.st_size, allocated * 512)
                if allocated is not None
                else entry.st_size
            )
    return min(used, engine.ONLINE_WORKSPACE)


class Busy(Exception):
    pass


def new_job(owner, url, platform):
    parsed = urlsplit(url)
    ref = (
        parse_qs(parsed.query).get("v", [""])[0]
        or parsed.path.rstrip("/").split("/")[-1]
    )
    suffix = ref[-16:] if ref.replace("-", "").replace("_", "").isalnum() else ""
    return {
        "label": f"{platform} - {suffix}" if suffix else "Video",
        "owner": owner,
        "url": url,
        "platform": platform,
        "id": uuid4().hex,
        "state": "queued",
        "progress": None,
        "created": time.time(),
        "expires": None,
        "title": "",
        "quality": "",
        "speed": "",
        "filename": "",
        "error": "",
    }


class Downloads:
    def __init__(self, folder, db_path, download, online):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.online = online
        self.download = download
        self.lock = threading.RLock()
        self.live = {}
        self.closed = False
        self.receipts = OrderedDict()
        self.admissions = deque()
        self.attempts = deque()
        self.validation = threading.BoundedSemaphore(2)
        db_path.parent.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, body TEXT NOT NULL)"
        )
        self.jobs = {
            i: json.loads(body)
            for i, body in self.db.execute("SELECT id,body FROM jobs ORDER BY rowid")
        }
        for job in self.jobs.values():
            if job["state"] in ACTIVE:
                self.finish(
                    job, "error", "Download interrupted. Submit the link again."
                )
        if online:
            self.admissions.extend(
                sorted(
                    (j["created"], j["owner"])
                    for j in self.jobs.values()
                    if j["created"] > time.time() - 3600
                )
            )
            self.expire(time.time(), start=False)
            for d in self.folder.iterdir():
                if (
                    d.is_dir()
                    and d.name not in self.jobs
                    and len(d.name) == 32
                    and d.name.isalnum()
                ):
                    shutil.rmtree(d, ignore_errors=True)
        else:
            self.index_existing()
        with self.lock:
            self.pump()

    def index_existing(self):
        known = {j["filename"] for j in self.jobs.values()}
        for p in sorted(self.folder.iterdir(), key=lambda f: f.name):
            if (
                p.is_symlink()
                or not p.is_file()
                or p.name in known
                or p.suffix.lower() not in engine.MEDIA_EXTENSIONS
            ):
                continue
            job = new_job("local", "", "Local file")
            job.update(
                title=p.stem,
                filename=p.name,
                state="done",
                progress=100,
                created=p.stat().st_mtime,
            )
            self.save(job)

    def save(self, job):
        with self.db:
            self.db.execute(
                "INSERT INTO jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (job["id"], json.dumps(job, ensure_ascii=True)),
            )
        self.jobs[job["id"]] = job

    def finish(self, job, state, error=""):
        job.update(state=state, error=error, speed="", url="", ended=time.time())
        if self.online:
            job["expires"] = job["ended"] + 3600
        self.save(job)

    def status(self, owner):
        with self.lock:
            active = []
            history = []
            for job in self.jobs.values():
                if job["owner"] != owner:
                    continue
                row = {
                    k: v
                    for k, v in job.items()
                    if k not in {"url", "owner", "ended", "size"}
                }
                if job["state"] in PENDING:
                    active.append(row)
                else:
                    history.append((job.get("ended", job["created"]), row))
            history.sort(key=lambda h: h[0], reverse=True)
            return active + [r for _, r in history]

    def submit(self, owner, urls, receipt):
        with self.lock:
            if receipt and (owner, receipt) in self.receipts:
                return self.receipts[owner, receipt]
            if self.online:
                now = time.monotonic()
                while self.attempts and self.attempts[0][0] < now - 60:
                    self.attempts.popleft()
                if (
                    len(self.attempts) >= 500
                    or sum(o == owner for _, o in self.attempts) + len(urls) > 150
                ):
                    raise Busy
                self.attempts.extend((now, owner) for _ in urls)
        if not self.validation.acquire(blocking=False):
            raise Busy
        validated = []
        try:
            for url in urls:
                try:
                    normalized, site = identify(url)
                except ValueError as exc:
                    validated.append((url, None, str(exc)))
                    continue
                validated.append((url, normalized, site))
        finally:
            self.validation.release()
        with self.lock:
            if receipt and (owner, receipt) in self.receipts:
                return self.receipts[owner, receipt]
            count = 0
            rejected = []
            for url, normalized, site in validated:
                if not normalized:
                    rejected.append({"url": url, "error": site})
                    continue
                pending = [j for j in self.jobs.values() if j["state"] in PENDING]
                mine = [j for j in pending if j["owner"] == owner]
                now = time.time()
                while self.admissions and self.admissions[0][0] < now - 3600:
                    self.admissions.popleft()
                error = ""
                if any(j["url"] == normalized for j in mine):
                    error = "This video is already in your queue."
                elif self.closed or (
                    self.online and (len(pending) >= 300 or len(mine) >= 100)
                ):
                    error = "Queue full. Try again when a download finishes."
                elif self.online and (
                    len(self.admissions) >= 300
                    or sum(o == owner for _, o in self.admissions) >= 100
                ):
                    error = "Hourly limit reached. Please try later."
                if error:
                    rejected.append({"url": url, "error": error})
                    continue
                self.save(new_job(owner, normalized, site))
                if self.online:
                    self.admissions.append((now, owner))
                count += 1
            self.pump()
            result = {"accepted": count, "rejected": rejected}
            if receipt:
                self.receipts[owner, receipt] = result
                if len(self.receipts) > 256:
                    self.receipts.popitem(last=False)
            return result

    def pump(self):
        if self.closed:
            return
        for job in self.jobs.values():
            if len(self.live) >= 2:
                break
            if job["state"] != "queued":
                continue
            if self.online:
                reserved = (1 + len(self.live)) * engine.ONLINE_WORKSPACE
                stored = sum(j.get("size", 0) for j in self.jobs.values())
                if stored + reserved > TOTAL:
                    break
                required = DISK_FLOOR + reserved
                if shutil.disk_usage(self.folder).free < required:
                    occupied = sum(_occupied(self.folder / key) for key in self.live)
                    if shutil.disk_usage(self.folder).free < required - occupied:
                        break
            event = threading.Event()
            job.update(state="checking")
            self.save(job)
            self.live[job["id"]] = event
            threading.Thread(target=self.run, args=(job, event), daemon=False).start()

    def run(self, job, event):
        def update(**changes):
            with self.lock:
                if not event.is_set():
                    job.update(changes)

        folder = self.folder / job["id"] if self.online else self.folder
        error = ""
        state = "error"
        timeout = threading.Timer(600, event.set) if self.online else None
        if timeout:
            timeout.daemon = True
            timeout.start()
        try:
            try:
                url, platform = resolve(job["url"])
            except ValueError as exc:
                raise engine.DownloadError(str(exc)) from None
            if event.is_set():
                raise engine.Cancelled()
            update(platform=platform)
            folder.mkdir(parents=True, exist_ok=True)
            saved = self.download(url, folder, update, event)
            size = saved.stat().st_size
            if self.online and size > engine.ONLINE_FILE_LIMIT:
                raise engine.DownloadError(engine.ONLINE_SIZE_ERROR)
            with self.lock:
                job.update(filename=saved.name, progress=100, size=size)
            state = "done"
        except engine.Cancelled:
            if self.online and job["state"] != "cancelling":
                error = "Download timed out. Please try a shorter video."
            else:
                state = "cancelled"
        except engine.DownloadError as exc:
            error = str(exc)
        except OSError:
            error = "Could not save the video. Check available space."
        except Exception:  # noqa: BLE001 - do not expose upstream responses to clients
            error = "Could not finish this download. Check the link and try again."
        finally:
            if timeout:
                timeout.cancel()
            if self.online and state != "done":
                shutil.rmtree(folder, ignore_errors=True)
            with self.lock:
                self.live.pop(job["id"], None)
                self.finish(job, state, error)
                self.pump()

    def cancel(self, owner, identifier):
        with self.lock:
            j = self.jobs.get(identifier)
            if not j or j["owner"] != owner or j["state"] not in PENDING:
                return False
            if j["state"] == "queued":
                self.finish(j, "cancelled")
            else:
                j.update(state="cancelling")
                self.live[identifier].set()
            return True

    def file(self, owner, identifier):
        with self.lock:
            j = self.jobs.get(identifier)
            if (
                not self.online
                or not j
                or j["owner"] != owner
                or j["state"] != "done"
                or j["expires"] <= time.time()
            ):
                return None
            path = self.folder / identifier / j["filename"]
            return path if path.is_file() and not path.is_symlink() else None

    def expire(self, now, *, start=True):
        if not self.online:
            return
        with self.lock:
            for key, j in list(self.jobs.items()):
                expired = j["expires"] and j["expires"] <= now
                if j["state"] in ("error", "cancelled", "expired") or (
                    j["state"] == "done" and expired
                ):
                    folder = self.folder / key
                    try:
                        if folder.exists():
                            shutil.rmtree(folder)
                    except OSError:
                        if j["state"] != "done" and not j.get("size"):
                            j.update(size=engine.ONLINE_WORKSPACE)
                            self.save(j)
                        continue
                    if j["state"] == "done":
                        j.update(state="expired", size=0, filename="")
                        self.save(j)
                    elif j.get("size"):
                        j.update(size=0)
                        self.save(j)
                    if j["expires"] and j["expires"] <= now - 86400:
                        with self.db:
                            self.db.execute("DELETE FROM jobs WHERE id=?", (key,))
                        del self.jobs[key]
            if start:
                self.pump()

    def shutdown(self):
        with self.lock:
            self.closed = True
            for ident, event in self.live.items():
                self.jobs[ident]["state"] = "cancelling"
                event.set()
