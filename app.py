"""Shared Windows and hosted HTTP API. Only Windows may open folders."""

import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, g, request, send_file
from werkzeug.exceptions import HTTPException

import engine
from catalog import FEATURED, NAMES
from queue_store import Busy, Downloads

PORT = 8764
HOST = f"127.0.0.1:{PORT}"
BASE = "http://" + HOST
DESTINATION = Path.home() / "Downloads" / "VideoDrop"
COOKIE = "__Host-videodrop"


def open_folder(folder):
    os.startfile(str(folder))


def create_app(
    directory=DESTINATION,
    download=engine.download,
    opener=open_folder,
    *,
    online_origin=None,
    db_path=None,
):
    app = Flask(__name__, static_url_path="")
    online = bool(online_origin)
    origin = online_origin or BASE
    host = urlsplit(origin).netloc
    app.config["MAX_CONTENT_LENGTH"] = 262144 if online else 4 * 1024**2
    db_path = db_path or Path(__file__).parent / ".runtime" / "jobs.db"
    slots = Downloads(directory, db_path, download, online)
    app.extensions["videodrop"] = slots

    @app.before_request
    def boundary():
        if (
            request.environ.get("HTTP_HOST") != host
            or request.headers.get("Origin", origin) != origin
            or (
                request.path.startswith("/api/")
                and request.headers.get("Sec-Fetch-Site")
                not in (None, "none", "same-origin")
            )
        ):
            return {"error": "Use the VideoDrop page."}, 403
        g.owner = "local"
        if online:
            g.owner = request.cookies.get(COOKIE, "")
            if not re.fullmatch("[0-9a-f]{64}", g.owner):
                if request.method == "POST":
                    return {
                        "error": "Enable first-party cookies and reload this page."
                    }, 403
                g.owner = secrets.token_hex(32)
                g.set_cookie = request.path in ("/", "/api/status")
        if request.method == "POST":
            if (
                request.headers.get("X-VideoDrop") != "1"
                or request.headers.get("Origin") != origin
            ):
                return {"error": "Use the VideoDrop page."}, 403
            if not isinstance(request.get_json(silent=True), dict):
                return {"error": "Expected a JSON object."}, 400

    @app.after_request
    def secure(response):
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-VideoDrop": "1",
            }
        )
        if getattr(g, "set_cookie", False):
            response.set_cookie(
                COOKIE,
                g.owner,
                secure=True,
                httponly=True,
                samesite="Lax",
                max_age=7 * 86400,
                path="/",
            )
        return response

    @app.errorhandler(HTTPException)
    def bad_request(exc):
        return {"error": exc.name}, exc.code

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/sources")
    def sources():
        info = (
            f"VideoDrop by Hany Girgis\n\n{len(NAMES)} eligible yt-dlp extractors. "
            "Each needs a direct link to a single public video. Some sites restrict access by network, region or account. "
            "Playlists, generic sites, live, private and protected content are excluded. "
            "Google video shares are resolved if they identify a supported video.\n\n"
        )
        return Response(info + "\n".join(NAMES), mimetype="text/plain")

    @app.get("/api/status")
    def status():
        return {"online": online, "sources": FEATURED, "jobs": slots.status(g.owner)}

    @app.post("/api/download")
    def start():
        data = request.json
        urls = data.get("urls")
        receipt = data.get("requestId")
        maximum = 100 if online else 1000
        if (
            not isinstance(urls, list)
            or not 1 <= len(urls) <= maximum
            or not all(isinstance(u, str) for u in urls)
        ):
            return {"error": f"Submit 1 to {maximum} links at a time."}, 400
        if receipt is not None and (not isinstance(receipt, str) or len(receipt) > 80):
            return {"error": "Invalid submission ID."}, 400
        try:
            result = slots.submit(g.owner, urls, receipt)
        except Busy:
            return {
                "error": "Too many requests. Please wait a minute and try again."
            }, 429
        return {**status(), **result}, 202

    @app.post("/api/cancel")
    def stop():
        ident = request.json.get("id")
        if not isinstance(ident, str) or not slots.cancel(g.owner, ident):
            return {"error": "This download is no longer active."}, 409
        return status()

    @app.get("/api/file/<identifier>")
    def file(identifier):
        path = slots.file(g.owner, identifier)
        if not path:
            return {"error": "File unavailable or expired."}, 404
        return send_file(
            path,
            as_attachment=True,
            mimetype="application/octet-stream",
            conditional=True,
        )

    @app.post("/api/folder")
    def folder():
        if online:
            return {"error": "Unavailable online."}, 404
        try:
            directory.mkdir(parents=True, exist_ok=True)
            opener(directory)
            return {"ok": True}
        except OSError:
            return {"error": "Windows could not open Downloads\\VideoDrop."}, 500

    return app
