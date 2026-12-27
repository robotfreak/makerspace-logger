"""Access control: everything needs the admin login unless it is listed here."""

import hmac

from flask import Response, current_app, request

# Endpoints the ESP32 terminals call. Protected by TERMINAL_TOKEN once it is set.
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


def check_access():
    """Flask before_request hook. Returning a response blocks the request."""
    if request.endpoint in PUBLIC_GET_ENDPOINTS and request.method in ("GET", "HEAD"):
        return None
    if _is_admin():
        return None
    if request.endpoint in TERMINAL_ENDPOINTS:
        token = current_app.config.get("TERMINAL_TOKEN")
        if not token or _equal(request.headers.get("X-Terminal-Token", ""), token):
            return None
        return Response("Invalid terminal token", 401)
    if not current_app.config.get("ADMIN_PASSWORD"):
        return Response("ADMIN_PASSWORD is not set in .env, dashboard and admin API are locked.", 503)
    return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="Makerspace Logger"'})
