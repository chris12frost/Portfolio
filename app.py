"""
Portfolio backend (Flask).

Serves the site, the content API, the contact form and a small admin inbox.

Run locally:
    pip install -r requirements.txt
    python app.py            -> http://127.0.0.1:5000
Admin inbox:
    set ADMIN_TOKEN in .env  -> http://127.0.0.1:5000/admin
"""

import json
import logging
import os
import re
import smtplib
import sqlite3
import threading
import time
from collections import defaultdict, deque
from email.message import EmailMessage
from hmac import compare_digest
from pathlib import Path

from flask import Flask, abort, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

try:  # .env support is optional
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CONTENT_FILE = BASE_DIR / "content.json"
DB_PATH = Path(os.getenv("DB_PATH", BASE_DIR / "data" / "portfolio.db"))

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
RATE_LIMIT = int(os.getenv("CONTACT_RATE_LIMIT", "5"))      # messages per window
RATE_WINDOW = int(os.getenv("CONTACT_RATE_WINDOW", "900"))  # window in seconds

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
FIELD_LIMITS = {"name": 100, "email": 200, "subject": 120, "message": 5000}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("portfolio")

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024  # 32 KB is plenty for a contact form
app.json.ensure_ascii = False
app.json.sort_keys = False

# Behind Render, Railway, Nginx etc. the real client IP is in X-Forwarded-For.
if os.getenv("TRUST_PROXY") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


# ---------------------------------------------------------------------------
# Database (SQLite)
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    email       TEXT    NOT NULL,
    subject     TEXT    NOT NULL DEFAULT '',
    message     TEXT    NOT NULL,
    ip          TEXT,
    user_agent  TEXT,
    is_read     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages (created_at DESC);
