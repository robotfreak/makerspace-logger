"""REST API endpoints for ESP32 terminals and dashboard."""

import re

from flask import Blueprint, request, jsonify, current_app, g
from datetime import datetime, timedelta
from app.models import User, GuestCard, MachinePricing, Filament
from app import spoolman_client, terminal_settings

api_bp = Blueprint('api', __name__)

# In-memory store for filament-discovery by terminal id
# { terminal_id: {"uid": uid, "detected_at": datetime, "scanned": False} }
_filament_discovery: dict = {}

# Latest raw sensor values by terminal id, shown in the dashboard for calibration
terminal_readings: dict = {}

# Registering needs no approval, so limit how many unapproved terminals can pile up
MAX_NEW_TERMINALS = 50

@api_bp.route('/scan', methods=['POST'])
def scan():
    """ESP32 calls this when a card is scanned. Tries member (users) first, then guest cards."""
    data = request.get_json() or {}
    machine_id = data.get('machine_id')
    rfid_uid = data.get('rfid_uid', '').upper().strip()
    
    if not machine_id or not rfid_uid:
        return jsonify({"authorized": False, "reason": "missing_fields"}), 400
    
    db = current_app.db
    
    # Check machine exists and pricing
    machine = db.get_machine(machine_id)
    if not machine:
        return jsonify({"authorized": False, "reason": "unknown_machine"}), 404
    
    if not machine.is_active:
        return jsonify({"authorized": False, "reason": "machine_inactive"}), 403
    
    # ── Step 1: Check registered member first ──────────────────────────────────
    user = db.get_user_by_rfid(rfid_uid)
    if user:
        if not user.is_active:
            db.create_session(user_id=user.id, machine_id=machine_id, rfid_uid=rfid_uid,
                             duration_seconds=5, authorized=False)
            current_app.telegram.notify(
                f"🚫 *Inactive user attempt* on *{machine.name}*\n"
                f"User: {user.name} (`{rfid_uid}`)"
            )
            return jsonify({"authorized": False, "reason": "inactive_user"}), 403
        
        # Member OK – auto-assign last filament for 3D printers
        last_filament = None
        if machine.type == "3dprinter" and machine.last_filament_id:
            last_filament = db.get_filament_by_id(machine.last_filament_id)

        expires = datetime.now() + timedelta(seconds=300)
        session_id = db.create_session(
            user_id=user.id, machine_id=machine_id, rfid_uid=rfid_uid,
            duration_seconds=300, authorized=True,
            filament_id=last_filament.id if last_filament else None
        )
        current_app.telegram.notify(
            f"✅ *Session started* on *{machine.name}*\n"
            f"User: {user.name}\nValid for 5 minutes."
        )
        # Check if job is already running (poller may have detected it)
        running_log = db.get_running_log(machine_id)
        resp = {
            "authorized": True,
            "user_name": user.name,
            "expires_at": expires.isoformat(),
            "is_guest": False,
            "job_running": running_log is not None,
            "balance_euro": user.balance_euro,
            "credit_limit_euro": user.credit_limit_euro,
            "discount_percent": user.discount_percent,
            "billing_mode": user.billing_mode,
            "machine_type": machine.type,
            "can_change_filament": machine.type == "3dprinter",
        }
        if last_filament:
            resp["filament"] = {
                "id": last_filament.id,
                "brand": last_filament.brand,
                "material": last_filament.material,
                "color_name": last_filament.color_name,
                "color_hex": last_filament.color_hex,
                "remaining_g": last_filament.remaining_g,
                "remaining_m": last_filament.remaining_m,
                "nozzle_temp_c": last_filament.nozzle_temp_c,
                "bed_temp_c": last_filament.bed_temp_c,
                "warning": f"!! LOW: {last_filament.remaining_g:.0f}g remaining" if last_filament.remaining_g is not None and last_filament.remaining_g < 50 else None,
            }
        return jsonify(resp), 200
    
    # ── Step 2: Check guest card ───────────────────────────────────────────────
    guest_card = db.get_guest_card_by_rfid(rfid_uid)
    if guest_card:
        if not guest_card.is_active:
            db.create_session(user_id=0, machine_id=machine_id, rfid_uid=rfid_uid,
                             duration_seconds=5, authorized=False,
                             guest_card_id=guest_card.id)
            current_app.telegram.notify(
                f"🚫 *Inactive guest card attempt* on *{machine.name}*\n"
                f"Card: {guest_card.name or guest_card.rfid_uid}"
            )
            return jsonify({"authorized": False, "reason": "inactive_guest_card"}), 403
        
        # Check minimum balance
        pricing = db.get_machine_pricing(machine_id)
        if pricing and guest_card.balance_euro < pricing.minimum_balance_euro:
            db.create_session(user_id=0, machine_id=machine_id, rfid_uid=rfid_uid,
                             duration_seconds=5, authorized=False,
                             guest_card_id=guest_card.id)
            current_app.telegram.notify(
                f"🚫 *Insufficient balance* on *{machine.name}*\n"
                f"Card: {guest_card.name or guest_card.rfid_uid}\n"
                f"Balance: €{guest_card.balance_euro:.2f} (need €{pricing.minimum_balance_euro:.2f})"
            )
            return jsonify({
                "authorized": False,
                "reason": "insufficient_balance",
                "balance_euro": guest_card.balance_euro,
                "minimum_euro": pricing.minimum_balance_euro
            }), 403
        
        # Guest card OK
        expires = datetime.now() + timedelta(seconds=300)
        session_id = db.create_session(
            user_id=0, machine_id=machine_id, rfid_uid=rfid_uid,
            duration_seconds=300, authorized=True,
            guest_card_id=guest_card.id
        )
        current_app.telegram.notify(
            f"✅ *Guest session started* on *{machine.name}*\n"
            f"Card: {guest_card.name or guest_card.rfid_uid}\n"
            f"Balance: €{guest_card.balance_euro:.2f}"
        )
        # Check if job is already running
        running_log = db.get_running_log(machine_id)
        return jsonify({
            "authorized": True,
            "user_name": guest_card.name or "Guest",
            "balance_euro": guest_card.balance_euro,
            "expires_at": expires.isoformat(),
            "is_guest": True,
            "job_running": running_log is not None
        }), 200
    
    # ── Step 3: Unknown card ── check for active pairing first ───────────
    terminal_id = data.get('terminal_id', '')
    active_pairing = db.get_active_pairing(terminal_id)
    if active_pairing:
        db.record_detected_card(active_pairing["id"], rfid_uid)
        current_app.telegram.notify(
            f"🔑 *Card detected during pairing* on *{machine.name}*\nUID: `{rfid_uid}`"
        )
        return jsonify({
            "authorized": False,
            "reason": "pairing_detected",
            "pairing_id": active_pairing["id"],
            "rfid_uid": rfid_uid
        }), 403

    # ── Step 4: Unknown card ── check if it's a filament tag ──────────────
    filament = db.get_filament_by_tag_uid(rfid_uid)
    if filament:
        import json
        remaining_m = filament.remaining_m
        warning = None
        if filament.remaining_g is not None and filament.remaining_g < 50:
            warning = f"!! LOW: {filament.remaining_g:.0f}g remaining"
            current_app.telegram.notify(
                f"⚠️ *Wenig Filament erkannt* auf *{machine.name}*\n"
                f"Spule: {filament.brand} {filament.color_name} ({filament.material})\n"
                f"Verbleibend: {filament.remaining_g:.0f}g (≈{remaining_m:.0f}m)"
            )
        return jsonify({
            "authorized": False,
            "reason": "filament_tag",
            "warning": warning,
            "filament": {
                "id": filament.id,
                "tag_uid": filament.tag_uid,
                "brand": filament.brand,
                "material": filament.material,
                "color_name": filament.color_name,
                "color_hex": filament.color_hex,
                "nozzle_temp_c": filament.nozzle_temp_c,
                "bed_temp_c": filament.bed_temp_c,
                "spool_weight_g": filament.spool_weight_g,
                "remaining_g": filament.remaining_g,
                "remaining_m": remaining_m,
                "notes": filament.notes
            }
        }), 403

    db.create_session(user_id=0, machine_id=machine_id, rfid_uid=rfid_uid,
                     duration_seconds=5, authorized=False)
    
    # Check if filament discovery is active for this terminal
    terminal_id = data.get('terminal_id', '')
    if terminal_id and terminal_id in _filament_discovery:
        _filament_discovery[terminal_id] = {
            "uid": rfid_uid,
            "detected_at": datetime.now(),
            "found": True
        }
        current_app.telegram.notify(
            f"🔑 *Filament tag discovered* on terminal {terminal_id}\n`{rfid_uid}`"
        )
        return jsonify({
            "authorized": False,
            "reason": "filament_discovery",
            "uid": rfid_uid,
            "is_discovery": True
        }), 200
    
    current_app.telegram.notify(
        f"🚫 *Unauthorized attempt* on *{machine.name}*\nUnknown card: `{rfid_uid}`"
    )
    return jsonify({"authorized": False, "reason": "unknown_card"}), 403


