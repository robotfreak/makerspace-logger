"""SQLite database layer with WAL mode."""

import sqlite3
import os
import json
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any
from contextlib import contextmanager

from app.models import User, Machine, Session, UsageLog, Terminal, GuestCard, MachinePricing, GuestTransaction, Filament

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rfid_uid TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    email TEXT,
    telegram_chat_id TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS machines (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    location TEXT,
    api_host TEXT,
    api_key TEXT,
    api_type TEXT DEFAULT 'none',
    last_filament_id INTEGER,
    is_active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    machine_id TEXT NOT NULL,
    rfid_uid TEXT NOT NULL,
    scanned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP NOT NULL,
    authorized INTEGER DEFAULT 1,
    job_id INTEGER,
    job_started_at TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (machine_id) REFERENCES machines(id)
);

CREATE TABLE IF NOT EXISTS usage_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    user_id INTEGER,
    machine_id TEXT NOT NULL,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ended_at TIMESTAMP,
    status TEXT NOT NULL,
    duration_seconds INTEGER,
    metadata TEXT,
    FOREIGN KEY (session_id) REFERENCES sessions(id),
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (machine_id) REFERENCES machines(id)
);

CREATE TABLE IF NOT EXISTS terminals (
    id TEXT PRIMARY KEY,
    machine_id TEXT,
    status TEXT DEFAULT 'unprovisioned',
    last_seen TIMESTAMP,
    ip_address TEXT,
    FOREIGN KEY (machine_id) REFERENCES machines(id)
);

CREATE INDEX IF NOT EXISTS idx_sessions_rfid ON sessions(rfid_uid);
CREATE INDEX IF NOT EXISTS idx_sessions_machine_expires ON sessions(machine_id, expires_at);
CREATE INDEX IF NOT EXISTS idx_logs_status ON usage_logs(status);
CREATE INDEX IF NOT EXISTS idx_logs_machine ON usage_logs(machine_id);
CREATE INDEX IF NOT EXISTS idx_logs_started ON usage_logs(started_at);

-- Prepaid guest cards
CREATE TABLE IF NOT EXISTS guest_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rfid_uid TEXT UNIQUE NOT NULL,
    balance_euro REAL NOT NULL DEFAULT 0.00,
    name TEXT,
    note TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_guest_cards_rfid ON guest_cards(rfid_uid);

-- Machine pricing config
CREATE TABLE IF NOT EXISTS machine_pricing (
    machine_id TEXT PRIMARY KEY,
    pricing_mode TEXT DEFAULT 'flat_hourly',
    hourly_rate_euro REAL NOT NULL DEFAULT 0.00,
    material_rate_per_gram_euro REAL DEFAULT 0.00,
    sheet_rate_euro REAL DEFAULT 0.00,
    minimum_balance_euro REAL DEFAULT 0.00,
    currency TEXT DEFAULT 'EUR',
    FOREIGN KEY (machine_id) REFERENCES machines(id)
);

-- Guest transaction audit log
CREATE TABLE IF NOT EXISTS guest_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guest_card_id INTEGER NOT NULL,
    machine_id TEXT NOT NULL,
    usage_log_id INTEGER,
    type TEXT NOT NULL,
    amount_euro REAL NOT NULL,
    balance_after_euro REAL NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (guest_card_id) REFERENCES guest_cards(id),
    FOREIGN KEY (machine_id) REFERENCES machines(id),
    FOREIGN KEY (usage_log_id) REFERENCES usage_logs(id)
);

CREATE INDEX IF NOT EXISTS idx_transactions_card ON guest_transactions(guest_card_id);
CREATE INDEX IF NOT EXISTS idx_transactions_created ON guest_transactions(created_at);

-- Filament spools with NFC tags
CREATE TABLE IF NOT EXISTS filaments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tag_uid TEXT UNIQUE NOT NULL,
    brand TEXT,
    material TEXT NOT NULL DEFAULT 'PLA',
    color_name TEXT,
    color_hex TEXT,
    nozzle_temp_c INTEGER DEFAULT 210,
    bed_temp_c INTEGER DEFAULT 60,
    spool_weight_g INTEGER DEFAULT 1000,
    remaining_g REAL,
    diameter_mm REAL DEFAULT 1.75,
    notes TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_filaments_tag ON filaments(tag_uid);

