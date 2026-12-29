"""Web dashboard routes."""

import os
from urllib.parse import urlencode

from flask import Blueprint, jsonify, request, send_from_directory, current_app, redirect
from app import terminal_settings
from app.api import terminal_readings
from app.auth import token_code
from app.models import Machine

dashboard_bp = Blueprint('dashboard', __name__)

# Labelwerk (github.com/robotfreak/labelwerk) läuft mit print_server.py auf dem Rechner am Drucker.
# Der Link wird im Browser geöffnet, deshalb ist localhost dort der eigene Rechner.
LABELWERK_URL = os.getenv('LABELWERK_URL', 'http://localhost:8765')

@dashboard_bp.route('/')
def index():
    return send_from_directory('static', 'index.html')

@dashboard_bp.route('/labelwerk/filament/<int:filament_id>')
def labelwerk_filament(filament_id):
    """Öffnet Labelwerk mit einem vorbelegten Filament-Label für diese Spule."""
    f = current_app.db.get_filament_by_id(filament_id)
    if not f:
        return "Filament not found", 404
    g = f.spool_weight_g or 0
    weight = (f"{g / 1000:g} kg".replace('.', ',') if g >= 1000 else f"{g} g") if g else ''
    params = {
        'tpl': 'filament',
        'fid': f.id,
        'tag': f.tag_uid or '',
        'material': f.material or '',
        'brand': f.brand or '',
        'color': f.color_name or '',
        'dia': '2,85 mm' if f.diameter_mm and abs(f.diameter_mm - 2.85) < 0.1 else '1,75 mm',
        'weight': weight,
        'nozzle': f.nozzle_temp_c or '',
        'bed': f.bed_temp_c or '',
        'drying': '',  # kennt der Logger nicht; in Labelwerk von Hand ergänzen
    }
    if f.color_hex:
        params['hex'] = f.color_hex
    return redirect(LABELWERK_URL.rstrip('/') + '/?' + urlencode(params))

@dashboard_bp.route('/static/<path:filename>')
def static_files(filename):
    return send_from_directory('static', filename)

@dashboard_bp.route('/api/v1/machines', methods=['POST'])
def add_machine():
    data = request.get_json() or {}
    machine = Machine(
        id=data.get('id', '').strip(),
        name=data.get('name', '').strip(),
        type=data.get('type', '3dprinter'),
        location=data.get('location', ''),
        api_host=data.get('api_host'),
        api_key=data.get('api_key'),
        api_type=data.get('api_type', 'none'),
        is_active=data.get('is_active', True)
    )
    if not machine.id or not machine.name:
        return jsonify({"error": "id and name required"}), 400
    
    current_app.db.add_machine(machine)
    
    # Refresh poller clients
    current_app.poller.refresh_clients()
    
    return jsonify({"message": "Machine added"}), 201

@dashboard_bp.route('/api/v1/terminals', methods=['GET'])
def get_terminals():
    terminals = current_app.db.list_terminals()
    return jsonify([{
        "id": t.id,
        "machine_id": t.machine_id,
        "status": t.status,
        "last_seen": t.last_seen.isoformat() if t.last_seen else None,
        "ip_address": t.ip_address,
        "own_token": bool(t.token_hash),
        "pending_code": token_code(t.pending_hash),
        "settings": t.settings,
        "readings": terminal_readings.get(t.id)
    } for t in terminals])

@dashboard_bp.route('/api/v1/terminals/<terminal_id>/provision', methods=['POST'])
def provision_terminal(terminal_id):
    data = request.get_json() or {}
    machine_id = data.get('machine_id')
    if not machine_id:
        return jsonify({"error": "machine_id required"}), 400
    if not current_app.db.get_machine(machine_id):
        return jsonify({"error": "machine not found"}), 404
    
    success = current_app.db.provision_terminal(terminal_id, machine_id)
    if not success:
        return jsonify({"error": "terminal not found"}), 404
    return jsonify({"ok": True})

@dashboard_bp.route('/api/v1/terminal-defaults', methods=['GET'])
def get_terminal_defaults():
    """Default settings by machine type, "" for all other types."""
    return jsonify({t: terminal_settings.defaults(t) for t in ("", *terminal_settings.BY_TYPE)})

@dashboard_bp.route('/api/v1/terminals/<terminal_id>/approve', methods=['POST'])
def approve_terminal(terminal_id):
    """Accept the token the terminal registered with. The code makes sure it is the one the admin saw."""
    code = (request.get_json() or {}).get('code')
    terminal = current_app.db.get_terminal(terminal_id)
    if not terminal or not terminal.pending_hash:
        return jsonify({"error": "nothing to approve"}), 404
    if code != token_code(terminal.pending_hash) or \
            not current_app.db.approve_terminal_token(terminal_id, terminal.pending_hash):
        return jsonify({"error": "code has changed, please compare again"}), 409
    return jsonify({"ok": True})

@dashboard_bp.route('/api/v1/terminals/<terminal_id>/block', methods=['POST'])
def block_terminal(terminal_id):
    blocked = (request.get_json() or {}).get('blocked', True)
    if not current_app.db.set_terminal_blocked(terminal_id, bool(blocked)):
        return jsonify({"error": "terminal not found"}), 404
    return jsonify({"ok": True})

@dashboard_bp.route('/api/v1/terminals/<terminal_id>/settings', methods=['PUT'])
def set_terminal_settings(terminal_id):
    try:
        settings = terminal_settings.validate(request.get_json())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not current_app.db.set_terminal_settings(terminal_id, settings):
        return jsonify({"error": "terminal not found"}), 404
    return jsonify({"ok": True})

@dashboard_bp.route('/api/v1/terminals/<terminal_id>', methods=['DELETE'])
def delete_terminal(terminal_id):
    if not current_app.db.delete_terminal(terminal_id):
        return jsonify({"error": "terminal not found"}), 404
    return jsonify({"ok": True})
