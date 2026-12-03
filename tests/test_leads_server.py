import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "web" / "backend"))

import leads_server  # noqa: E402


def test_valid_form_is_cleaned():
    lead, error = leads_server.validate(
        {"name": " Ada ", "email": "ada@example.com", "spend": "5k-20k", "founding": "on"}
    )
    assert error is None
    assert lead["name"] == "Ada"
    assert lead["founding"] == 1
    assert lead["company"] == ""


def test_missing_and_bad_fields_are_rejected():
    assert leads_server.validate({"email": "ada@example.com"})[1]
    assert leads_server.validate({"name": "Ada", "email": "not-an-email"})[1]
    assert leads_server.validate({"name": "Ada", "email": "a@b.co", "spend": "lots"})[1]
    assert leads_server.validate({"name": "x" * 101, "email": "a@b.co"})[1]


def test_rate_limit_per_ip():
    leads_server._hits.clear()
    results = [leads_server.rate_limited("192.0.2.1", now=1000.0 + i) for i in range(6)]
    assert results == [False] * 5 + [True]
    assert leads_server.rate_limited("192.0.2.2", now=1006.0) is False
    assert leads_server.rate_limited("192.0.2.1", now=1000.0 + 3601) is False


def test_save_writes_a_row(tmp_path):
    db = str(tmp_path / "leads.db")
    leads_server.init_db(db)
    lead, _ = leads_server.validate({"name": "Ada", "email": "ada@example.com"})
    lead_id = leads_server.save(lead, "192.0.2.1", "pytest", path=db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT name, email FROM leads WHERE id = ?", (lead_id,)).fetchone() == ("Ada", "ada@example.com")
