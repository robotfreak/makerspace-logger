#!/usr/bin/env python3
"""
Minimal mock API server for Makerspace Terminal testing.
Runs on 0.0.0.0:8765 so the ESP32 (CYD) can reach it from the local network.
"""
import json
import datetime
from flask import Flask, request, jsonify

from datetime import datetime, timedelta

app = Flask(__name__)

# ── Mock database ──────────────────────────────────
terminals = {}          # terminal_id -> {ip, registered_at, machine_id}
machines = {
    "3dprinter_01": {"name": "3D-Drucker", "cost_per_min": 0.50},
}
# Pre-assign our test terminal
terminals["78:21:84:9A:3B:5C"] = {
    "ip": "192.168.1.100",
    "registered_at": datetime.now().isoformat(),
    "machine_id": "3dprinter_01",
}

# ── Endpoints ──────────────────────────────────────

@app.route("/api/v1/register", methods=["POST"])
def register_terminal():
    data = request.get_json(force=True, silent=True) or {}
    tid = data.get("terminal_id", "")
    ip  = data.get("ip", request.remote_addr)
    if not tid:
        return jsonify({"status": "error", "message": "missing terminal_id"}), 400
    terminals[tid] = {
        "ip": ip,
        "registered_at": datetime.now().isoformat(),
        "machine_id": "3dprinter_01",
    }
    print(f"[REGISTER] terminal={tid} ip={ip}")
    return jsonify({"status": "ok", "terminal_id": tid})


@app.route("/api/v1/config", methods=["GET"])
def get_config():
    tid = request.args.get("terminal_id", "")
    term = terminals.get(tid, {})
    mid = term.get("machine_id", "")
    machine = machines.get(mid, {})
    print(f"[CONFIG] terminal={tid} -> machine={mid}")
    return jsonify({
        "terminal_id": tid,
        "machine_id": mid,
        "machine_name": machine.get("name", "Unknown"),
        "cost_per_min": machine.get("cost_per_min", 0.0),
    })


@app.route("/api/v1/scan", methods=["POST"])
def handle_scan():
    data = request.get_json(force=True, silent=True) or {}
    uid = data.get("rfid_uid") or data.get("uid", "")
    tid = data.get("terminal_id", "")

    # Accept ANY card for testing — with mock prepaid info
    print(f"[SCAN] terminal={tid} uid={uid}")
    expires = datetime.now() + timedelta(minutes=5)
    return jsonify({
        "authorized": True,
        "user_name": "Testnutzer",
        "user_id": "user_test_001",
        "session_id": f"sess_{datetime.now().strftime('%Y%m%d%H%M%S')}",
        "expires_at": expires.isoformat(),
        "is_guest": True,
        "balance_euro": 12.50,
        "cost_euro": 0.0,
        "machine_id": "3dprinter_01",
        "granted_at": datetime.now().isoformat(),
    })


@app.route("/api/v1/log", methods=["POST"])
def log_event():
    data = request.get_json(force=True, silent=True) or {}
    print(f"[LOG] {json.dumps(data, indent=2)}")
    return jsonify({"status": "ok"})


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "terminals_registered": len(terminals)})


# ── Main ──────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 50)
    print(" Makerspace Mock API Server")
    print(" Listening on http://0.0.0.0:8765")
    print("=" * 50)
    app.run(host="0.0.0.0", port=8765, debug=False)
