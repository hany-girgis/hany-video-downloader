"""Start once on loopback. A local stop file keeps shutdown off the HTTP interface."""

import ctypes
import shutil
import sys
import threading
import webbrowser
from http.client import HTTPConnection
from pathlib import Path

from waitress import create_server

from app import BASE, HOST, PORT, create_app

STOP = Path(__file__).resolve().parent / ".runtime" / "stop"


def running():
    connection = HTTPConnection(HOST, timeout=2)
    try:
        connection.request("GET", "/api/status")
        response = connection.getresponse()
        return response.status == 200 and response.getheader("X-VideoDrop") == "1"
    except OSError:
        return False
    finally:
        connection.close()


def main():
    if "--stop" in sys.argv:
        if running():
            STOP.touch()
        return
    open_browser = "--no-browser" not in sys.argv
    if running():
        if open_browser:
            webbrowser.open(BASE)
        return
    missing = [name for name in ("ffmpeg", "ffprobe", "deno") if not shutil.which(name)]
    if missing:
        raise RuntimeError("Missing from PATH: " + ", ".join(missing))
    app = create_app()
    server = create_server(
        app,
        host="127.0.0.1",
        port=PORT,
        threads=4,
        max_request_body_size=4194304,
        connection_limit=32,
    )
    STOP.parent.mkdir(exist_ok=True)
    STOP.unlink(missing_ok=True)
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    try:
        if open_browser:
            webbrowser.open(BASE)
        while worker.is_alive() and not STOP.exists():
            worker.join(0.5)
    finally:
        slot = app.extensions["videodrop"]
        server.close()
        server.task_dispatcher.shutdown()
        slot.shutdown()
        STOP.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as exc:
        if sys.stderr is not None:
            raise
        ctypes.windll.user32.MessageBoxW(
            0, f"Could not start VideoDrop.\n{exc}", "VideoDrop", 16
        )
