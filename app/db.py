"""Tiny SQLite persistence layer: doctors (profile + conversation state) and visits."""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS doctors (
    phone TEXT PRIMARY KEY,
    name TEXT, qualification TEXT, reg_no TEXT, clinic TEXT,
    letterhead_path TEXT, stamp_path TEXT,
    state TEXT DEFAULT 'ONBOARD_NAME',
    state_data TEXT DEFAULT '{}',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS visits (
    id TEXT PRIMARY KEY,
    doctor_phone TEXT,
    patient_name TEXT, patient_age TEXT, patient_sex TEXT, patient_phone TEXT,
    consent INTEGER DEFAULT 0,
    audio_paths TEXT DEFAULT '[]',
    transcript TEXT,
    rx_json TEXT,
    pdf_path TEXT,
    status TEXT DEFAULT 'RECORDING',   -- RECORDING | REVIEW | SENT | CANCELLED
    created_at TEXT, approved_at TEXT, sent_at TEXT
);
CREATE TABLE IF NOT EXISTS processed_messages (id TEXT PRIMARY KEY);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    c = sqlite3.connect(settings.DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)


def already_processed(message_id: str) -> bool:
    """WhatsApp retries webhooks; make processing idempotent."""
    with conn() as c:
        try:
            c.execute("INSERT INTO processed_messages(id) VALUES (?)", (message_id,))
            return False
        except sqlite3.IntegrityError:
            return True


# ---------- doctors ----------
def get_doctor(phone: str):
    with conn() as c:
        r = c.execute("SELECT * FROM doctors WHERE phone=?", (phone,)).fetchone()
        return dict(r) if r else None


def create_doctor(phone: str):
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO doctors(phone, created_at) VALUES (?, ?)", (phone, now()))
    return get_doctor(phone)


def update_doctor(phone: str, **fields):
    if "state_data" in fields and not isinstance(fields["state_data"], str):
        fields["state_data"] = json.dumps(fields["state_data"])
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE doctors SET {cols} WHERE phone=?", (*fields.values(), phone))


def state_data(doctor: dict) -> dict:
    return json.loads(doctor.get("state_data") or "{}")


# ---------- visits ----------
def create_visit(doctor_phone: str, **fields) -> str:
    vid = "RX-" + datetime.now().strftime("%y%m%d") + "-" + uuid.uuid4().hex[:5].upper()
    fields.update(id=vid, doctor_phone=doctor_phone, created_at=now())
    cols = ", ".join(fields)
    qs = ", ".join("?" for _ in fields)
    with conn() as c:
        c.execute(f"INSERT INTO visits({cols}) VALUES ({qs})", tuple(fields.values()))
    return vid


def get_visit(vid: str):
    with conn() as c:
        r = c.execute("SELECT * FROM visits WHERE id=?", (vid,)).fetchone()
        return dict(r) if r else None


def update_visit(vid: str, **fields):
    for k in ("audio_paths", "rx_json"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k], ensure_ascii=False)
    cols = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE visits SET {cols} WHERE id=?", (*fields.values(), vid))
