"""Access control: everything needs the admin login unless it is listed here."""

import hashlib
import hmac

from flask import Response, current_app, g, jsonify, request

# Endpoints the ESP32 terminals call. Terminals identify themselves with X-Terminal-Id and their
# own X-Terminal-Token. Old firmware sends no id, only the shared TERMINAL_TOKEN (if set).
TERMINAL_ENDPOINTS = {
    "api.scan",
    "api.terminal_register",
    "api.terminal_config",
    "api.usage_start",
    "api.usage_end",
    "api.scan_filament",
    "api.assign_filament_to_session",
    "api.update_filament_weight",
}

# Read-only, no personal data. Labelwerk fetches the spool list without a login.
PUBLIC_GET_ENDPOINTS = {"api.list_filaments"}


def _equal(given: str, expected: str) -> bool:
    return hmac.compare_digest((given or "").encode(), expected.encode())


def _is_admin() -> bool:
    password = current_app.config.get("ADMIN_PASSWORD")
    auth = request.authorization
    if not password or not auth or auth.type != "basic":
        return False
    return _equal(auth.username, "admin") and _equal(auth.password, password)


def token_code(token_hash):
    """Short code shown on the terminal and in the dashboard, to compare both before approving."""
    return f"{token_hash[:4]}-{token_hash[4:8]}".upper() if token_hash else None


def _deny(reason):
    # The firmware reads 403 answers and shows the reason
    return jsonify({"authorized": False, "reason": reason, "error": reason}), 403


def _request_data():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _check_own_token(terminal_id):
    """Terminal with its own token. It may only act for itself and its machine."""
    token = request.headers.get("X-Terminal-Token", "")
    if len(token) < 32:
        return Response("Invalid terminal token", 401)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    db, data = current_app.db, _request_data()

    claimed = data.get("terminal_id") or request.args.get("terminal_id")
    if claimed and claimed != terminal_id:
        return Response("Terminal id does not match", 401)

    terminal = db.get_terminal(terminal_id)
    if terminal and terminal.status == "blocked":
        return _deny("terminal_blocked")
    if request.endpoint == "api.terminal_register":
        g.terminal_token_hash = token_hash
        return None
    if not terminal:
        return Response("Unknown terminal", 401)
    if not terminal.token_hash or not _equal(token_hash, terminal.token_hash):
        if terminal.pending_hash and _equal(token_hash, terminal.pending_hash):
            return _deny("terminal_pending")
        return Response("Invalid terminal token", 401)

    if "machine_id" in data and (not terminal.machine_id or data["machine_id"] != terminal.machine_id):
        return _deny("not_provisioned")
    if request.endpoint == "api.usage_end" and data.get("log_id"):
        log = db.get_usage_log_by_id(data["log_id"]) if isinstance(data["log_id"], int) else None
        if not log or log.machine_id != terminal.machine_id:
            return _deny("not_provisioned")
    g.terminal = terminal
    return None


def _check_shared_token():
    """Old firmware: shared token, or open access while none is set."""
    if current_app.config.get("TERMINAL_OWN_TOKEN_ONLY"):
        return Response("Terminal needs its own token", 401)
    token = current_app.config.get("TERMINAL_TOKEN")
    if token and not _equal(request.headers.get("X-Terminal-Token", ""), token):
        return Response("Invalid terminal token", 401)
    claimed = _request_data().get("terminal_id") or request.args.get("terminal_id")
    terminal = current_app.db.get_terminal(claimed) if isinstance(claimed, str) else None
    if terminal and terminal.status == "blocked":
        return _deny("terminal_blocked")
    if terminal and terminal.token_hash:
        return Response("Terminal needs its own token", 401)
    return None


def check_access():
    """Flask before_request hook. Returning a response blocks the request."""
    if request.endpoint in PUBLIC_GET_ENDPOINTS and request.method in ("GET", "HEAD"):
        return None
    if _is_admin():
        return None
    if request.endpoint in TERMINAL_ENDPOINTS:
        terminal_id = request.headers.get("X-Terminal-Id")
        return _check_own_token(terminal_id) if terminal_id else _check_shared_token()
    if not current_app.config.get("ADMIN_PASSWORD"):
        return Response("ADMIN_PASSWORD is not set in .env, dashboard and admin API are locked.", 503)
    return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Makerspace Logger"'})