@api_bp.route('/machines', methods=['GET'])
def list_machines():
    """Return list of active machines."""
    machines = current_app.db.list_machines()
    return jsonify([{
        "id": m.id,
        "name": m.name,
        "type": m.type,
        "location": m.location,
        "is_active": m.is_active
    } for m in machines])


@api_bp.route('/usage/start', methods=['POST'])
def usage_start():
    """Manual usage start (for machines without network API)."""
    data = request.get_json() or {}
    machine_id = data.get('machine_id')
    rfid_uid = data.get('rfid_uid', '').upper().strip()
    
    if not machine_id:
        return jsonify({"error": "missing machine_id"}), 400
    
    db = current_app.db
    session = db.get_active_session(machine_id)
    user_id = session.user_id if session else None
    guest_card_id = session.guest_card_id if session else None
    
    log_id = db.start_usage_log(
        machine_id=machine_id,
        session_id=session.id if session else None,
        user_id=user_id,
        status='running',
        guest_card_id=guest_card_id
    )
    
    return jsonify({"log_id": log_id, "status": "running"}), 201


@api_bp.route('/usage/end', methods=['POST'])
def usage_end():
    """Manual usage end. Optionally accepts cost_metadata and sheets_count for guest debit."""
    data = request.get_json() or {}
    log_id = data.get('log_id')
    duration = data.get('duration_seconds', 0)
    status = data.get('status', 'completed')
    metadata = data.get('metadata')
    sheets_count = data.get('sheets_count')
    
    if not log_id:
        return jsonify({"error": "missing log_id"}), 400
    
    db = current_app.db
    db.end_usage_log(log_id, status, duration, metadata, sheets_count)
    
    # Auto-debit guest card or member if applicable
    result = _finalize_usage_log(db, log_id, duration, metadata, sheets_count)
    
    resp = {"ok": True}
    if result:
        resp.update(result)
    return jsonify(resp)


