"""Web dashboard routes."""

import os
from urllib.parse import urlencode

from flask import Blueprint, jsonify, request, send_from_directory, current_app, redirect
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
        "ip_address": t.ip_address
    } for t in terminals])

@dashboard_bp.route('/api/v1/terminals/<terminal_id>/provision', methods=['POST'])
def provision_terminal(terminal_id):
    data = request.get_json() or {}
    machine_id = data.get('machine_id')
    if not machine_id:
        return jsonify({"error": "machine_id required"}), 400
    
    success = current_app.db.provision_terminal(terminal_id, machine_id)
    if not success:
        return jsonify({"error": "terminal not found"}), 404
    return jsonify({"ok": True})
