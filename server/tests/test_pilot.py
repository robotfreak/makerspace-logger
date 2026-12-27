"""Tests against a simulated PrusaLink printer. Run: cd server && python -m unittest tests.test_pilot"""

import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app
from app.database import Database
from app.machine_poller import MachinePoller
from app.models import Machine, MachinePricing, User

ACTIVE = ("PRINTING", "PAUSED", "ATTENTION")


class Printer:
    """Behaves like the Buddy firmware: DELETE needs the job id, job data only while printing."""

    def __init__(self):
        self.state, self.job_id, self.time, self.fail_delete, self.deletes = "IDLE", None, 0, 0, []
        printer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path != "/api/v1/status":
                    return self.reply(404)
                body = {"printer": {"state": printer.state}}
                if printer.state in ACTIVE:
                    body["job"] = {"id": printer.job_id, "progress": 42.0, "time_printing": printer.time}
                self.reply(200, body)

            def do_DELETE(self):
                printer.deletes.append(self.path)
                if printer.fail_delete:
                    printer.fail_delete -= 1
                    return self.reply(500)
                if self.path == "/api/v1/job":
                    return self.reply(405)
                if self.path != f"/api/v1/job/{printer.job_id}":
                    return self.reply(404)
                printer.state = "STOPPED"
                self.reply(204)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Notifier:
    def __init__(self):
        self.messages = []

    def notify(self, text):
        self.messages.append(text)


class PollerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.printer = Printer()
        self.addCleanup(self.printer.close)
        self.db = Database(os.path.join(self.tmp.name, "t.db"))
        self.db.add_machine(Machine(id="c1", name="Core One", type="3dprinter", api_host=self.printer.host,
                                    api_key="k", api_type="prusalink"))
        self.db.set_machine_pricing(MachinePricing(machine_id="c1", hourly_rate_euro=2.0))
        self.user = self.db.add_user(User(rfid_uid="AA", name="Test"))
        self.start_poller()

    def start_poller(self, **kwargs):
        self.telegram = Notifier()
        self.poller = MachinePoller(self.db, self.telegram, **kwargs)
        self.step("IDLE")

    def step(self, state=None, job_id=None, time=0):
        if state:
            self.printer.state, self.printer.job_id, self.printer.time = state, job_id, time
        self.poller.poll_all()

    def scan(self, authorized=True, user=None):
        return self.db.create_session(user or self.user, "c1", "AA", authorized=authorized)

    def expire_sessions(self):
        with self.db._connect() as conn:
            conn.execute("UPDATE sessions SET expires_at = '2000-01-01 00:00:00'")
            conn.commit()

    def statuses(self):
        return sorted(log.status for log in self.db.list_recent_logs())

    def balance(self):
        return self.db.get_user_by_id(self.user).balance_euro

    def test_authorized_print_is_billed_once(self):
        self.scan()
        self.step("PRINTING", 5, 10)
        self.step("PRINTING", 5, 3600)
        self.step("FINISHED")
        self.step("FINISHED")
        self.assertEqual(self.statuses(), ["completed"])
        self.assertEqual(self.balance(), -1.5)
        self.assertEqual(self.printer.deletes, [])

    def test_unauthorized_print_is_aborted(self):
        self.step("PRINTING", 5)
        self.assertEqual(self.printer.state, "STOPPED")
        self.assertEqual(self.printer.deletes, ["/api/v1/job/5"])
        self.step()
        self.assertEqual(self.statuses(), ["cancelled_unauthorized"])

    def test_failed_abort_is_retried(self):
        self.printer.fail_delete = 2
        self.step("PRINTING", 5)
        self.step()
        self.assertEqual(self.printer.state, "PRINTING")
        self.step()
        self.assertEqual(self.printer.state, "STOPPED")
        self.assertEqual(self.statuses(), ["cancelled_unauthorized"])
        self.assertEqual(len(self.telegram.messages), 2)

    def test_log_only_mode_never_aborts_and_accepts_late_scan(self):
        self.start_poller(abort_unauthorized=False)
        self.step("PRINTING", 5)
        self.step()
        self.assertEqual(self.printer.deletes, [])
        self.assertEqual(len(self.telegram.messages), 1)
        self.scan()
        self.step()
        self.step("FINISHED")
        self.assertEqual(self.statuses(), ["cancelled_unauthorized", "completed"])

    def test_rejected_card_does_not_authorize(self):
        self.scan(authorized=False)
        self.step("PRINTING", 5)
        self.assertEqual(self.printer.state, "STOPPED")

    def test_attention_busy_and_network_drop_keep_the_job(self):
        self.scan()
        self.step("PRINTING", 5, 100)
        self.expire_sessions()
        host = self.poller._clients["c1"].base_url
        for state in ("ATTENTION", "BUSY"):
            self.step(state, 5, 200)
            self.step("PRINTING", 5, 300)
        self.poller._clients["c1"].base_url = "http://127.0.0.1:1/api"
        self.step()
        self.poller._clients["c1"].base_url = host
        self.poller.refresh_clients()
        self.step("PRINTING", 5, 3600)
        self.assertEqual(self.statuses(), ["running"])
        self.step("FINISHED")
        self.assertEqual(self.statuses(), ["completed"])
        self.assertEqual(self.balance(), -1.5)
        self.assertEqual(self.printer.deletes, [])

    def test_attention_while_idle_is_no_job(self):
        self.step("ATTENTION", 5)
        self.assertEqual(self.statuses(), [])
        self.assertEqual(self.printer.deletes, [])

    def test_scan_during_print_does_not_leave_old_session_open(self):
        first = self.scan()
        self.step("PRINTING", 5, 100)
        self.scan(user=self.db.add_user(User(rfid_uid="BB", name="Next")))
        self.step("FINISHED")
        self.assertIsNone(self.db.get_session_by_id(first).job_id)

    def test_filament_data_does_not_break_job_end(self):
        self.scan()
        self.step("PRINTING", 5, 3600)
        self.poller._job_estimates["c1"] = 10000.0
        self.step("FINISHED")
        self.assertEqual(self.statuses(), ["completed"])
        self.assertEqual(self.balance(), -1.5)

    def test_progress_is_percent(self):
        self.scan()
        self.step("PRINTING", 5)
        self.assertEqual(self.poller.get_active_jobs()[0]["progress_percent"], 42.0)


