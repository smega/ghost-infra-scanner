"""Sign-up form backend for ghostinfra.smega.eu ( "tell me when cleanup is ready" ; was the free audit request form until 2027-01-01 ).

Standard library only: http.server, sqlite3 and the local sendmail. Requests
are stored in SQLite and a notification goes to a local mailbox, so nothing
leaves the server.

Environment:
  LEADS_DB         SQLite path ( default /srv/ghostinfra/data/leads.db )
  LEADS_PORT       listen port on 127.0.0.1 ( default 8090 )
  LEADS_NOTIFY_TO  mailbox for notifications, empty disables mail
  LEADS_MAIL_FROM  sender address ( default ghostinfra@smega.eu )
"""

import json
import os
import re
import sqlite3
import subprocess
import threading
import time
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

DB_PATH = os.environ.get("LEADS_DB", "/srv/ghostinfra/data/leads.db")
PORT = int(os.environ.get("LEADS_PORT", "8090"))
NOTIFY_TO = os.environ.get("LEADS_NOTIFY_TO", "")
MAIL_FROM = os.environ.get("LEADS_MAIL_FROM", "ghostinfra@smega.eu")

MAX_BODY = 8 * 1024
RATE_LIMIT = 5  # submissions per IP per window
RATE_WINDOW = 3600  # seconds

FIELDS = {
    # name: ( max length, required )
    "name": (100, True),
    "email": (200, True),
    "company": (150, False),
    "spend": (40, False),
    "message": (2000, False),
}
SPEND_CHOICES = {"", "under-1k", "1k-5k", "5k-20k", "20k-100k", "over-100k", "not-sure"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT,
    spend TEXT,
    message TEXT,
    founding INTEGER NOT NULL DEFAULT 0,
    ip TEXT,
    user_agent TEXT
)
"""

_hits = {}
_hits_lock = threading.Lock()


def init_db(path=DB_PATH):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(SCHEMA)


def validate(form):
    """Return ( cleaned dict, error string or None )."""
    clean = {}
    for field, (max_len, required) in FIELDS.items():
        value = form.get(field, "").strip()
        if required and not value:
            return None, f"Please fill in {field}."
        if len(value) > max_len:
            return None, f"{field} is too long."
        clean[field] = value
    if not EMAIL_RE.match(clean["email"]):
        return None, "That email address doesn't look right."
    if clean["spend"] not in SPEND_CHOICES:
        return None, "Unknown spend range."
    clean["founding"] = 1 if form.get("founding") in ("on", "1", "true") else 0
    return clean, None


def rate_limited(ip, now=None):
    now = now or time.time()
    with _hits_lock:
        recent = [t for t in _hits.get(ip, []) if now - t < RATE_WINDOW]
        limited = len(recent) >= RATE_LIMIT
        if not limited:
            recent.append(now)
        _hits[ip] = recent
        return limited


def save(lead, ip, user_agent, path=DB_PATH):
    with sqlite3.connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO leads (created_at, name, email, company, spend, message, founding, ip, user_agent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                lead["name"], lead["email"], lead["company"], lead["spend"],
                lead["message"], lead["founding"], ip, user_agent[:300],
            ),
        )
        return cur.lastrowid


def notify(lead, lead_id):
    if not NOTIFY_TO:
        return
    msg = EmailMessage()
    msg["From"] = MAIL_FROM
    msg["To"] = NOTIFY_TO
    msg["Reply-To"] = lead["email"]
    founding = " [founding]" if lead["founding"] else ""
    msg["Subject"] = f"Ghost Infra sign-up #{lead_id}{founding}: {lead['company'] or lead['name']}"
    msg.set_content(
        f"Name:     {lead['name']}\n"
        f"Email:    {lead['email']}\n"
        f"Company:  {lead['company'] or '-'}\n"
        f"Spend:    {lead['spend'] or '-'}\n"
        f"Founding: {'yes' if lead['founding'] else 'no'}\n\n"
        f"{lead['message'] or '( no message )'}\n"
    )
    try:
        subprocess.run(["/usr/sbin/sendmail", "-t", "-oi"], input=msg.as_bytes(), timeout=15, check=True)
    except Exception as exc:  # the lead is already saved, mail is best effort
        print(f"notify failed for lead {lead_id}: {exc}", flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "ghostinfra-leads"

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path == "/api/health":
            return self._json(200, {"ok": True})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/lead":
            return self._json(404, {"error": "not found"})
        wants_json = "application/json" in self.headers.get("Accept", "")

        def reply(status, ok, text):
            if wants_json:
                return self._json(status, {"ok": ok, "message": text})
            return self._redirect("/?sent=1#updates" if ok else "/?error=1#updates")

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return reply(400, False, "Request too large or empty.")
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

        # Honeypot: humans never see this field. Pretend success to bots.
        if form.get("website"):
            return reply(200, True, "Thanks!")

        ip = self.headers.get("X-Real-IP") or self.client_address[0]
        if rate_limited(ip):
            return reply(429, False, "Too many requests, please try again later.")

        lead, error = validate(form)
        if error:
            return reply(400, False, error)

        lead_id = save(lead, ip, self.headers.get("User-Agent", ""))
        notify(lead, lead_id)
        return reply(200, True, "Thanks! You'll hear from me when automated cleanup is ready.")

    def log_message(self, fmt, *args):
        print(f"{self.headers.get('X-Real-IP', self.client_address[0]) if self.headers else '-'} {fmt % args}", flush=True)


def main():
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"listening on 127.0.0.1:{PORT}, db {DB_PATH}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