def _finalize_usage_log(db, log_id: int, duration: int, metadata, sheets_count):
    """Lookup the log and debit guest card or member if applicable. Returns dict or None."""
    import sqlite3
    try:
        conn = sqlite3.connect(db._db_path, detect_types=sqlite3.PARSE_DECLTYPES)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, user_id, guest_card_id, machine_id, status, sheets_count FROM usage_logs WHERE id = ?",
            (log_id,)
        ).fetchone()
        conn.close()
        if not row:
            return None
        if row["status"] == "cancelled_unauthorized":
            return None
        
        pricing = db.get_machine_pricing(row["machine_id"])
        if not pricing:
            return None
        
        cost = _calculate_cost(pricing, duration, metadata, sheets_count)
        
        # Debit guest card
        if row["guest_card_id"] and cost > 0:
            db.update_guest_card_balance(
                card_id=row["guest_card_id"],
                delta_euro=-cost,
                machine_id=row["machine_id"],
                usage_log_id=row["id"],
                tx_type="debit",
                description=f"Usage on {row['machine_id']}"
            )
            new_balance = db.get_guest_card(row["guest_card_id"]).balance_euro
            return {"cost_euro": cost, "new_balance_euro": new_balance}
        
        # Debit member
        if row["user_id"] and cost > 0:
            user = db.get_user_by_id(row["user_id"])
            if user:
                db.update_user_balance(user.id, -cost)
                db.update_usage_log_amount(row["id"], cost)
                return {"cost_euro": cost, "new_balance_euro": user.balance_euro - cost}
        
        return None
    except Exception as e:
        return None


def _calculate_cost(pricing: MachinePricing, duration_seconds: int, metadata=None, sheets_count=None):
    """Calculate usage cost in EUR. Supports flat_hourly, time_and_material, flat_per_sheet."""
    cost = 0.0
    
    if pricing.pricing_mode == "flat_per_sheet":
        sheets = sheets_count or metadata and metadata.get("sheets_count", 1) or 1
        cost = sheets * pricing.sheet_rate_euro
        return round(cost, 2)
    
    hours = duration_seconds / 3600.0
    cost += hours * pricing.hourly_rate_euro
    
    if pricing.pricing_mode == "time_and_material" and metadata:
        filament_m = metadata.get("filament_used_m", 0)
        grams = filament_m * 2.5   # 1.75mm PLA ≈ 2.5g/m
        cost += grams * pricing.material_rate_per_gram_euro
    
    return round(cost, 2)