class AppTest(unittest.TestCase):
    def make_app(self, **extra):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return self.make_app_in(tmp.name, **extra)

    def make_app_in(self, folder, **extra):
        settings = {"DATABASE_PATH": os.path.join(folder, "t.db"), "ADMIN_PASSWORD": "geheim", **extra}
        app = create_app(type("TestConfig", (), settings))

        def stop():
            if app.scheduler.running:
                app.scheduler.shutdown(wait=False)
            if hasattr(app.poller_lock, "close"):
                app.poller_lock.close()
        self.addCleanup(stop)
        return app

    @staticmethod
    def login(password="geheim"):
        return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}

    def test_every_route_needs_login_except_listed_ones(self):
        app = self.make_app(TERMINAL_TOKEN="t")
        client = app.test_client()
        open_routes = set()
        for rule in app.url_map.iter_rules():
            path = rule.rule.replace("<path:filename>", "app.js")
            for name in rule.arguments:
                path = path.replace(f"<int:{name}>", "1").replace(f"<{name}>", "x")
            for method in rule.methods - {"OPTIONS", "HEAD"}:
                if client.open(path, method=method, json={}).status_code != 401:
                    open_routes.add((method, rule.rule))
        self.assertEqual(open_routes, {("GET", "/api/v1/filaments")})

    def test_admin_login(self):
        client = self.make_app().test_client()
        self.assertEqual(client.get("/api/v1/users", headers=self.login("falsch")).status_code, 401)
        self.assertEqual(client.get("/api/v1/users", headers=self.login()).status_code, 200)
        self.assertEqual(client.get("/", headers=self.login()).status_code, 200)

    def test_locked_without_password(self):
        client = self.make_app(ADMIN_PASSWORD="").test_client()
        self.assertEqual(client.get("/api/v1/users", headers=self.login("")).status_code, 503)

    def test_terminal_token(self):
        body = {"terminal_id": "x"}
        self.assertEqual(self.make_app().test_client().post("/api/v1/register", json=body).status_code, 201)
        client = self.make_app(TERMINAL_TOKEN="t").test_client()
        self.assertEqual(client.post("/api/v1/register", json=body).status_code, 401)
        self.assertEqual(
            client.post("/api/v1/register", json=body, headers={"X-Terminal-Token": "t"}).status_code, 201)

    def test_only_one_poller_per_database(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        first, second = self.make_app_in(tmp.name), self.make_app_in(tmp.name)
        self.assertTrue(first.scheduler.running)
        self.assertFalse(second.scheduler.running)


if __name__ == "__main__":
    unittest.main()
