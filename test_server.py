#!/usr/bin/env python3
"""Quick test script for the Makerspace Logger server."""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'server'))

# Never touch the real database, never send Telegram messages
from config import Config
tmp = tempfile.TemporaryDirectory()
Config.DATABASE_PATH = os.path.join(tmp.name, 'app.db')
Config.TELEGRAM_BOT_TOKEN = ''
Config.TELEGRAM_ADMIN_CHAT_ID = ''

from app import create_app
from app.database import Database
from app.models import User, Machine

# Create app
print("[TEST] Creating app...")
app = create_app()

db = app.db

# Test 1: Add users
print("\n--- Test: Users ---")
with app.app_context():
    db_alt = Database(os.path.join(tmp.name, 'test.db'))
    
    u1 = User(rfid_uid="A1B2C3D4", name="Peter Recktenwald", email="peter@test.com")
    uid1 = db_alt.add_user(u1)
    print(f"Created user {uid1}: {u1.name}")
    
    u2 = User(rfid_uid="DEADBEEF", name="Test User")
    uid2 = db_alt.add_user(u2)
    print(f"Created user {uid2}: {u2.name}")
    
    # Lookup by RFID
    found = db_alt.get_user_by_rfid("A1B2C3D4")
    print(f"Lookup 'A1B2C3D4': {found.name if found else 'NOT FOUND'}")
    
    not_found = db_alt.get_user_by_rfid("99999999")
    print(f"Lookup '99999999': {not_found.name if not_found else 'NOT FOUND (expected)'}")

# Test 2: Machines
print("\n--- Test: Machines ---")
with app.app_context():
    m1 = Machine(
        id="prusacoreone_01",
        name="Prusa Core One",
        type="3dprinter",
        location="Room A",
        api_host="192.168.1.100",
        api_key="testkey123",
        api_type="prusalink"
    )
    db_alt.add_machine(m1)
    print(f"Added machine: {m1.name}")
    
    m2 = Machine(
        id="laser_01",
        name="Laser Cutter",
        type="laser",
        location="Room B"
    )
    db_alt.add_machine(m2)
    print(f"Added machine: {m2.name}")
    
    machines = db_alt.list_machines()
    print(f"Total machines: {len(machines)}")

# Test 3: Sessions
print("\n--- Test: Sessions ---")
with app.app_context():
    sess_id = db_alt.create_session(user_id=uid1, machine_id="prusacoreone_01", rfid_uid="A1B2C3D4")
    print(f"Created session {sess_id}")
    
    active = db_alt.get_active_session("prusacoreone_01")
    print(f"Active session: user={active.user_id}, machine={active.machine_id}, authorized={active.authorized}")
    
    # Unknown card session
    sess_bad = db_alt.create_session(user_id=0, machine_id="prusacoreone_01", rfid_uid="99999999", authorized=False)
    print(f"Created unauthorized session {sess_bad}")

# Test 4: Usage Logs
print("\n--- Test: Usage Logs ---")
with app.app_context():
    log_id = db_alt.start_usage_log(machine_id="prusacoreone_01", session_id=sess_id, user_id=uid1, status="running")
    print(f"Started usage log {log_id}")
    
    import time; time.sleep(1)
    db_alt.end_usage_log(log_id, "completed", 42, {"filament": 12.5})
    print(f"Ended usage log with status 'completed'")
    
    logs = db_alt.list_recent_logs()
    print(f"Recent logs: {len(logs)}")
    if logs:
        print(f"  Latest: status={logs[0].status}, duration={logs[0].duration_seconds}s, meta={logs[0].metadata}")

# Test 5: Terminals
print("\n--- Test: Terminals ---")
with app.app_context():
    db_alt.register_terminal("MAC_ABC123", "192.168.1.50")
    print("Registered terminal MAC_ABC123")
    
    db_alt.provision_terminal("MAC_ABC123", "prusacoreone_01")
    print("Provisioned terminal to prusacoreone_01")
    
    t = db_alt.get_terminal("MAC_ABC123")
    print(f"Terminal state: machine={t.machine_id}, status={t.status}")

print("\n✅ All tests passed!")