@api_bp.route('/register', methods=['POST'])
@api_bp.route('/terminal/register', methods=['POST'])
def terminal_register():
    """New ESP32 terminal registers itself."""
    data = request.get_json() or {}
    terminal_id = data.get('terminal_id')
    ip_address = request.remote_addr
    
    if not terminal_id:
        return jsonify({"error": "missing terminal_id"}), 400
    
    db = current_app.db
    # Anyone may register, and the dashboard shows the id
    if not isinstance(terminal_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", terminal_id):
        return jsonify({"error": "invalid terminal_id"}), 400
    if not db.get_terminal(terminal_id) and db.count_new_terminals() >= MAX_NEW_TERMINALS:
        return jsonify({"error": "too many unapproved terminals"}), 429
    
    db.register_terminal(terminal_id, ip_address)
    token_hash = g.get("terminal_token_hash")
    if token_hash:
        db.request_terminal_token(terminal_id, token_hash)
    return jsonify({"status": "registered", "terminal_id": terminal_id}), 201


@api_bp.route('/config', methods=['GET'])
@api_bp.route('/terminal/config', methods=['GET'])
def terminal_config():
    """ESP32 fetches its assigned configuration."""
    terminal_id = request.args.get('terminal_id')
    if not terminal_id:
        return jsonify({"error": "missing terminal_id"}), 400
    
    terminal = current_app.db.get_terminal(terminal_id)
    if not terminal:
        return jsonify({"error": "terminal_not_found"}), 404
    
    machine = None
    if terminal.machine_id:
        machine = current_app.db.get_machine(terminal.machine_id)
    
    pricing = current_app.db.get_machine_pricing(terminal.machine_id) if terminal.machine_id else None
    
    current_app.db.touch_terminal(terminal.id, request.remote_addr)
    
    config = {
        "terminal_id": terminal.id,
        "status": terminal.status,
        "machine_id": terminal.machine_id,
        "machine_name": machine.name if machine else None,
        "machine_type": machine.type if machine else None,
        "cost_per_min": (pricing.hourly_rate_euro / 60.0) if pricing else 0.0,
        "auth_window_seconds": 300
    }
    # Old firmware has too little memory for a longer answer, so only for terminals with their own token
    if g.get("terminal"):
        config["hardware"] = terminal_settings.effective(terminal.settings, machine.type if machine else None)
        readings = {key: request.args.get(key, type=int) for key in ("scale_raw", "current_mv")}
        terminal_readings[terminal.id] = {**readings, "at": datetime.now().isoformat()}
    return jsonify(config)


# ── Dashboard API routes ──────────────────────────────────────────────

@api_bp.route('/users', methods=['GET'])
def get_users():
    users = current_app.db.list_users()
    return jsonify([{
        "id": u.id,
        "name": u.name,
        "rfid_uid": u.rfid_uid,
        "email": u.email,
        "is_active": u.is_active,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "balance_euro": u.balance_euro,
        "credit_limit_euro": u.credit_limit_euro,
        "discount_percent": u.discount_percent,
        "billing_mode": u.billing_mode
    } for u in users])


@api_bp.route('/users', methods=['POST'])
def create_user():
    data = request.get_json() or {}
    rfid_uid = data.get('rfid_uid', '').upper().strip()
    name = data.get('name', '').strip()
    email = data.get('email')
    
    if not rfid_uid or not name:
        return jsonify({"error": "rfid_uid and name required"}), 400
    
    # Check for existing
    existing = current_app.db.get_user_by_rfid(rfid_uid)
    if existing:
        return jsonify({"error": "rfid_uid already registered"}), 409
    
    user = User(rfid_uid=rfid_uid, name=name, email=email)
    user_id = current_app.db.add_user(user)
    return jsonify({"id": user_id, "message": "User created"}), 201


@api_bp.route('/users/<int:user_id>/deactivate', methods=['PATCH'])
def deactivate_user(user_id):
    current_app.db.update_user_status(user_id, False)
    return jsonify({"ok": True})


@api_bp.route('/users/<int:user_id>/activate', methods=['PATCH'])
def activate_user(user_id):
    current_app.db.update_user_status(user_id, True)
    return jsonify({"ok": True})


@api_bp.route('/users/<int:user_id>/recharge', methods=['POST'])
def recharge_user(user_id):
    """Admin: add credit to member account (works for both credit and prepaid mode)."""
    data = request.get_json() or {}
    amount = data.get('amount_euro', 0.00)
    if amount <= 0:
        return jsonify({"error": "amount must be positive"}), 400
    
    updated = current_app.db.update_user_balance(user_id, delta_euro=amount)
    if not updated:
        return jsonify({"error": "user not found"}), 404
    return jsonify({
        "ok": True,
        "new_balance": updated.balance_euro,
        "message": f"Added €{amount:.2f}. New balance: €{updated.balance_euro:.2f}"
    })


@api_bp.route('/users/<int:user_id>/billing', methods=['PATCH'])
def update_user_billing(user_id):
    """Admin: change billing mode, discount, or credit limit."""
    data = request.get_json() or {}
    billing_mode = data.get("billing_mode")
    discount_percent = data.get("discount_percent")
    credit_limit_euro = data.get("credit_limit_euro")
    
    if billing_mode and billing_mode not in ("credit", "prepaid"):
        return jsonify({"error": "billing_mode must be 'credit' or 'prepaid'"}), 400
    
    success = current_app.db.update_user_billing(
        user_id,
        billing_mode=billing_mode,
        discount_percent=discount_percent,
        credit_limit_euro=credit_limit_euro
    )
    if not success:
        return jsonify({"error": "user not found or no changes"}), 404
    return jsonify({"ok": True})


@api_bp.route('/logs', methods=['GET'])
def get_logs():
    machine_id = request.args.get('machine_id')
    limit = min(int(request.args.get('limit', 50)), 200)
    logs = current_app.db.list_recent_logs(limit=limit, machine_id=machine_id)
    return jsonify([{
        "id": l.id,
        "machine_id": l.machine_id,
        "user_id": l.user_id,
        "status": l.status,
        "started_at": l.started_at.isoformat() if l.started_at else None,
        "ended_at": l.ended_at.isoformat() if l.ended_at else None,
        "duration_seconds": l.duration_seconds,
        "metadata": l.metadata
    } for l in logs])


@api_bp.route('/stats', methods=['GET'])
def get_stats():
    """Aggregate statistics for dashboard."""
    db = current_app.db
    with db._connect() as conn:
        # Total prints this week
        week_row = conn.execute(
            "SELECT COUNT(*) as count, COALESCE(SUM(duration_seconds),0) as total_time "
            "FROM usage_logs WHERE started_at > datetime('now', '-7 days')"
        ).fetchone()
        
        # Top users
        top_users = conn.execute(
            "SELECT u.name, COUNT(*) as count, COALESCE(SUM(l.duration_seconds),0) as total_time "
            "FROM usage_logs l LEFT JOIN users u ON l.user_id = u.id "
            "WHERE l.started_at > datetime('now', '-7 days') "
            "GROUP BY l.user_id ORDER BY count DESC LIMIT 5"
        ).fetchall()
        
        # Machine usage
        machines = conn.execute(
            "SELECT machine_id, COUNT(*) as count, COALESCE(SUM(duration_seconds),0) as total_time "
            "FROM usage_logs WHERE started_at > datetime('now', '-7 days') "
            "GROUP BY machine_id"
        ).fetchall()
        
        # Unauthorized attempts
        unauthorized = conn.execute(
            "SELECT COUNT(*) as count FROM usage_logs WHERE status = 'cancelled_unauthorized' "
            "AND started_at > datetime('now', '-7 days')"
        ).fetchone()["count"]
    
    return jsonify({
        "period_days": 7,
        "total_jobs": week_row["count"] or 0,
        "total_duration_seconds": week_row["total_time"] or 0,
        "unauthorized_attempts": unauthorized,
        "top_users": [{"name": r["name"], "jobs": r["count"], "duration_seconds": r["total_time"]} for r in top_users],
        "machine_usage": [{"machine_id": r["machine_id"], "jobs": r["count"], "duration_seconds": r["total_time"]} for r in machines]
    })


# ── Card Pairing API routes ───────────────────────────────────────

@api_bp.route('/pairings/start', methods=['POST'])
def start_pairing():
    """Admin starts a pairing session on a terminal."""
    data = request.get_json() or {}
    terminal_id = data.get("terminal_id")
    if not terminal_id:
        return jsonify({"error": "terminal_id required"}), 400
    pairing_id = current_app.db.create_pairing(terminal_id)
    return jsonify({"pairing_id": pairing_id, "status": "waiting"}), 201

@api_bp.route('/pairings/<int:pairing_id>', methods=['GET'])
def get_pairing(pairing_id):
    """Poll pairing status."""
    with current_app.db._connect() as conn:
        row = conn.execute("SELECT * FROM pairings WHERE id = ?", (pairing_id,)).fetchone()
    if not row:
        return jsonify({"error": "Pairing not found"}), 404
    return jsonify({
        "id": row["id"],
        "terminal_id": row["terminal_id"],
        "status": row["status"],
        "detected_uid": row["detected_uid"],
        "detected_at": row["detected_at"],
        "assigned_user_id": row["assigned_user_id"],
        "assigned_guest_card_id": row["assigned_guest_card_id"]
    })

@api_bp.route('/pairings/<int:pairing_id>/assign', methods=['POST'])
def assign_pairing(pairing_id):
    """Complete a pairing by assigning the detected card to a user or new guest card."""
    data = request.get_json() or {}
    assign_type = data.get("type")  # 'user' or 'guest'
    
    db = current_app.db
    
    if assign_type == "user":
        user_id = data.get("user_id")
        if not user_id:
            return jsonify({"error": "user_id required"}), 400
        rfid_uid = db.complete_pairing_user(pairing_id, user_id)
        if rfid_uid:
            current_app.telegram.notify(f"✅ *Card paired to user*\nUID: `{rfid_uid}`")
            return jsonify({"ok": True, "rfid_uid": rfid_uid}), 200
        return jsonify({"error": "No card detected or pairing not found"}), 400
    
    elif assign_type == "guest":
        name = data.get("name", "Guest")
        balance_euro = data.get("balance_euro", 0.0)
        rfid_uid = db.complete_pairing_guest(pairing_id, name, float(balance_euro))
        if rfid_uid:
            current_app.telegram.notify(f"✅ *New guest card registered*\n*Name:* {name}\nUID: `{rfid_uid}`")
            return jsonify({"ok": True, "rfid_uid": rfid_uid}), 200
        return jsonify({"error": "No card detected or pairing not found"}), 400
    
    else:
        return jsonify({"error": "type must be 'user' or 'guest'"}), 400

@api_bp.route('/pairings/<int:pairing_id>/cancel', methods=['POST'])
def cancel_pairing_endpoint(pairing_id):
    """Admin cancels a pending pairing."""
    if current_app.db.cancel_pairing(pairing_id):
        return jsonify({"ok": True})
    return jsonify({"error": "Pairing not found"}), 404


# ── Guest Card API routes ──────────────────────────────────────────

@api_bp.route('/guest-cards', methods=['GET'])
def list_guest_cards():
    """Admin: list all guest cards with balances."""
    cards = current_app.db.list_guest_cards()
    return jsonify([{
        "id": c.id,
        "rfid_uid": c.rfid_uid,
        "name": c.name,
        "balance_euro": c.balance_euro,
        "is_active": c.is_active,
        "created_at": c.created_at.isoformat() if c.created_at else None
    } for c in cards])


@api_bp.route('/guest-cards', methods=['POST'])
def create_guest_card():
    """Admin: create a new guest card with initial balance."""
    data = request.get_json() or {}
    rfid_uid = data.get('rfid_uid', '').upper().strip()
    name = data.get('name', '').strip()
    note = data.get('note')
    balance = data.get('balance_euro', 0.00)
    
    if not rfid_uid:
        return jsonify({"error": "rfid_uid required"}), 400
    
    # Check not already in users or guest cards
    if current_app.db.get_user_by_rfid(rfid_uid):
        return jsonify({"error": "rfid_uid already registered as member"}), 409
    if current_app.db.get_guest_card_by_rfid(rfid_uid):
        return jsonify({"error": "rfid_uid already registered as guest card"}), 409
    
    card = GuestCard(rfid_uid=rfid_uid, name=name, note=note, balance_euro=balance)
    card_id = current_app.db.add_guest_card(card)
    return jsonify({"id": card_id, "message": "Guest card created"}), 201


@api_bp.route('/guest-cards/<int:card_id>/recharge', methods=['POST'])
def recharge_guest_card(card_id):
    """Admin: add credit to guest card."""
    data = request.get_json() or {}
    amount = data.get('amount_euro', 0.00)
    if amount <= 0:
        return jsonify({"error": "amount must be positive"}), 400
    
    updated = current_app.db.update_guest_card_balance(
        card_id=card_id,
        delta_euro=amount,
        tx_type="credit",
        description=data.get("description", "Admin recharge")
    )
    if not updated:
        return jsonify({"error": "card not found or recharge failed"}), 404
    return jsonify({
        "ok": True,
        "new_balance": updated.balance_euro,
        "message": f"Added €{amount:.2f}. New balance: €{updated.balance_euro:.2f}"
    })


@api_bp.route('/guest-cards/<int:card_id>', methods=['PATCH'])
def update_guest_card(card_id):
    """Admin: rename, activate, deactivate a guest card."""
    data = request.get_json() or {}
    # Handle activate/deactivate
    if "is_active" in data:
        current_app.db.update_guest_card_status(card_id, data["is_active"])
    # Balance updates should go through /recharge
    return jsonify({"ok": True})


@api_bp.route('/guest-cards/<int:card_id>/transactions', methods=['GET'])
def get_guest_transactions(card_id):
    """Admin: list transactions for a guest card."""
    limit = min(int(request.args.get('limit', 50)), 200)
    txs = current_app.db.list_guest_transactions(card_id=card_id, limit=limit)
    return jsonify([{
        "id": t.id,
        "type": t.type,
        "amount_euro": t.amount_euro,
        "balance_after_euro": t.balance_after_euro,
        "machine_id": t.machine_id,
        "description": t.description,
        "created_at": t.created_at.isoformat() if t.created_at else None
    } for t in txs])


# ── Pricing API routes ──────────────────────────────────────────────

@api_bp.route('/pricing', methods=['GET'])
def get_pricing():
    """Admin: list all machine pricing configs."""
    pricing = current_app.db.list_machine_pricing()
    return jsonify([{
        "machine_id": p.machine_id,
        "pricing_mode": p.pricing_mode,
        "hourly_rate_euro": p.hourly_rate_euro,
        "material_rate_per_gram_euro": p.material_rate_per_gram_euro,
        "sheet_rate_euro": p.sheet_rate_euro,
        "minimum_balance_euro": p.minimum_balance_euro,
        "currency": p.currency
    } for p in pricing])


@api_bp.route('/pricing/<machine_id>', methods=['POST'])
def set_pricing(machine_id):
    """Admin: set pricing config for a machine."""
    data = request.get_json() or {}
    pricing = MachinePricing(
        machine_id=machine_id,
        pricing_mode=data.get("pricing_mode", "flat_hourly"),
        hourly_rate_euro=data.get("hourly_rate_euro", 0.00),
        material_rate_per_gram_euro=data.get("material_rate_per_gram_euro", 0.00),
        sheet_rate_euro=data.get("sheet_rate_euro", 0.00),
        minimum_balance_euro=data.get("minimum_balance_euro", 0.00),
        currency=data.get("currency", "EUR")
    )
    current_app.db.set_machine_pricing(pricing)
    return jsonify({"ok": True, "message": f"Pricing set for {machine_id}"})


@api_bp.route('/pricing/<machine_id>', methods=['DELETE'])
def delete_pricing(machine_id):
    """Admin: remove pricing config."""
    current_app.db.delete_machine_pricing(machine_id)
    return jsonify({"ok": True})



@api_bp.route('/filaments', methods=['GET'])
def list_filaments():
    """List all filament spools."""
    filaments = current_app.db.list_filaments()
    return jsonify([{
        "id": f.id,
        "tag_uid": f.tag_uid,
        "brand": f.brand,
        "material": f.material,
        "color_name": f.color_name,
        "color_hex": f.color_hex,
        "nozzle_temp_c": f.nozzle_temp_c,
        "bed_temp_c": f.bed_temp_c,
        "spool_weight_g": f.spool_weight_g,
        "remaining_g": f.remaining_g,
        "remaining_m": f.remaining_m,
        "diameter_mm": f.diameter_mm,
        "notes": f.notes,
        "is_active": f.is_active
    } for f in filaments])


@api_bp.route('/filaments', methods=['POST'])
def create_filament():
    """Admin: create a new filament spool."""
    data = request.get_json() or {}
    tag_uid = data.get('tag_uid', '').upper().strip()
    if not tag_uid:
        return jsonify({"error": "tag_uid required"}), 400

    # Check not already registered
    existing = current_app.db.get_filament_by_tag_uid(tag_uid)
    if existing:
        return jsonify({"error": "tag_uid already registered"}), 409

    filament = Filament(
        tag_uid=tag_uid,
        brand=data.get('brand'),
        material=data.get('material', 'PLA'),
        color_name=data.get('color_name'),
        color_hex=data.get('color_hex'),
        nozzle_temp_c=data.get('nozzle_temp_c', 210),
        bed_temp_c=data.get('bed_temp_c', 60),
        spool_weight_g=data.get('spool_weight_g', 1000),
        remaining_g=data.get('remaining_g'),
        diameter_mm=data.get('diameter_mm', 1.75),
        notes=data.get('notes')
    )
    filament_id = current_app.db.add_filament(filament)

    # Sync to SpoolMan if enabled
    if data.get('sync_to_spoolman', True):
        filament.id = filament_id
        try:
            spoolman_client.sync_filament(filament)
        except Exception as e:
            current_app.logger.warning(f"[SpoolMan] Sync failed for new filament: {e}")

    return jsonify({"id": filament_id, "message": "Filament created"}), 201


@api_bp.route('/filaments/<int:filament_id>', methods=['GET'])
def get_filament(filament_id):
    """Get a single filament."""
    filament = current_app.db.get_filament_by_id(filament_id)
    if not filament:
        return jsonify({"error": "filament not found"}), 404
    return jsonify({
        "id": filament.id,
        "tag_uid": filament.tag_uid,
        "brand": filament.brand,
        "material": filament.material,
        "color_name": filament.color_name,
        "color_hex": filament.color_hex,
        "nozzle_temp_c": filament.nozzle_temp_c,
        "bed_temp_c": filament.bed_temp_c,
        "spool_weight_g": filament.spool_weight_g,
        "remaining_g": filament.remaining_g,
        "remaining_m": filament.remaining_m,
        "diameter_mm": filament.diameter_mm,
        "notes": filament.notes,
        "is_active": filament.is_active
    })


@api_bp.route('/filaments/<int:filament_id>', methods=['PATCH'])
def update_filament_endpoint(filament_id):
    """Admin: update filament properties."""
    data = request.get_json() or {}
    allowed = {"brand", "material", "color_name", "color_hex", "nozzle_temp_c",
               "bed_temp_c", "spool_weight_g", "remaining_g", "diameter_mm", "notes", "is_active"}
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return jsonify({"error": "no valid fields to update"}), 400

    success = current_app.db.update_filament(filament_id, **updates)
    if not success:
        return jsonify({"error": "filament not found"}), 404

    # Sync to SpoolMan if remaining_g or other fields changed
    if spoolman_client.is_sync_enabled():
        updated = current_app.db.get_filament_by_id(filament_id)
        if updated:
            try:
                spoolman_client.sync_filament(updated)
            except Exception as e:
                current_app.logger.warning(f"[SpoolMan] Sync failed on update: {e}")

    return jsonify({"ok": True})


@api_bp.route('/filaments/<int:filament_id>', methods=['DELETE'])
def delete_filament_endpoint(filament_id):
    """Admin: soft-delete (deactivate) a filament."""
    if current_app.db.delete_filament(filament_id):
        return jsonify({"ok": True})
    return jsonify({"error": "filament not found"}), 404


@api_bp.route('/filament/scan', methods=['POST'])
def scan_filament():
    """Terminal scans a filament tag and gets details."""
    data = request.get_json() or {}
    tag_uid = data.get('tag_uid', '').upper().strip()
    terminal_id = data.get('terminal_id', '')

    if not tag_uid:
        return jsonify({"error": "tag_uid required"}), 400

    filament = current_app.db.get_filament_by_tag_uid(tag_uid)
    if not filament:
        return jsonify({"found": False}), 404

    return jsonify({
        "found": True,
        "warning": f"!! LOW: {filament.remaining_g:.0f}g remaining" if filament.remaining_g is not None and filament.remaining_g < 50 else None,
        "filament": {
            "id": filament.id,
            "tag_uid": filament.tag_uid,
            "brand": filament.brand,
            "material": filament.material,
            "color_name": filament.color_name,
            "color_hex": filament.color_hex,
            "nozzle_temp_c": filament.nozzle_temp_c,
            "bed_temp_c": filament.bed_temp_c,
            "spool_weight_g": filament.spool_weight_g,
            "remaining_g": filament.remaining_g,
            "remaining_m": filament.remaining_m,
            "notes": filament.notes
        }
    })


@api_bp.route('/session/filament', methods=['POST'])
def assign_filament_to_session():
    """Terminal assigns a filament tag to the active session."""
    data = request.get_json() or {}
    machine_id = data.get('machine_id')
    tag_uid = data.get('tag_uid', '').upper().strip()

    if not machine_id or not tag_uid:
        return jsonify({"error": "machine_id and tag_uid required"}), 400

    db = current_app.db

    # Find active session
    session = db.get_active_session(machine_id)
    if not session:
        return jsonify({"error": "no_active_session", "message": "No active session on this machine"}), 403

    # Find filament
    filament = db.get_filament_by_tag_uid(tag_uid)
    if not filament:
        return jsonify({"error": "filament_not_found"}), 404

    # Update session with filament_id and machine's last_filament_id
    with db._connect() as conn:
        conn.execute("UPDATE sessions SET filament_id = ? WHERE id = ?", (filament.id, session.id))
        conn.commit()
    db.update_machine_last_filament(machine_id, filament.id)

    return jsonify({
        "ok": True,
        "filament": {
            "id": filament.id,
            "tag_uid": filament.tag_uid,
            "brand": filament.brand,
            "material": filament.material,
            "color_name": filament.color_name,
            "color_hex": filament.color_hex,
            "nozzle_temp_c": filament.nozzle_temp_c,
            "bed_temp_c": filament.bed_temp_c,
            "remaining_g": filament.remaining_g,
            "remaining_m": filament.remaining_m,
            "diameter_mm": filament.diameter_mm
        }
    })


@api_bp.route('/filament/weight', methods=['POST'])
def update_filament_weight():
    """Terminal reports weighed remaining weight for a filament tag."""
    data = request.get_json() or {}
    tag_uid = data.get('tag_uid', '').upper().strip()
    remaining_g = data.get('remaining_g')

    if not tag_uid or remaining_g is None:
        return jsonify({"error": "tag_uid and remaining_g required"}), 400

    db = current_app.db
    filament = db.get_filament_by_tag_uid(tag_uid)
    if not filament:
        return jsonify({"error": "filament_not_found"}), 404

    # Update our DB
    db.update_filament(filament.id, remaining_g=float(remaining_g))

    # Sync to SpoolMan
    if spoolman_client.is_sync_enabled():
        try:
            spoolman_client.sync_weight_change(tag_uid, float(remaining_g))
        except Exception as e:
            current_app.logger.warning(f"[SpoolMan] Weight sync failed: {e}")

    return jsonify({"ok": True, "remaining_g": remaining_g})


# ── SpoolMan Settings ────────────────────────────────────────

@api_bp.route('/spoolman/status', methods=['GET'])
def spoolman_status():
    return jsonify({
        "enabled": spoolman_client.is_sync_enabled(),
        "healthy": spoolman_client.health_check(),
    })


@api_bp.route('/spoolman/toggle', methods=['POST'])
def spoolman_toggle():
    data = request.get_json() or {}
    enabled = data.get('enabled', not spoolman_client.is_sync_enabled())
    spoolman_client.enable_sync(enabled)
    return jsonify({"ok": True, "enabled": enabled})


@api_bp.route('/spoolman/sync', methods=['POST'])
def spoolman_sync_all():
    """Admin: force sync all active filaments to SpoolMan."""
    count = 0
    for f in current_app.db.list_filaments():
        if f.is_active:
            try:
                spoolman_client.sync_filament(f)
                count += 1
            except Exception:
                pass
    return jsonify({"ok": True, "synced": count})


# ── Active Jobs ──────────────────────────────────────────────────────────

@api_bp.route('/usage/active', methods=['GET'])
def get_active_usage():
    """Return all running usage logs (manual sessions)."""
    logs = current_app.db.list_running_logs()
    machines = {m.id: m for m in current_app.db.list_machines()}
    users = {u.id: u for u in current_app.db.list_users()}
    guests = {g.id: g for g in current_app.db.list_guest_cards()}
    
    result = []
    for log in logs:
        machine = machines.get(log.machine_id)
        user = users.get(log.user_id) if log.user_id else None
        guest = guests.get(log.guest_card_id) if log.guest_card_id else None
        result.append({
            "log_id": log.id,
            "machine_id": log.machine_id,
            "machine_name": machine.name if machine else log.machine_id,
            "machine_type": machine.type if machine else "unknown",
            "user_name": user.name if user else None,
            "guest_card_name": guest.name if guest else None,
            "started_at": log.started_at.isoformat() if log.started_at else None,
            "duration_seconds": (datetime.now() - log.started_at).total_seconds() if log.started_at else 0,
            "status": log.status
        })
    return jsonify(result)

@api_bp.route('/jobs/active', methods=['GET'])
def get_active_jobs():
    """Return currently running prints from poller."""
    jobs = current_app.poller.get_active_jobs()
    return jsonify(jobs)

# ── Filament Discovery / NFC Pairing ─────────────────────────────────────

@api_bp.route('/discovery/start', methods=['POST'])
def start_discovery():
    """Start filament discovery mode on a terminal."""
    data = request.get_json() or {}
    terminal_id = data.get("terminal_id")
    if not terminal_id:
        return jsonify({"error": "terminal_id required"}), 400

    global _filament_discovery
    _filament_discovery[terminal_id] = {
        "uid": None,
        "found": False,
        "detected_at": datetime.now()
    }
    return jsonify({"ok": True, "message": f"Discovery started for {terminal_id}"})


@api_bp.route('/discovery/<terminal_id>', methods=['GET'])
def get_discovery(terminal_id):
    """Poll for a discovered filament tag."""
    global _filament_discovery
    item = _filament_discovery.get(terminal_id)
    if not item:
        return jsonify({"found": False}), 404
    if not item.get("found"):
        # Still waiting
        return jsonify({"found": False}), 202
    # Found — return UID
    return jsonify({
        "found": True,
        "uid": item["uid"],
        "detected_at": item["detected_at"].isoformat() if item.get("detected_at") else None
    })


@api_bp.route('/discovery/<terminal_id>', methods=['DELETE'])
def cancel_discovery(terminal_id):
    """Cancel discovery mode."""
    global _filament_discovery
    if terminal_id in _filament_discovery:
        del _filament_discovery[terminal_id]
    return jsonify({"ok": True})

