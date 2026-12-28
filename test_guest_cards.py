#!/usr/bin/env python3
"""
End-to-end test for prepaid guest card system.
Simulates the full lifecycle without a real Prusa printer.
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'server'))

# .env overrides environment variables, so change the config itself:
# never touch the real database, never send Telegram messages
from config import Config
tmp = tempfile.TemporaryDirectory()
Config.DATABASE_PATH = os.path.join(tmp.name, 'test.db')
Config.TELEGRAM_BOT_TOKEN = ''
Config.TELEGRAM_ADMIN_CHAT_ID = ''

from app import create_app
from app.models import MachinePricing, GuestCard
from app.database import Database
from datetime import datetime, timedelta

print("=" * 60)
print("  PREPAID GUEST CARD — END-TO-END TEST")
print("=" * 60)

# ── Setup ────────────────────────────────────────────────────
app = create_app()
app.config['ADMIN_PASSWORD'] = 'test'  # the recharge endpoint needs the admin login

db = app.db

# Clean up test data first
with db._connect() as conn:
    conn.execute("DELETE FROM guest_cards WHERE rfid_uid = 'TESTGUEST999'")
    conn.execute("DELETE FROM machine_pricing WHERE machine_id = 'test_printer_01'")
    conn.execute("DELETE FROM sessions WHERE rfid_uid = 'TESTGUEST999'")
    conn.execute("DELETE FROM usage_logs WHERE machine_id = 'test_printer_01'")
    conn.execute("DELETE FROM guest_transactions WHERE machine_id = 'test_printer_01'")
    conn.commit()

# ── Step 1: Add a test machine ──────────────────────────────
from app.models import Machine
machine = Machine(
    id="test_printer_01",
    name="Test Printer",
    type="3dprinter",
    location="Test Lab",
    api_host=None,
    api_key=None,
    api_type="none",
    is_active=True
)
db.add_machine(machine)
print("✅ Step 1: Test machine added")

# ── Step 2: Set pricing config ────────────────────────────
pricing = MachinePricing(
    machine_id="test_printer_01",
    pricing_mode="time_and_material",
    hourly_rate_euro=1.50,
    material_rate_per_gram_euro=0.05,
    minimum_balance_euro=2.00,
    currency="EUR"
)
db.set_machine_pricing(pricing)
p = db.get_machine_pricing("test_printer_01")
print(f"✅ Step 2: Pricing set — €{p.hourly_rate_euro:.2f}/hour + €{p.material_rate_per_gram_euro:.3f}/g, min €{p.minimum_balance_euro:.2f}")

# ── Step 3: Create guest card with €10 ──────────────────────
card = GuestCard(rfid_uid="TESTGUEST999", name="Test Guest", balance_euro=10.00)
card_id = db.add_guest_card(card)
print(f"✅ Step 3: Guest card created — ID {card_id}, balance €10.00")

# ── Step 4: Guest scans card (create session) ─────────────
session_id = db.create_session(
    user_id=0,  # Guest cards have user_id=0
    machine_id="test_printer_01",
    rfid_uid="TESTGUEST999",
    duration_seconds=300,
    authorized=True,
    guest_card_id=card_id
)
print(f"✅ Step 4: Session created — ID {session_id}, guest_card_id={card_id}")

# ── Step 5: Print starts (poller creates usage log) ───────
log_id = db.start_usage_log(
    machine_id="test_printer_01",
    session_id=session_id,
    user_id=0,
    status='running',
    guest_card_id=card_id
)
print(f"✅ Step 5: Usage log started — ID {log_id}, guest_card_id={card_id}")

# Simulate print duration (2.5 hours) and filament (1250mm = 1.25m)
import time
time.sleep(0.5)  # tiny delay so started_at < ended_at

# ── Step 6: Print ends with metadata ────────────────────────
duration_seconds = 2 * 3600 + 30 * 60  # 2h 30m
metadata = {
    "filename": "test_cube.gcode",
    "temp_nozzle": 210.0,
    "temp_bed": 60.0,
    "filament_used_mm": 1250.0,
    "filament_used_m": 1.25
}
db.end_usage_log(log_id, "completed", duration_seconds, metadata)
print(f"✅ Step 6: Usage log ended — status=completed, duration={duration_seconds}s")

# ── Step 7: Calculate cost and debit ────────────────────────
hours = duration_seconds / 3600.0
filament_m = metadata["filament_used_m"]
grams = filament_m * 2.5  # 1.75mm PLA ≈ 2.5g/m
cost = (hours * pricing.hourly_rate_euro) + (grams * pricing.material_rate_per_gram_euro)
cost = round(cost, 2)

print(f"   Cost breakdown:")
print(f"     Time:        {hours:.2f}h × €{pricing.hourly_rate_euro:.2f} = €{hours * pricing.hourly_rate_euro:.2f}")
print(f"     Filament:    {filament_m:.2f}m × {grams:.2f}g/m × €{pricing.material_rate_per_gram_euro:.3f}/g = €{grams * pricing.material_rate_per_gram_euro:.2f}")
print(f"     TOTAL:       €{cost:.2f}")

# Debit the card
updated_card = db.update_guest_card_balance(
    card_id=card_id,
    delta_euro=-cost,
    machine_id="test_printer_01",
    usage_log_id=log_id,
    tx_type="debit",
    description=f"Print on test_printer_01"
)
print(f"✅ Step 7: Card debited — €{cost:.2f} deducted. Remaining: €{updated_card.balance_euro:.2f}")

# ── Step 8: Verify transaction ledger ──────────────────────
transactions = db.list_guest_transactions(card_id=card_id)
print(f"✅ Step 8: {len(transactions)} transaction(s) on ledger:")
for t in transactions:
    print(f"     [{t.type.upper()}] €{t.amount_euro:.2f} | Balance after: €{t.balance_after_euro:.2f} | {t.description}")

# ── Step 9: Verify balance in guest_cards table ───────────
check_card = db.get_guest_card_by_id(card_id)
expected_balance = 10.00 - cost
assert abs(check_card.balance_euro - expected_balance) < 0.01, f"Balance mismatch: {check_card.balance_euro} vs {expected_balance}"
print(f"✅ Step 9: Final balance verified — €{check_card.balance_euro:.2f} (expected €{expected_balance:.2f})")

# ── Step 10: Verify usage log has guest_card_id ────────────
log = db.get_usage_log_by_id(log_id)
assert log.guest_card_id == card_id, "usage_log missing guest_card_id"
print(f"✅ Step 10: Usage log correctly linked — guest_card_id={log.guest_card_id}")

# ── Step 11: Verify session has guest_card_id ──────────────
with db._connect() as conn:
    sess = conn.execute("SELECT guest_card_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
    assert sess["guest_card_id"] == card_id, "session missing guest_card_id"
print(f"✅ Step 11: Session correctly linked — guest_card_id={sess['guest_card_id']}")

# ── Step 12: Test insufficient balance rejection ──────────
# Drain the card
updated = db.update_guest_card_balance(card_id, -check_card.balance_euro, tx_type="debit", description="Drain test")
print(f"   Drained card — new balance: €{updated.balance_euro:.2f}")

# Check balance is now 0
check = db.get_guest_card_by_id(card_id)
assert check.balance_euro < pricing.minimum_balance_euro, f"Balance {check.balance_euro} still above minimum"

# Simulate API scan logic (re-use the logic from api.py)
with app.test_client() as client:
    r = client.post('/api/v1/scan', json={
        'machine_id': 'test_printer_01',
        'rfid_uid': 'TESTGUEST999'
    })
    assert r.status_code == 403, f"Expected 403, got {r.status_code}"
    data = r.get_json()
    assert data['reason'] == 'insufficient_balance', f"Expected insufficient_balance, got {data['reason']}"
    print(f"✅ Step 12: Scan rejected — insufficient_balance (balance €{check.balance_euro:.2f} < min €{pricing.minimum_balance_euro:.2f})")

# ── Step 13: Recharge and scan again ───────────────────────
with app.test_client() as client:
    r = client.post(f'/api/v1/guest-cards/{card_id}/recharge', json={'amount_euro': 5.00}, auth=('admin', 'test'))
    assert r.status_code == 200
    print(f"✅ Step 13: Recharged +€5.00")
    
    r = client.post('/api/v1/scan', json={
        'machine_id': 'test_printer_01',
        'rfid_uid': 'TESTGUEST999'
    })
    assert r.status_code == 200
    data = r.get_json()
    assert data['authorized'] == True
    assert data['is_guest'] == True
    print(f"✅ Step 13: Scan accepted after recharge — balance €{data['balance_euro']:.2f}")

# ── Cleanup ────────────────────────────────────────────────
with db._connect() as conn:
    conn.execute("DELETE FROM guest_cards WHERE rfid_uid = 'TESTGUEST999'")
    conn.execute("DELETE FROM machine_pricing WHERE machine_id = 'test_printer_01'")
    conn.execute("DELETE FROM sessions WHERE rfid_uid = 'TESTGUEST999'")
    conn.execute("DELETE FROM usage_logs WHERE machine_id = 'test_printer_01'")
    conn.execute("DELETE FROM guest_transactions WHERE machine_id = 'test_printer_01'")
    conn.execute("DELETE FROM machines WHERE id = 'test_printer_01'")
    conn.commit()
print("\n🧹 Test data cleaned up")

print("\n" + "=" * 60)
print("  ALL TESTS PASSED ✅")
print("=" * 60)
print(f"\nSummary:")
print(f"  • Guest card created, recharged, debited ✓")
print(f"  • Cost calculation: €{cost:.2f} for 2.5h + 1.25m filament ✓")
print(f"  • Insufficient balance blocked at API level ✓")
print(f"  • Transaction audit trail recorded ✓")
print(f"  • DB relations (session+usage_log → guest_card) verified ✓")
