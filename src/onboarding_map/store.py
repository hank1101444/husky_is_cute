"""SQLite persistence for maps, claim reviews, questions and evaluation stats."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Literal

from onboarding_map.models import (
    Claim,
    Invite,
    OnboardingMapDraft,
    Question,
    RepoSnapshot,
    ReviewStats,
    User,
    UserRole,
    ValidationResult,
)

ReviewAction = Literal["confirm", "edit", "flag"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    draft_json TEXT NOT NULL,
    invalid_key_files_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claims (
    map_id INTEGER NOT NULL REFERENCES maps(id),
    claim_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    module_id TEXT,
    ai_text TEXT NOT NULL,
    text TEXT NOT NULL,
    source_ids_json TEXT NOT NULL,
    valid INTEGER NOT NULL,
    problems_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'inferred',
    PRIMARY KEY (map_id, claim_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL,
    claim_id TEXT NOT NULL,
    action TEXT NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL,
    module_id TEXT NOT NULL,
    text TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    answer TEXT,
    answered_at TEXT,
    asked_by TEXT,
    answered_by TEXT
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY COLLATE NOCASE,
    role TEXT NOT NULL,
    salt TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_by TEXT,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""
# Columns added after the first release: (table, column, type). Added to older databases on open.
_ADDED_COLUMNS = [("questions", "asked_by", "TEXT"), ("questions", "answered_by", "TEXT")]

MIN_PASSWORD_LENGTH = 8
SESSION_DAYS = 7
MAX_USERNAME_LENGTH = 32
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I: codes are read aloud and retyped


def _hash_password(password: str, salt: bytes) -> str:
    # scrypt is in the standard library; parameters follow the OWASP minimum for scrypt.
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


def _token_hash(token: str) -> str:
    # Only the hash is stored, so a copy of the database does not log anyone in.
    return hashlib.sha256(token.encode()).hexdigest()


def _check_credentials(username: str, password: str) -> str:
    username = username.strip()
    if not username:
        raise ValueError("帳號不能是空的")
    if len(username) > MAX_USERNAME_LENGTH:
        raise ValueError(f"帳號最多 {MAX_USERNAME_LENGTH} 個字")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"密碼至少要 {MIN_PASSWORD_LENGTH} 個字元")
    return username


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class LoadedMap:
    map_id: int
    repo_url: str
    created_at: str
    snapshot: RepoSnapshot
    draft: OnboardingMapDraft
    invalid_key_files: dict[str, list[str]]
    claims: list[Claim]


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(_SCHEMA)
            for table, column, kind in _ADDED_COLUMNS:
                existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        # A new connection per call: Streamlit reruns the script on different threads.
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def save_map(self, snapshot: RepoSnapshot, draft: OnboardingMapDraft, result: ValidationResult) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO maps (repo_url, created_at, snapshot_json, draft_json, invalid_key_files_json)"
                " VALUES (?, ?, ?, ?, ?)",
                (snapshot.url, _now(), snapshot.model_dump_json(), draft.model_dump_json(),
                 json.dumps(result.invalid_key_files, ensure_ascii=False)),
            )
            map_id = cur.lastrowid
            conn.executemany(
                "INSERT INTO claims (map_id, claim_id, kind, module_id, ai_text, text, source_ids_json, valid,"
                " problems_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(map_id, c.id, c.kind, c.module_id, c.ai_text or c.text, c.text,
                  json.dumps(c.source_ids, ensure_ascii=False), int(c.valid),
                  json.dumps(c.problems, ensure_ascii=False)) for c in result.claims],
            )
        return map_id

    def list_maps(self) -> list[tuple[int, str, str]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT id, repo_url, created_at FROM maps ORDER BY id DESC").fetchall()
        return [(r["id"], r["repo_url"], r["created_at"]) for r in rows]

    def demo_map_ids(self) -> set[int]:
        """Maps saved from the offline sample (``RepoSnapshot.demo``), so the UI can mark them before opening."""
        with self._conn() as conn:
            rows = conn.execute("SELECT id FROM maps WHERE json_extract(snapshot_json, '$.demo') = 1").fetchall()
        return {r["id"] for r in rows}

    def load_map(self, map_id: int) -> LoadedMap:
        with self._conn() as conn:
            m = conn.execute("SELECT * FROM maps WHERE id = ?", (map_id,)).fetchone()
            if m is None:
                raise KeyError(map_id)
            rows = conn.execute("SELECT * FROM claims WHERE map_id = ? ORDER BY rowid", (map_id,)).fetchall()
        claims = [
            Claim(id=r["claim_id"], kind=r["kind"], module_id=r["module_id"], text=r["text"],
                  source_ids=json.loads(r["source_ids_json"]), valid=bool(r["valid"]),
                  problems=json.loads(r["problems_json"]), status=r["status"], ai_text=r["ai_text"])
            for r in rows
        ]
        return LoadedMap(
            map_id=m["id"], repo_url=m["repo_url"], created_at=m["created_at"],
            snapshot=RepoSnapshot.model_validate_json(m["snapshot_json"]),
            draft=OnboardingMapDraft.model_validate_json(m["draft_json"]),
            invalid_key_files=json.loads(m["invalid_key_files_json"]),
            claims=claims,
        )

    def review_claim(self, map_id: int, claim_id: str, action: ReviewAction, new_text: str | None = None) -> None:
        if action == "edit" and not (new_text and new_text.strip()):
            raise ValueError("修改內容不能是空的")
        status = "flagged" if action == "flag" else "verified"
        with self._conn() as conn:
            if action == "edit":
                cur = conn.execute("UPDATE claims SET status = ?, text = ? WHERE map_id = ? AND claim_id = ?",
                                   (status, new_text.strip(), map_id, claim_id))
            else:
                cur = conn.execute("UPDATE claims SET status = ? WHERE map_id = ? AND claim_id = ?",
                                   (status, map_id, claim_id))
            if cur.rowcount == 0:
                raise KeyError(claim_id)
            conn.execute("INSERT INTO events (map_id, claim_id, action, at) VALUES (?, ?, ?, ?)",
                         (map_id, claim_id, action, _now()))

    def ask(self, map_id: int, module_id: str, text: str, asked_by: str | None = None) -> int:
        if not text.strip():
            raise ValueError("問題不能是空的")
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO questions (map_id, module_id, text, asked_at, asked_by) VALUES (?, ?, ?, ?, ?)",
                (map_id, module_id, text.strip(), _now(), asked_by),
            )
        return cur.lastrowid

    def answer(self, question_id: int, text: str, answered_by: str | None = None) -> None:
        if not text.strip():
            raise ValueError("回答不能是空的")
        with self._conn() as conn:
            conn.execute("UPDATE questions SET answer = ?, answered_at = ?, answered_by = ? WHERE id = ?",
                         (text.strip(), _now(), answered_by, question_id))

    def questions(self, map_id: int, module_id: str | None = None) -> list[Question]:
        sql, params = "SELECT * FROM questions WHERE map_id = ?", [map_id]
        if module_id is not None:
            sql += " AND module_id = ?"
            params.append(module_id)
        with self._conn() as conn:
            rows = conn.execute(sql + " ORDER BY id", params).fetchall()
        return [Question(**dict(r)) for r in rows]

    def stats(self, map_id: int) -> ReviewStats:
        with self._conn() as conn:
            claims = conn.execute("SELECT status, text, ai_text FROM claims WHERE map_id = ?", (map_id,)).fetchall()
            events = conn.execute("SELECT at FROM events WHERE map_id = ? ORDER BY id", (map_id,)).fetchall()
            n_questions = conn.execute("SELECT COUNT(*) FROM questions WHERE map_id = ?", (map_id,)).fetchone()[0]
        minutes = None
        if events:
            first, last = (datetime.fromisoformat(events[i]["at"]) for i in (0, -1))
            minutes = (last - first).total_seconds() / 60
        # Current state, same definition as the 「人工修改」 label (Claim.human_edited): a verified claim
        # counts as edited only while its text differs from the AI's; an edited-then-flagged claim is only flagged.
        verified_edited = [c["text"] != c["ai_text"] for c in claims if c["status"] == "verified"]
        return ReviewStats(
            total=len(claims),
            accepted_without_edit=verified_edited.count(False),
            edited=verified_edited.count(True),
            flagged=sum(1 for c in claims if c["status"] == "flagged"),
            review_minutes=minutes,
            questions=n_questions,
        )

    # --- Accounts -----------------------------------------------------------------------------

    def has_users(self) -> bool:
        with self._conn() as conn:
            return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def create_user(self, username: str, password: str, role: UserRole) -> User:
        with self._conn() as conn:
            return self._insert_user(conn, username, password, role)

    def _insert_user(self, conn: sqlite3.Connection, username: str, password: str, role: UserRole) -> User:
        username = _check_credentials(username, password)
        salt = secrets.token_bytes(16)
        try:
            conn.execute(
                "INSERT INTO users (username, role, salt, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (username, role, salt.hex(), _hash_password(password, salt), _now()),
            )
        except sqlite3.IntegrityError:
            raise ValueError("這個帳號已經有人使用") from None
        return User(username=username, role=role)

    def authenticate(self, username: str, password: str) -> User | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
        if row is None:
            return None
        if not hmac.compare_digest(_hash_password(password, bytes.fromhex(row["salt"])), row["password_hash"]):
            return None
        return User(username=row["username"], role=row["role"])

    def create_invite(self, created_by: str, role: UserRole = "newcomer") -> str:
        code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(8))
        with self._conn() as conn:
            conn.execute("INSERT INTO invites (code, role, created_by, created_at) VALUES (?, ?, ?, ?)",
                         (code, role, created_by, _now()))
        return code

    def open_invites(self) -> list[Invite]:
        with self._conn() as conn:
            rows = conn.execute("SELECT code, role, created_by, created_at FROM invites WHERE used_by IS NULL"
                                " ORDER BY rowid").fetchall()
        return [Invite(**dict(r)) for r in rows]

    def register_with_invite(self, code: str, username: str, password: str) -> User:
        """Create an account with the invite's role and use up the code, in one transaction."""
        code = code.strip().upper()
        with self._conn() as conn:
            invite = conn.execute("SELECT role FROM invites WHERE code = ? AND used_by IS NULL", (code,)).fetchone()
            if invite is None:
                raise ValueError("邀請碼無效或已經用過")
            user = self._insert_user(conn, username, password, invite["role"])
            conn.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE code = ? AND used_by IS NULL",
                         (user.username, _now(), code))
        return user

    # --- Login sessions (keep a user logged in across page reloads) ----------------------------

    def create_session(self, username: str, days: float = SESSION_DAYS) -> str:
        token = secrets.token_urlsafe(32)
        expires = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
        with self._conn() as conn:
            conn.execute("INSERT INTO sessions (token_hash, username, expires_at) VALUES (?, ?, ?)",
                         (_token_hash(token), username, expires))
        return token

    def user_for_session(self, token: str) -> User | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT u.username, u.role, s.expires_at FROM sessions s JOIN users u ON u.username = s.username"
                " WHERE s.token_hash = ?", (_token_hash(token),)).fetchone()
        if row is None or datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
            return None
        return User(username=row["username"], role=row["role"])

    def delete_session(self, token: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
