"""Container-only entry point. TLS terminates at the reverse proxy."""

import os
import threading
import time
from pathlib import Path

from waitress import serve

from app import create_app

if __name__ == "__main__":
    root = Path("/data")
    app = create_app(
        root / "files",
        online_origin=os.environ["PUBLIC_ORIGIN"],
        db_path=root / "jobs.db",
    )

    def clean():
        while True:
            time.sleep(15)
            app.extensions["videodrop"].expire(time.time())

    threading.Thread(target=clean, daemon=True).start()
    serve(
        app,
        host="0.0.0.0",
        port=8764,
        threads=6,
        connection_limit=48,
        max_request_body_size=262144,
        max_request_header_size=16384,
        channel_timeout=80,
    )