-- Pending card pairings (registrations)
CREATE TABLE IF NOT EXISTS pairings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    terminal_id TEXT NOT NULL,
    detected_uid TEXT,
    detected_at TIMESTAMP,
    status TEXT DEFAULT 'waiting',  -- waiting | detected | completed | cancelled | expired
    assigned_user_id INTEGER,
    assigned_guest_card_id INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (terminal_id) REFERENCES terminals(id)
);
"""

class Database:
    def __init__(self, db_path: str = "data/makerspace.db"):
        self._db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or '.', exist_ok=True)
        self._init_schema()
    
    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self._db_path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()
    
    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            # Idempotent migrations for guest card support
            self._migrate_guest_card_columns(conn)
            self._migrate_pricing_columns(conn)
            self._migrate_filaments_columns(conn)
            self._migrate_spoolman_column(conn)
            self._migrate_terminal_columns(conn)
            conn.commit()

    def _migrate_terminal_columns(self, conn):
        """Add own token and hardware settings per terminal if not present."""
        cols = [row[1] for row in conn.execute("PRAGMA table_info(terminals)").fetchall()]
        for name in ("token_hash", "pending_hash", "settings"):
            if name not in cols:
                conn.execute(f"ALTER TABLE terminals ADD COLUMN {name} TEXT")

    def _migrate_guest_card_columns(self, conn):
        """Add guest_card_id, job_id, job_started_at to sessions, guest_card_id to usage_logs, user billing fields if not present."""
        cols_sessions = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "guest_card_id" not in cols_sessions:
            conn.execute("ALTER TABLE sessions ADD COLUMN guest_card_id INTEGER")
        if "job_id" not in cols_sessions:
            conn.execute("ALTER TABLE sessions ADD COLUMN job_id INTEGER")
        if "job_started_at" not in cols_sessions:
            conn.execute("ALTER TABLE sessions ADD COLUMN job_started_at TIMESTAMP")
        cols_logs = [row[1] for row in conn.execute("PRAGMA table_info(usage_logs)").fetchall()]
        if "guest_card_id" not in cols_logs:
            conn.execute("ALTER TABLE usage_logs ADD COLUMN guest_card_id INTEGER")
        cols_users = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "balance_euro" not in cols_users:
            conn.execute("ALTER TABLE users ADD COLUMN balance_euro REAL NOT NULL DEFAULT 0.00")
        if "credit_limit_euro" not in cols_users:
            conn.execute("ALTER TABLE users ADD COLUMN credit_limit_euro REAL NOT NULL DEFAULT 20.00")
        if "discount_percent" not in cols_users:
            conn.execute("ALTER TABLE users ADD COLUMN discount_percent REAL NOT NULL DEFAULT 25.0")
        if "billing_mode" not in cols_users:
            conn.execute("ALTER TABLE users ADD COLUMN billing_mode TEXT NOT NULL DEFAULT 'credit'")

    def _migrate_pricing_columns(self, conn):
        """Add sheet_rate_euro to machine_pricing and sheets_count to usage_logs if not present."""
        cols_pricing = [row[1] for row in conn.execute("PRAGMA table_info(machine_pricing)").fetchall()]
        if "sheet_rate_euro" not in cols_pricing:
            conn.execute("ALTER TABLE machine_pricing ADD COLUMN sheet_rate_euro REAL NOT NULL DEFAULT 0.00")
        cols_logs = [row[1] for row in conn.execute("PRAGMA table_info(usage_logs)").fetchall()]
        if "sheets_count" not in cols_logs:
            conn.execute("ALTER TABLE usage_logs ADD COLUMN sheets_count INTEGER")

    def _migrate_pricing_columns(self, conn):
        """Add sheet_rate_euro to machine_pricing and sheets_count to usage_logs if not present."""
        cols_pricing = [row[1] for row in conn.execute("PRAGMA table_info(machine_pricing)").fetchall()]
        if "sheet_rate_euro" not in cols_pricing:
            conn.execute("ALTER TABLE machine_pricing ADD COLUMN sheet_rate_euro REAL NOT NULL DEFAULT 0.00")
        cols_logs = [row[1] for row in conn.execute("PRAGMA table_info(usage_logs)").fetchall()]
        if "sheets_count" not in cols_logs:
            conn.execute("ALTER TABLE usage_logs ADD COLUMN sheets_count INTEGER")

    def _migrate_plotter_columns(self, conn):
        """DEPRECATED — merged into _migrate_pricing_columns."""
        pass

    def _migrate_filaments_columns(self, conn):
        """Add filament_id to sessions and usage_logs if not present."""
        cols_sessions = [row[1] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()]
        if "filament_id" not in cols_sessions:
            conn.execute("ALTER TABLE sessions ADD COLUMN filament_id INTEGER")
        cols_logs = [row[1] for row in conn.execute("PRAGMA table_info(usage_logs)").fetchall()]
        if "filament_id" not in cols_logs:
            conn.execute("ALTER TABLE usage_logs ADD COLUMN filament_id INTEGER")
    
    # ── Users ─────────────────────────────────────────────────────────
    
    def add_user(self, user: User) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO users (rfid_uid, name, email, telegram_chat_id, is_active) VALUES (?, ?, ?, ?, ?)",
                (user.rfid_uid.upper(), user.name, user.email, user.telegram_chat_id, int(user.is_active))
            )
            conn.commit()
            return cur.lastrowid
    
    def get_user_by_id(self, user_id: int) -> Optional[User]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None
    
    def get_user_by_rfid(self, rfid_uid: str) -> Optional[User]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE rfid_uid = ?", (rfid_uid.upper(),)).fetchone()
            return self._row_to_user(row) if row else None
    
    def list_users(self) -> List[User]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY name").fetchall()
            return [self._row_to_user(r) for r in rows]
    
    def update_user_status(self, user_id: int, is_active: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (int(is_active), user_id))
            conn.commit()
            return cur.rowcount > 0
    
    def update_user_balance(self, user_id: int, delta_euro: float,
                            description: Optional[str] = None) -> Optional[User]:
        """Apply delta to user balance. Returns updated user or None."""
        with self._connect() as conn:
            user = self.get_user_by_id(user_id)
            if not user:
                return None
            new_balance = round(user.balance_euro + delta_euro, 2)
            conn.execute(
                "UPDATE users SET balance_euro = ? WHERE id = ?",
                (new_balance, user_id)
            )
            conn.commit()
            return self.get_user_by_id(user_id)
    
    def update_user_billing(self, user_id: int, billing_mode: Optional[str] = None,
                            discount_percent: Optional[float] = None,
                            credit_limit_euro: Optional[float] = None) -> bool:
        with self._connect() as conn:
            updates = []
            params = []
            if billing_mode is not None:
                updates.append("billing_mode = ?")
                params.append(billing_mode)
            if discount_percent is not None:
                updates.append("discount_percent = ?")
                params.append(discount_percent)
            if credit_limit_euro is not None:
                updates.append("credit_limit_euro = ?")
                params.append(credit_limit_euro)
            if not updates:
                return False
            params.append(user_id)
            sql = f"UPDATE users SET {', '.join(updates)} WHERE id = ?"
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0
    
    def _row_to_user(self, row: sqlite3.Row) -> User:
        return User(
            id=row["id"],
            rfid_uid=row["rfid_uid"],
            name=row["name"],
            email=row["email"],
            telegram_chat_id=row["telegram_chat_id"],
            is_active=bool(row["is_active"]),
            created_at=row["created_at"],
            balance_euro=row["balance_euro"] if "balance_euro" in row.keys() else 0.00,
            credit_limit_euro=row["credit_limit_euro"] if "credit_limit_euro" in row.keys() else 20.00,
            discount_percent=row["discount_percent"] if "discount_percent" in row.keys() else 25.0,
            billing_mode=row["billing_mode"] if "billing_mode" in row.keys() else "credit"
        )
    
    # ── Machines ──────────────────────────────────────────────────────
    
    def add_machine(self, machine: Machine) -> bool:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO machines (id, name, type, location, api_host, api_key, api_type, is_active) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (machine.id, machine.name, machine.type, machine.location, machine.api_host, machine.api_key, machine.api_type, int(machine.is_active))
            )
            conn.commit()
            return True
    
    def get_machine(self, machine_id: str) -> Optional[Machine]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM machines WHERE id = ?", (machine_id,)).fetchone()
            return self._row_to_machine(row) if row else None
    
    def list_machines(self) -> List[Machine]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM machines ORDER BY name").fetchall()
            return [self._row_to_machine(r) for r in rows]
    
    def update_machine_status(self, machine_id: str, is_active: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE machines SET is_active = ? WHERE id = ?", (int(is_active), machine_id))
            conn.commit()
            return cur.rowcount > 0

    def update_machine_last_filament(self, machine_id: str, filament_id: Optional[int]) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE machines SET last_filament_id = ? WHERE id = ?",
                (filament_id, machine_id)
            )
            conn.commit()
            return cur.rowcount > 0
    
    def _row_to_machine(self, row: sqlite3.Row) -> Machine:
        return Machine(
            id=row["id"],
            name=row["name"],
            type=row["type"],
            location=row["location"],
            api_host=row["api_host"],
            api_key=row["api_key"],
            api_type=row["api_type"],
            last_filament_id=row["last_filament_id"],
            is_active=bool(row["is_active"])
        )
    
    # ── Sessions ────────────────────────────────────────────────────
    
    def create_session(self, user_id: int, machine_id: str, rfid_uid: str,
                       duration_seconds: int = 300, authorized: bool = True,
                       guest_card_id: Optional[int] = None,
                       filament_id: Optional[int] = None) -> int:
        now = datetime.now()
        expires = now + timedelta(seconds=duration_seconds)
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO sessions (user_id, machine_id, rfid_uid, scanned_at, expires_at, authorized, guest_card_id, filament_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, machine_id, rfid_uid.upper(), now, expires, int(authorized), guest_card_id, filament_id)
            )
            conn.commit()
            return cur.lastrowid
    
    def get_active_session(self, machine_id: str) -> Optional[Session]:
        now = datetime.now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE machine_id = ? AND authorized = 1 "
                "AND (expires_at > ? OR job_id IS NOT NULL) "
                "ORDER BY scanned_at DESC LIMIT 1",
                (machine_id, now)
            ).fetchone()
            return self._row_to_session(row) if row else None
    
    def extend_session_for_job(self, session_id: int, job_id: int,
                                duration_seconds: int = 3600) -> bool:
        """Extend session expiry while a job is running."""
        expires = datetime.now() + timedelta(seconds=duration_seconds)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE sessions SET job_id = ?, job_started_at = ?, expires_at = ? WHERE id = ?",
                (job_id, datetime.now(), expires, session_id)
            )
            conn.commit()
            return cur.rowcount > 0
    
    def end_session_job(self, session_id: int) -> bool:
        """Mark job as finished; return session to short expiry."""
        expires = datetime.now() + timedelta(seconds=300)
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE sessions SET job_id = NULL, job_started_at = NULL, expires_at = ? WHERE id = ?",
                (expires, session_id)
            )
            conn.commit()
            return cur.rowcount > 0
    
    def get_session_by_id(self, session_id: int) -> Optional[Session]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return self._row_to_session(row) if row else None
    
    def list_active_sessions(self, machine_id: str) -> List[Session]:
        now = datetime.now()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE machine_id = ? AND expires_at > ? ORDER BY scanned_at DESC",
                (machine_id, now)
            ).fetchall()
            return [self._row_to_session(r) for r in rows]
    
    def _row_to_session(self, row: sqlite3.Row) -> Session:
        return Session(
            id=row["id"],
            user_id=row["user_id"],
            machine_id=row["machine_id"],
            rfid_uid=row["rfid_uid"],
            scanned_at=row["scanned_at"],
            expires_at=row["expires_at"],
            authorized=bool(row["authorized"]),
            guest_card_id=row["guest_card_id"],
            job_id=row["job_id"],
            job_started_at=row["job_started_at"],
            filament_id=row["filament_id"] if "filament_id" in row.keys() else None
        )
    
    # ── Usage Logs ──────────────────────────────────────────────────
    
    def start_usage_log(self, machine_id: str, session_id: Optional[int] = None,
                        user_id: Optional[int] = None, status: str = "running",
                        guest_card_id: Optional[int] = None,
                        filament_id: Optional[int] = None) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO usage_logs (session_id, user_id, machine_id, started_at, status, guest_card_id, filament_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, user_id, machine_id, datetime.now(), status, guest_card_id, filament_id)
            )
            conn.commit()
            return cur.lastrowid
    
    def get_usage_log_by_id(self, log_id: int) -> Optional[UsageLog]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM usage_logs WHERE id = ?", (log_id,)).fetchone()
            return self._row_to_log(row) if row else None
    
    def end_usage_log(self, log_id: int, status: str, duration_seconds: int,
                      metadata: Optional[Dict[str, Any]] = None,
                      sheets_count: Optional[int] = None):
        with self._connect() as conn:
            meta_json = json.dumps(metadata) if metadata else None
            conn.execute(
                "UPDATE usage_logs SET status = ?, ended_at = ?, duration_seconds = ?, metadata = ?, sheets_count = ? WHERE id = ?",
                (status, datetime.now(), duration_seconds, meta_json, sheets_count, log_id)
            )
            conn.commit()
    
    def get_running_log(self, machine_id: str) -> Optional[UsageLog]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM usage_logs WHERE machine_id = ? AND status = 'running' ORDER BY started_at DESC LIMIT 1",
                (machine_id,)
            ).fetchone()
            return self._row_to_log(row) if row else None
    
    def list_running_logs(self) -> List[UsageLog]:
        """Return all usage logs with status 'running'."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM usage_logs WHERE status = 'running' ORDER BY started_at DESC"
            ).fetchall()
            return [self._row_to_log(r) for r in rows]
    
    def list_recent_logs(self, limit: int = 50, machine_id: Optional[str] = None) -> List[UsageLog]:
        with self._connect() as conn:
            if machine_id:
                rows = conn.execute(
                    "SELECT * FROM usage_logs WHERE machine_id = ? ORDER BY started_at DESC LIMIT ?",
                    (machine_id, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM usage_logs ORDER BY started_at DESC LIMIT ?",
                    (limit,)
                ).fetchall()
            return [self._row_to_log(r) for r in rows]
    
    def _row_to_log(self, row: sqlite3.Row) -> UsageLog:
        meta = None
        if row["metadata"]:
            try:
                meta = json.loads(row["metadata"])
            except json.JSONDecodeError:
                pass
        return UsageLog(
            id=row["id"],
            session_id=row["session_id"],
            user_id=row["user_id"],
            machine_id=row["machine_id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            status=row["status"],
            duration_seconds=row["duration_seconds"],
            metadata=meta,
            guest_card_id=row["guest_card_id"],
            sheets_count=row["sheets_count"] if "sheets_count" in row.keys() else None,
            filament_id=row["filament_id"] if "filament_id" in row.keys() else None
        )
    
    # ── Terminals ────────────────────────────────────────────────────
    
    def register_terminal(self, terminal_id: str, ip_address: Optional[str] = None) -> bool:
        now = datetime.now()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO terminals (id, status, last_seen, ip_address) VALUES (?, 'unprovisioned', ?, ?)",
                (terminal_id, now, ip_address)
            )
            conn.execute(
                "UPDATE terminals SET last_seen = ?, ip_address = ? WHERE id = ?",
                (now, ip_address, terminal_id)
            )
            conn.commit()
            return True
    
    def provision_terminal(self, terminal_id: str, machine_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE terminals SET machine_id = ?, "
                "status = CASE status WHEN 'blocked' THEN 'blocked' ELSE 'active' END WHERE id = ?",
                (machine_id, terminal_id)
            )
            conn.commit()
            return cur.rowcount > 0
    
    def _update_terminal(self, sql: str, params: tuple) -> bool:
        with self._connect() as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0

    def touch_terminal(self, terminal_id: str, ip_address: Optional[str] = None) -> bool:
        return self._update_terminal("UPDATE terminals SET last_seen = ?, ip_address = ? WHERE id = ?",
                                     (datetime.now(), ip_address, terminal_id))

    def request_terminal_token(self, terminal_id: str, token_hash: str) -> bool:
        """Remember a new token until it is approved. An approved token stays valid."""
        return self._update_terminal(
            "UPDATE terminals SET pending_hash = ? WHERE id = ? AND token_hash IS NOT ?",
            (token_hash, terminal_id, token_hash))

    def approve_terminal_token(self, terminal_id: str, token_hash: str) -> bool:
        return self._update_terminal(
            "UPDATE terminals SET token_hash = pending_hash, pending_hash = NULL WHERE id = ? AND pending_hash = ?",
            (terminal_id, token_hash))

    def set_terminal_blocked(self, terminal_id: str, blocked: bool) -> bool:
        return self._update_terminal(
            "UPDATE terminals SET status = CASE WHEN ? THEN 'blocked' "
            "WHEN machine_id IS NULL THEN 'unprovisioned' ELSE 'active' END WHERE id = ?",
            (int(blocked), terminal_id))

    def set_terminal_settings(self, terminal_id: str, settings: Dict[str, Any]) -> bool:
        return self._update_terminal("UPDATE terminals SET settings = ? WHERE id = ?",
                                     (json.dumps(settings), terminal_id))

    def delete_terminal(self, terminal_id: str) -> bool:
        return self._update_terminal("DELETE FROM terminals WHERE id = ?", (terminal_id,))

    def count_new_terminals(self) -> int:
        """Terminals nobody has approved or assigned yet."""
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM terminals WHERE token_hash IS NULL "
                                "AND machine_id IS NULL").fetchone()[0]

    def get_terminal(self, terminal_id: str) -> Optional[Terminal]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM terminals WHERE id = ?", (terminal_id,)).fetchone()
            return self._row_to_terminal(row) if row else None
    
    def list_terminals(self) -> List[Terminal]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM terminals ORDER BY last_seen DESC").fetchall()
            return [self._row_to_terminal(r) for r in rows]

    # ── Card Pairings ─────────────────────────────────────────────

    def create_pairing(self, terminal_id: str) -> int:
        """Create a new pairing request. Returns pairing id."""
        now = datetime.now()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO pairings (terminal_id, status, created_at) VALUES (?, 'waiting', ?)",
                (terminal_id, now)
            )
            conn.commit()
            return cur.lastrowid

    def get_active_pairing(self, terminal_id: str) -> Optional[dict]:
        """Return the most recent active (waiting|detected) pairing for a terminal."""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM pairings
                   WHERE terminal_id = ? AND status IN ('waiting','detected')
                   ORDER BY created_at DESC LIMIT 1""",
                (terminal_id,)
            ).fetchone()
            if row:
                return dict(row)
            return None

    def record_detected_card(self, pairing_id: int, uid: str) -> bool:
        """Record that a card was detected during pairing."""
        now = datetime.now()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE pairings SET detected_uid = ?, detected_at = ?, status = 'detected' WHERE id = ? AND status = 'waiting'",
                (uid, now, pairing_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def complete_pairing_user(self, pairing_id: int, user_id: int) -> Optional[str]:
        """Assign detected card to a user. Returns the rfid_uid or None."""
        with self._connect() as conn:
            row = conn.execute("SELECT detected_uid FROM pairings WHERE id = ?", (pairing_id,)).fetchone()
            if not row or not row["detected_uid"]:
                return None
            rfid_uid = row["detected_uid"]
            # Update user
            conn.execute("UPDATE users SET rfid_uid = ? WHERE id = ?", (rfid_uid, user_id))
            # Mark pairing completed
            conn.execute("UPDATE pairings SET status = 'completed', assigned_user_id = ? WHERE id = ?", (user_id, pairing_id))
            conn.commit()
            return rfid_uid

    def complete_pairing_guest(self, pairing_id: int, name: str, balance_euro: float = 0.0) -> Optional[str]:
        """Assign detected card to a new guest card. Returns the rfid_uid or None."""
        with self._connect() as conn:
            row = conn.execute("SELECT detected_uid FROM pairings WHERE id = ?", (pairing_id,)).fetchone()
            if not row or not row["detected_uid"]:
                return None
            rfid_uid = row["detected_uid"]
            # Create guest card
            cur = conn.execute(
                "INSERT INTO guest_cards (rfid_uid, name, balance_euro, is_active) VALUES (?, ?, ?, 1)",
                (rfid_uid, name, balance_euro)
            )
            guest_card_id = cur.lastrowid
            # Mark pairing completed
            conn.execute("UPDATE pairings SET status = 'completed', assigned_guest_card_id = ? WHERE id = ?", (guest_card_id, pairing_id))
            conn.commit()
            return rfid_uid

    def cancel_pairing(self, pairing_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE pairings SET status = 'cancelled' WHERE id = ?", (pairing_id,))
            conn.commit()
            return cur.rowcount > 0

    def _row_to_terminal(self, row: sqlite3.Row) -> Terminal:
        return Terminal(
            id=row["id"],
            machine_id=row["machine_id"],
            status=row["status"],
            last_seen=row["last_seen"],
            ip_address=row["ip_address"],
            token_hash=row["token_hash"],
            pending_hash=row["pending_hash"],
            settings=json.loads(row["settings"] or "{}")
        )
    
    # ── Guest Cards ─────────────────────────────────────────────────
    
    def add_guest_card(self, card: GuestCard) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO guest_cards (rfid_uid, balance_euro, name, note, is_active) VALUES (?, ?, ?, ?, ?)",
                (card.rfid_uid.upper(), card.balance_euro, card.name, card.note, int(card.is_active))
            )
            conn.commit()
            return cur.lastrowid
    
    def get_guest_card_by_id(self, card_id: int) -> Optional[GuestCard]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM guest_cards WHERE id = ?", (card_id,)).fetchone()
            return self._row_to_guest_card(row) if row else None
    
    def get_guest_card_by_rfid(self, rfid_uid: str) -> Optional[GuestCard]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM guest_cards WHERE rfid_uid = ?", (rfid_uid.upper(),)).fetchone()
            return self._row_to_guest_card(row) if row else None
    
    def list_guest_cards(self) -> List[GuestCard]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM guest_cards ORDER BY created_at DESC").fetchall()
            return [self._row_to_guest_card(r) for r in rows]
    
    def update_guest_card_balance(self, card_id: int, delta_euro: float,
                                   machine_id: str = "", usage_log_id: Optional[int] = None,
                                   tx_type: str = "debit", description: str = "") -> Optional[GuestCard]:
        """Atomically adjust balance and record transaction. Returns updated card or None if insufficient."""
        with self._connect() as conn:
            # Lock the row
            row = conn.execute(
                "SELECT * FROM guest_cards WHERE id = ?",
                (card_id,)
            ).fetchone()
            if not row:
                return None
            
            current_balance = row["balance_euro"]
            new_balance = current_balance + delta_euro
            
            # For debits, ensure balance doesn't go below 0 (but allow admin credit ops to go negative if needed)
            if tx_type == "debit" and new_balance < 0:
                return None  # Insufficient funds
            
            # Update balance
            conn.execute(
                "UPDATE guest_cards SET balance_euro = ? WHERE id = ?",
                (new_balance, card_id)
            )
            
            # Record transaction
            conn.execute(
                "INSERT INTO guest_transactions (guest_card_id, machine_id, usage_log_id, type, amount_euro, balance_after_euro, description) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (card_id, machine_id, usage_log_id, tx_type, abs(delta_euro), new_balance, description)
            )
            conn.commit()
            return self.get_guest_card_by_id(card_id)
    
    def update_guest_card_status(self, card_id: int, is_active: bool) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE guest_cards SET is_active = ? WHERE id = ?", (int(is_active), card_id))
            conn.commit()
            return cur.rowcount > 0
    
    def _row_to_guest_card(self, row: sqlite3.Row) -> GuestCard:
        return GuestCard(
            id=row["id"],
            rfid_uid=row["rfid_uid"],
            balance_euro=row["balance_euro"],
            name=row["name"],
            note=row["note"],
            is_active=bool(row["is_active"]),
            created_at=row["created_at"]
        )
    
    # ── Machine Pricing ───────────────────────────────────────────────
    
    def set_machine_pricing(self, pricing: MachinePricing) -> bool:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO machine_pricing (machine_id, pricing_mode, hourly_rate_euro, material_rate_per_gram_euro, sheet_rate_euro, minimum_balance_euro, currency) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (pricing.machine_id, pricing.pricing_mode, pricing.hourly_rate_euro,
                 pricing.material_rate_per_gram_euro, pricing.sheet_rate_euro, pricing.minimum_balance_euro, pricing.currency)
            )
            conn.commit()
            return True
    
    def get_machine_pricing(self, machine_id: str) -> Optional[MachinePricing]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM machine_pricing WHERE machine_id = ?", (machine_id,)).fetchone()
            return self._row_to_machine_pricing(row) if row else None
    
    def list_machine_pricing(self) -> List[MachinePricing]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM machine_pricing ORDER BY machine_id").fetchall()
            return [self._row_to_machine_pricing(r) for r in rows]
    
    def delete_machine_pricing(self, machine_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM machine_pricing WHERE machine_id = ?", (machine_id,))
            conn.commit()
            return cur.rowcount > 0
    
    def _row_to_machine_pricing(self, row: sqlite3.Row) -> MachinePricing:
        return MachinePricing(
            machine_id=row["machine_id"],
            pricing_mode=row["pricing_mode"],
            hourly_rate_euro=row["hourly_rate_euro"],
            material_rate_per_gram_euro=row["material_rate_per_gram_euro"],
            sheet_rate_euro=row["sheet_rate_euro"] if "sheet_rate_euro" in row.keys() else 0.0,
            minimum_balance_euro=row["minimum_balance_euro"],
            currency=row["currency"]
        )
    
    # ── Guest Transactions ────────────────────────────────────────────
    
    def list_guest_transactions(self, card_id: Optional[int] = None, limit: int = 50) -> List[GuestTransaction]:
        with self._connect() as conn:
            if card_id:
                rows = conn.execute(
                    "SELECT * FROM guest_transactions WHERE guest_card_id = ? ORDER BY created_at DESC LIMIT ?",
                    (card_id, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM guest_transactions ORDER BY created_at DESC LIMIT ?",
                    (limit,)
                ).fetchall()
            return [self._row_to_guest_transaction(r) for r in rows]
    
    def _row_to_guest_transaction(self, row: sqlite3.Row) -> GuestTransaction:
        return GuestTransaction(
            id=row["id"],
            guest_card_id=row["guest_card_id"],
            machine_id=row["machine_id"],
            usage_log_id=row["usage_log_id"],
            type=row["type"],
            amount_euro=row["amount_euro"],
            balance_after_euro=row["balance_after_euro"],
            description=row["description"],
            created_at=row["created_at"]
        )

    # ── Filaments ─────────────────────────────────────────────────────

    def add_filament(self, filament: Filament) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO filaments (tag_uid, brand, material, color_name, color_hex,
                    nozzle_temp_c, bed_temp_c, spool_weight_g, remaining_g, diameter_mm, notes, is_active)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (filament.tag_uid.upper(), filament.brand, filament.material,
                 filament.color_name, filament.color_hex, filament.nozzle_temp_c,
                 filament.bed_temp_c, filament.spool_weight_g, filament.remaining_g,
                 filament.diameter_mm, filament.notes, int(filament.is_active))
            )
            conn.commit()
            return cur.lastrowid

    def get_filament_by_id(self, filament_id: int) -> Optional[Filament]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM filaments WHERE id = ?", (filament_id,)).fetchone()
            return self._row_to_filament(row) if row else None

    def get_filament_by_tag_uid(self, tag_uid: str) -> Optional[Filament]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM filaments WHERE tag_uid = ? AND is_active = 1", (tag_uid.upper(),)).fetchone()
            return self._row_to_filament(row) if row else None

    def list_filaments(self) -> List[Filament]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM filaments ORDER BY material, color_name").fetchall()
            return [self._row_to_filament(r) for r in rows]

    def update_filament(self, filament_id: int, **kwargs) -> bool:
        allowed = {"brand", "material", "color_name", "color_hex", "nozzle_temp_c",
                   "bed_temp_c", "spool_weight_g", "remaining_g", "diameter_mm", "notes", "is_active"}
        updates = []
        params = []
        for key, value in kwargs.items():
            if key not in allowed:
                continue
            updates.append(f"{key} = ?")
            if key == "is_active":
                params.append(int(value))
            else:
                params.append(value)
        if not updates:
            return False
        params.append(filament_id)
        with self._connect() as conn:
            sql = f"UPDATE filaments SET {', '.join(updates)} WHERE id = ?"
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0

    def update_filament_remaining(self, filament_id: int, delta_g: float) -> bool:
        """Subtract used grams from remaining. Delta should be negative for usage."""
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE filaments SET remaining_g = COALESCE(remaining_g, spool_weight_g) + ? WHERE id = ?",
                (delta_g, filament_id)
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_filament(self, filament_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("UPDATE filaments SET is_active = 0 WHERE id = ?", (filament_id,))
            conn.commit()
            return cur.rowcount > 0

    def _migrate_spoolman_column(self, conn):
        """Add spoolman_spool_id to filaments if not present."""
        cols = [row[1] for row in conn.execute("PRAGMA table_info(filaments)").fetchall()]
        if "spoolman_spool_id" not in cols:
            conn.execute("ALTER TABLE filaments ADD COLUMN spoolman_spool_id INTEGER")

    def _row_to_filament(self, row: sqlite3.Row) -> Filament:
        # created_at may be ISO format with 'T' or plain text; parse safely
        created_at_raw = row["created_at"]
        if isinstance(created_at_raw, str) and 'T' in created_at_raw:
            created_at_raw = created_at_raw.replace('T', ' ')
            if '.' in created_at_raw:
                created_at_raw = created_at_raw.split('.')[0]
        created_at = None
        if isinstance(created_at_raw, str):
            try:
                created_at = datetime.fromisoformat(created_at_raw.replace(' ', 'T'))
            except ValueError:
                created_at = None
        return Filament(
            id=row["id"],
            tag_uid=row["tag_uid"],
            brand=row["brand"],
            material=row["material"],
            color_name=row["color_name"],
            color_hex=row["color_hex"],
            nozzle_temp_c=row["nozzle_temp_c"],
            bed_temp_c=row["bed_temp_c"],
            spool_weight_g=row["spool_weight_g"],
            remaining_g=row["remaining_g"],
            diameter_mm=row["diameter_mm"],
            notes=row["notes"],
            is_active=bool(row["is_active"]),
            created_at=created_at,
            spoolman_spool_id=row["spoolman_spool_id"] if "spoolman_spool_id" in row.keys() else None
        )