"""


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as db:
        db.executescript(SCHEMA)


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


init_db()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_content_cache = {"mtime": None, "data": None}


def load_content():
    """Read content.json, reloading it whenever the file changes."""
    mtime = CONTENT_FILE.stat().st_mtime
    if _content_cache["mtime"] != mtime:
        with CONTENT_FILE.open(encoding="utf-8") as f:
            _content_cache["data"] = json.load(f)
        _content_cache["mtime"] = mtime
    return _content_cache["data"]


# Simple in-memory rate limit per IP. It resets on restart and is per process,
# which is fine for a personal site. Use Redis if you run several workers.
_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def is_rate_limited(ip):
    now = time.time()
    with _hits_lock:
        q = _hits[ip]
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            return True
        q.append(now)
        return False


def one_line(value):
    """Collapse whitespace and newlines. Stops header injection in emails."""
    return " ".join(str(value).split())


def send_notification(msg_id, data):
    """Email the site owner about a new message. Skipped if SMTP is not set."""
    host = os.getenv("SMTP_HOST")
    to = os.getenv("NOTIFY_EMAIL")
    if not host or not to:
        return

    em = EmailMessage()
    em["Subject"] = f"Portfolio message #{msg_id}: {data['subject'] or 'No subject'}"
    em["From"] = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or to
    em["To"] = to
    em["Reply-To"] = data["email"]
    em.set_content(
        f"From: {data['name']} <{data['email']}>\n"
        f"Subject: {data['subject'] or 'No subject'}\n\n"
        f"{data['message']}\n"
    )

    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=15) as smtp:
            smtp.starttls()
            user = os.getenv("SMTP_USER")
            if user:
                smtp.login(user, os.getenv("SMTP_PASSWORD", ""))
            smtp.send_message(em)
        log.info("Notification sent for message %s", msg_id)
    except Exception:
        log.exception("Notification failed for message %s", msg_id)


def require_admin():
    if not ADMIN_TOKEN:
        abort(503, description="The inbox is off. Set ADMIN_TOKEN in .env and restart the server.")
    header = request.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not compare_digest(token.encode(), ADMIN_TOKEN.encode()):
        abort(401, description="Wrong admin token.")


def row_to_dict(row):
    d = dict(row)
    d["is_read"] = bool(d["is_read"])
    d.pop("user_agent", None)
    return d


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.get("/admin")
def admin_page():
    return send_from_directory(STATIC_DIR, "admin.html")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    return jsonify(ok=True)


@app.get("/api/content")
def content():
    return jsonify(load_content())


@app.post("/api/contact")
def contact():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Send the form as JSON."), 400

    # Honeypot: the "website" field is hidden from people. Bots fill it in.
    if str(data.get("website", "")).strip():
        return jsonify(ok=True), 201

    clean = {key: str(data.get(key, "")).strip() for key in FIELD_LIMITS}
    clean["name"] = one_line(clean["name"])
    clean["email"] = one_line(clean["email"])
    clean["subject"] = one_line(clean["subject"])

    errors = {}
    if not clean["name"]:
        errors["name"] = "Enter your name."
    if not EMAIL_RE.match(clean["email"]):
        errors["email"] = "Enter an email address like name@company.com."
    if len(clean["message"]) < 10:
        errors["message"] = "Write at least 10 characters."
    for key, limit in FIELD_LIMITS.items():
        if len(clean[key]) > limit:
            errors[key] = f"Keep this under {limit} characters."
    if errors:
        return jsonify(error="Check the fields marked in red.", fields=errors), 422

    ip = request.remote_addr or "unknown"
    if is_rate_limited(ip):
        minutes = max(1, RATE_WINDOW // 60)
        return jsonify(error=f"Too many messages from this connection. Try again in {minutes} minutes."), 429

    db = get_db()
    cur = db.execute(
        "INSERT INTO messages (name, email, subject, message, ip, user_agent) VALUES (?, ?, ?, ?, ?, ?)",
        (clean["name"], clean["email"], clean["subject"], clean["message"], ip,
         request.headers.get("User-Agent", "")[:300]),
    )
    db.commit()
    msg_id = cur.lastrowid
    log.info("New message %s from %s", msg_id, clean["email"])

    threading.Thread(target=send_notification, args=(msg_id, clean), daemon=True).start()
    return jsonify(ok=True, id=msg_id), 201


# ---------------------------------------------------------------------------
# Admin API (Authorization: Bearer <ADMIN_TOKEN>)
# ---------------------------------------------------------------------------

@app.get("/api/messages")
def list_messages():
    require_admin()
    sql = "SELECT * FROM messages"
    if request.args.get("unread") == "1":
        sql += " WHERE is_read = 0"
    sql += " ORDER BY created_at DESC, id DESC LIMIT 500"
    rows = get_db().execute(sql).fetchall()
    unread = get_db().execute("SELECT COUNT(*) FROM messages WHERE is_read = 0").fetchone()[0]
    return jsonify(messages=[row_to_dict(r) for r in rows], unread=unread)


@app.patch("/api/messages/<int:msg_id>")
def update_message(msg_id):
    require_admin()
    data = request.get_json(silent=True) or {}
    if "is_read" not in data:
        return jsonify(error="Send is_read as true or false."), 400
    db = get_db()
    cur = db.execute("UPDATE messages SET is_read = ? WHERE id = ?", (1 if data["is_read"] else 0, msg_id))
    db.commit()
    if cur.rowcount == 0:
        abort(404, description="Message not found.")
    return jsonify(ok=True)


@app.delete("/api/messages/<int:msg_id>")
def delete_message(msg_id):
    require_admin()
    db = get_db()
    cur = db.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
    db.commit()
    if cur.rowcount == 0:
        abort(404, description="Message not found.")
    return jsonify(ok=True)


# ---------------------------------------------------------------------------
# Errors and security headers
# ---------------------------------------------------------------------------

@app.errorhandler(HTTPException)
def handle_http_error(e):
    if request.path.startswith("/api/"):
        return jsonify(error=e.description), e.code
    return e


@app.after_request
def security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if request.path.startswith(("/admin", "/api/messages")):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "no-store"
    return resp


if __name__ == "__main__":
    app.run(
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG") == "1",
    )
