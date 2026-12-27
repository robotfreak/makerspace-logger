"""Background polling of machines with PrusaLink APIs."""

import threading
import time
from datetime import datetime
from typing import Dict, Optional
from app.prusa_link import PrusaLinkClient, PrinterStatus
from app.database import Database

class MachinePoller:
    """Polls all active machines, enforces authorization, manages session lifecycle."""
    
    def __init__(self, db: Database, telegram, abort_unauthorized: bool = True):
        self.db = db
        self.abort_unauthorized = abort_unauthorized  # False = only log and notify
        self.telegram = telegram
        self._clients: Dict[str, PrusaLinkClient] = {}
        self._last_state: Dict[str, str] = {}      # machine_id -> printer state
        self._last_job_id: Dict[str, Optional[int]] = {}  # machine_id -> job_id
        self._active: Dict[str, bool] = {}         # machine_id -> print in progress
        self._unauthorized: Dict[str, dict] = {}   # machine_id -> {log_id, job_id, stopped}
        self._last_print_time: Dict[str, int] = {}  # machine_id -> last reported time_printing
        self._running_logs: Dict[str, int] = {}    # machine_id -> log_id
        self._last_status: Dict[str, Optional[PrinterStatus]] = {}
        self._job_estimates: Dict[str, Optional[float]] = {}  # machine_id -> estimated filament mm
        self._lock = threading.Lock()
        self._init_clients()
    
    def _init_clients(self):
        """Initialize PrusaLink clients for 3D printers."""
        machines = self.db.list_machines()
        for m in machines:
            if m.api_type == 'prusalink' and m.api_host and m.is_active:
                self._clients[m.id] = PrusaLinkClient(m.api_host, m.api_key or '')
                self._last_state[m.id] = "UNKNOWN"
                self._last_job_id[m.id] = None
    
    def poll_all(self):
        """Poll all configured machines. Called by APScheduler every 3s."""
        for machine_id, client in list(self._clients.items()):
            try:
                self._poll_machine(machine_id, client)
            except Exception as e:
                print(f"[POLLER] Error polling {machine_id}: {e}")
    
    def _poll_machine(self, machine_id: str, client: PrusaLinkClient):
        try:
            status = client.get_status()
        except Exception as e:
            prev_state = self._last_state.get(machine_id, "UNKNOWN")
            if prev_state != "OFFLINE":
                self._last_state[machine_id] = "OFFLINE"
                print(f"[POLLER] {machine_id} is offline")
            return
        
        prev_job_id = self._last_job_id.get(machine_id)
        self._last_state[machine_id] = status.state
        if status.job_id is not None:
            self._last_job_id[machine_id] = status.job_id
        self._last_status[machine_id] = status  # Store for active jobs API
        
        # Offline phases do not touch _active, so a network drop is not a job end.
        was_printing = self._active.get(machine_id, False)
        if status.state in ("ATTENTION", "BUSY"):
            # Waiting for the user (e.g. filament change) or crash recovery: neither start nor end.
            is_printing = was_printing
        else:
            is_printing = status.state in ("PRINTING", "PAUSED")
        self._active[machine_id] = is_printing
        if is_printing and status.time_printing:
            self._last_print_time[machine_id] = status.time_printing
        
        # ── CASE 1: Job just started ────────────────────────────────────
        if is_printing and not was_printing:
            self._on_job_started(machine_id, client, status)
        
        # ── CASE 2: Job running, check for job ID change (new unauthorized job) ──
        elif is_printing and machine_id in self._unauthorized:
            self._on_unauthorized_running(machine_id, client, status)
        
        elif is_printing and was_printing:
            self._on_job_running(machine_id, status, prev_job_id)
        
        # ── CASE 3: Job ended ───────────────────────────────────────────
        elif not is_printing and was_printing:
            self._unauthorized.pop(machine_id, None)
            self._on_job_ended(machine_id, client, status)
        
        # ── CASE 4: Idle with stale session ──────────────────────────────
        # If session has job_id but printer is idle, clean it up
        elif status.state in ("IDLE", "READY"):
            session = self.db.get_active_session(machine_id)
            if session and session.job_id is not None:
                print(f"[POLLER] {machine_id} idle but session has stale job_id={session.job_id}, clearing")
                self.db.end_session_job(session.id)
    
    def _on_job_started(self, machine_id: str, client: PrusaLinkClient, status: PrinterStatus):
        """Handle new print detection."""
        self._last_print_time[machine_id] = status.time_printing or 0
        session = self.db.get_active_session(machine_id)
        
        # ── Unauthorized: no active session ─────────────────────────────
        if not session:
            print(f"[POLLER] Unauthorized print on {machine_id}: {status.filename}.")
            stopped = self.abort_unauthorized and client.abort_job(status.job_id)
            
            log_id = self.db.start_usage_log(
                machine_id=machine_id,
                status='cancelled_unauthorized'
            )
            self.db.end_usage_log(log_id, 'cancelled_unauthorized', 0, {"aborted": stopped})
            self._unauthorized[machine_id] = {
                "log_id": log_id, "job_id": status.job_id, "stopped": stopped
            }
            
            if not self.abort_unauthorized:
                result = "👀 log only, not aborted"
            else:
                result = "✅ aborted" if stopped else "❌ abort failed, retrying"
            self.telegram.notify(
                f"🚫 *Unauthorized print on {machine_id}*\n"
                f"File: `{status.filename or 'unknown'}`\n"
                f"{result}"
            )
            return
        
        # ── Session exists — bind this job to it ────────────────────────
        # Extend session: while job runs, it never expires
        self.db.extend_session_for_job(session.id, status.job_id, duration_seconds=86400)
        
        # Create usage log
        user = self.db.get_user_by_id(session.user_id) if session.user_id else None
        guest_card = self.db.get_guest_card_by_id(session.guest_card_id) if session.guest_card_id else None
        filament = self.db.get_filament_by_id(session.filament_id) if session.filament_id else None

        # ── Pre-flight filament check ──────────────────────────────────
        filament_warning = ""
        estimated_need_mm = None
        if filament and status.filename:
            try:
                estimated_need_mm = client.estimate_filament_needed_mm(status.filename)
                if estimated_need_mm:
                    remaining_mm = filament.remaining_m * 1000.0
                    buffer_factor = 1.2  # 20% safety buffer
                    if remaining_mm < estimated_need_mm * buffer_factor:
                        short_pct = (1 - (remaining_mm / estimated_need_mm)) * 100
                        filament_warning = (
                            f"\n\n⚠️ *FILAMENT WARNUNG*\n"
                            f"Geschätzter Bedarf: {estimated_need_mm/1000:.1f}m\n"
                            f"Auf Spule verfügbar: {remaining_mm/1000:.1f}m\n"
                            f"Möglicherweise zu knapp (ca. {short_pct:.0f}% zu wenig)!"
                        )
                        print(f"[POLLER] Filament warning for {machine_id}: need ~{estimated_need_mm/1000:.1f}m, have {remaining_mm/1000:.1f}m")
            except Exception as e:
                print(f"[POLLER] Filament estimate error for {status.filename}: {e}")

        log_id = self.db.start_usage_log(
            machine_id=machine_id,
            session_id=session.id,
            user_id=session.user_id,
            status='running',
            guest_card_id=guest_card.id if guest_card else None,
            filament_id=session.filament_id
        )
        self._running_logs[machine_id] = log_id
        self._job_estimates[machine_id] = estimated_need_mm  # store for fallback at job end

        who = user.name if user else (guest_card.name if guest_card else 'unknown')
        filament_str = f" | Filament: {filament.brand} {filament.color_name} ({filament.material})" if filament else ""
        print(f"[POLLER] Authorized print on {machine_id} by {who}, job_id={status.job_id}{filament_str}")
        self.telegram.notify(
            f"🖨️ *Print started* on {machine_id}\n"
            f"User: {who}{filament_str}\n"
            f"File: `{status.filename or 'unknown'}`"
            + filament_warning
        )
    
    def _on_unauthorized_running(self, machine_id: str, client: PrusaLinkClient, status: PrinterStatus):
        """Unauthorized print is still running: accept a late scan, otherwise retry the abort."""
        entry = self._unauthorized[machine_id]
        same_job = status.job_id in (None, entry["job_id"])
        if entry["stopped"] and same_job:
            return  # Printer accepted the abort and is winding down
        
        if not same_job or self.db.get_active_session(machine_id):
            del self._unauthorized[machine_id]
            self._on_job_started(machine_id, client, status)
            return
        
        if self.abort_unauthorized and client.abort_job(status.job_id):
            entry["stopped"] = True
            self.db.end_usage_log(entry["log_id"], 'cancelled_unauthorized', 0, {"aborted": True})
            self.telegram.notify(f"🚫 *Unauthorized print on {machine_id}*\n✅ aborted after retry")
    
    def _on_job_running(self, machine_id: str, status: PrinterStatus, prev_job_id: Optional[int]):
        """Detect job ID change during an ongoing print (new unauthorized job sneaked in)."""
        if status.job_id is None or prev_job_id is None or status.job_id == prev_job_id:
            return  # Same job or no job ID available
        
        # Job ID changed! Someone started a new job without new auth
        print(f"[POLLER] Job ID changed on {machine_id}: {prev_job_id} -> {status.job_id}. Unauthorized!")
        
        # We can't easily abort mid-print safely, but we log it
        log_id = self._running_logs.get(machine_id)
        if log_id:
            # Mark the running log as cancelled_unauthorized
            duration = status.time_printing or 0
            self.db.end_usage_log(log_id, 'cancelled_unauthorized', duration)
            
            # Start a new unauthorized log for the new job
            new_log = self.db.start_usage_log(machine_id=machine_id, status='cancelled_unauthorized')
            self.db.end_usage_log(new_log, 'cancelled_unauthorized', 0)
            self._running_logs[machine_id] = new_log
        
        self.telegram.notify(
            f"⚠️ *Job swap detected on {machine_id}*\n"
            f"Old job: {prev_job_id}, New: {status.job_id}\n"
            f"Previous print logged as unauthorized"
        )
    
    def _on_job_ended(self, machine_id: str, client: PrusaLinkClient, status: PrinterStatus):
        """Handle print completion."""
        log_id = self._running_logs.get(machine_id)
        if not log_id:
            print(f"[POLLER] Job ended on {machine_id} but no running log found")
            return
        
        log = self.db.get_usage_log_by_id(log_id)
        if not log:
            print(f"[POLLER] Job ended on {machine_id} but log {log_id} not found")
            del self._running_logs[machine_id]
            return
        
        filament = self.db.get_filament_by_id(log.filament_id) if log.filament_id else None
        
        # The printer drops the job data once it is finished, so use the last time it reported.
        last_print_time = self._last_print_time.pop(machine_id, 0)
        duration = status.time_printing or last_print_time
        if duration == 0 and log.started_at:
            duration = int((datetime.now() - log.started_at).total_seconds())
        
        # Determine final status
        if status.state == "FINISHED":
            final_status = "completed"
        elif status.state == "STOPPED":
            final_status = "user_cancelled"
        else:
            final_status = "failed"
        
        # Build metadata
        meta = {
            "filename": status.filename,
            "temp_nozzle": status.temp_nozzle,
            "temp_bed": status.temp_bed,
            "progress": status.progress,
        }
        if status.filament_used_mm:
            meta["filament_used_mm"] = status.filament_used_mm
            meta["filament_used_m"] = status.filament_used_mm / 1000.0
            # Use material-specific g/m density (PLA ~3.0, PETG ~3.1, ABS ~2.5)
            g_per_m = filament.grams_per_meter if filament else 2.5
            meta["filament_used_g"] = (status.filament_used_mm / 1000.0) * g_per_m
        else:
            # Fallback: use pre-flight estimate if telemetry didn't report filament used
            estimated_mm = self._job_estimates.get(machine_id)
            if estimated_mm:
                meta["filament_used_mm_fallback"] = estimated_mm
                meta["filament_used_m"] = estimated_mm / 1000.0
                g_per_m = filament.grams_per_meter if filament else 2.5
                meta["filament_used_g"] = (estimated_mm / 1000.0) * g_per_m
                print(f"[POLLER] No telemetry filament data for {machine_id}, using estimate: {estimated_mm/1000:.1f}m")
        # clear stored estimate
        self._job_estimates.pop(machine_id, None)

        # Attach filament info to metadata for easy querying
        if filament:
            meta["filament"] = {
                "id": filament.id,
                "material": filament.material,
                "brand": filament.brand,
                "color_name": filament.color_name,
                "color_hex": filament.color_hex,
                "tag_uid": filament.tag_uid
            }
        
        self.db.end_usage_log(log_id, final_status, duration, meta)
        
        # ── Deduct filament usage ───────────────────────────────────────
        if log.filament_id and meta and meta.get("filament_used_g", 0) > 0:
            used_g = meta["filament_used_g"]
            self.db.update_filament_remaining(log.filament_id, -used_g)
            remaining = self.db.get_filament_by_id(log.filament_id)
            if remaining:
                meta["filament_remaining_g"] = remaining.remaining_g
                meta["filament_remaining_m"] = remaining.remaining_m
                print(f"[POLLER] Filament {remaining.tag_uid}: -{used_g:.1f}g, remaining: {remaining.remaining_g:.1f}g")
        
        # ── Debit guest card or member if applicable ───────────────────
        cost = 0.0
        charged_user = None
        if final_status == "completed":
            if log.guest_card_id:
                cost = self._debit_guest_card(log.guest_card_id, machine_id, log_id, duration, meta)
            elif log.user_id:
                cost = self._debit_member(log.user_id, machine_id, log_id, duration, meta)
                charged_user = self.db.get_user_by_id(log.user_id)
        
        # ── End session job, shorten expiry back to 5 min ──────────────
        # Use the session of this job: someone else may have scanned in the meantime.
        if log.session_id:
            self.db.end_session_job(log.session_id)
        
        # ── Notify ──────────────────────────────────────────────────────
        who = "unknown"
        if log.user_id:
            u = self.db.get_user_by_id(log.user_id)
            who = u.name if u else "unknown"
        elif log.guest_card_id:
            g = self.db.get_guest_card_by_id(log.guest_card_id)
            who = (g.name if g else "unknown") + (f" (€{g.balance_euro:.2f})" if g else "")
        
        cost_str = f"\nCost: €{cost:.2f}" if cost > 0 else ""
        if charged_user:
            cost_str += f" (discount: {charged_user.discount_percent}%"
            cost_str += f", balance: €{charged_user.balance_euro:.2f})"
        
        # Build filament notification string
        filament_notify = ""
        if status.filament_used_mm:
            filament_notify = f"\nFilament: {status.filament_used_mm:.1f}mm"
        if meta and meta.get("filament_used_g", 0) > 0:
            filament_notify += f" (-{meta['filament_used_g']:.1f}g used)"
        if meta and meta.get("filament_remaining_g") is not None:
            filament_notify += f"\nRemaining: {meta['filament_remaining_g']:.0f}g ≈ {meta['filament_remaining_m']:.0f}m"

        self.telegram.notify(
            f"{'✅' if final_status == 'completed' else '⚠️'} "
            f"*Print {final_status}* on {machine_id}\n"
            f"User: {who}\n"
            f"File: `{status.filename or 'unknown'}`\n"
            f"Duration: {duration // 60}m {duration % 60}s"
            + filament_notify
            + cost_str
        )
        
        del self._running_logs[machine_id]
    
    def _debit_guest_card(self, guest_card_id: int, machine_id: str, usage_log_id: int,
                          duration: int, meta: dict) -> float:
        """Debit guest card and return cost."""
        pricing = self.db.get_machine_pricing(machine_id)
        if not pricing:
            return 0.0
        
        cost = self._calculate_cost(pricing, duration, meta)
        if cost <= 0:
            return 0.0
        
        updated = self.db.update_guest_card_balance(
            card_id=guest_card_id,
            delta_euro=-cost,
            machine_id=machine_id,
            usage_log_id=usage_log_id,
            tx_type="debit",
            description=f"Print on {machine_id}"
        )
        if updated:
            print(f"[POLLER] Guest charge: €{cost:.2f} for {machine_id}, remaining: €{updated.balance_euro:.2f}")
        return cost
    
    def _debit_member(self, user_id: int, machine_id: str, usage_log_id: int,
                     duration: int, meta: dict) -> float:
        """Debit member account and return cost. Returns cost after discount."""
        user = self.db.get_user_by_id(user_id)
        if not user:
            return 0.0
        
        pricing = self.db.get_machine_pricing(machine_id)
        if not pricing:
            return 0.0
        
        # Calculate cost with member discount
        discount = user.discount_percent or 0.0
        raw_cost = self._calculate_cost(pricing, duration, meta)
        if raw_cost <= 0:
            return 0.0
        
        cost = round(raw_cost * (1 - discount / 100.0), 2)
        if cost <= 0:
            return 0.0
        
        # Check prepaid mode with insufficient balance
        if user.billing_mode == "prepaid":
            if user.balance_euro < pricing.minimum_balance_euro:
                self.telegram.notify(
                    f"⚠️ *Prepaid member insufficient balance* on {machine_id}\n"
                    f"User: {user.name}\n"
                    f"Balance: €{user.balance_euro:.2f} needed €{pricing.minimum_balance_euro:.2f}\n"
                    f"Print was not charged."
                )
                return 0.0
        
        updated = self.db.update_user_balance(user_id, delta_euro=-cost)
        if updated:
            print(f"[POLLER] Member charge: €{cost:.2f} (discount {discount}%) for {machine_id}, "
                  f"balance: €{updated.balance_euro:.2f}")
            # Alert if credit limit exceeded
            if user.billing_mode == "credit" and updated.balance_euro < -abs(updated.credit_limit_euro):
                self.telegram.notify(
                    f"🚨 *Credit limit exceeded*\n"
                    f"User: {user.name}\n"
                    f"Balance: €{updated.balance_euro:.2f}\n"
                    f"Credit limit: €{updated.credit_limit_euro:.2f}\n"
                    f"Please top up!"
                )
        return cost
    
    def _calculate_cost(self, pricing, duration: int, meta: dict = None, sheets_count: int = None) -> float:
        """Calculate usage cost in EUR. Supports flat_hourly, time_and_material, flat_per_sheet."""
        cost = 0.0
        
        if pricing.pricing_mode == "flat_per_sheet":
            sheets = sheets_count or (meta and meta.get("sheets_count", 1)) or 1
            cost = sheets * pricing.sheet_rate_euro
            return round(cost, 2)
        
        hours = duration / 3600.0
        cost += hours * pricing.hourly_rate_euro
        
        if pricing.pricing_mode == "time_and_material" and meta:
            filament_m = meta.get("filament_used_m", 0)
            grams = filament_m * 2.5
            cost += grams * pricing.material_rate_per_gram_euro
        
        return round(cost, 2)
    
    def get_active_jobs(self):
        """Return list of currently running prints for dashboard."""
        jobs = []
        for machine_id, status in self._last_status.items():
            if not status:
                continue
            if not self._active.get(machine_id):
                continue
            
            # Find session and user/card info
            session = self.db.get_active_session(machine_id)
            user_name = None
            guest_card_id = None
            if session:
                user = self.db.get_user_by_id(session.user_id) if session.user_id else None
                guest = self.db.get_guest_card_by_id(session.guest_card_id) if session.guest_card_id else None
                user_name = user.name if user else (guest.name if guest else session.rfid_uid)
                guest_card_id = session.guest_card_id
            
            # Calculate time elapsed
            elapsed = status.time_printing or 0
            remaining = status.time_remaining
            progress = status.progress or 0.0
            
            machine = self.db.get_machine(machine_id)
            
            jobs.append({
                "machine_id": machine_id,
                "machine_name": machine.name if machine else machine_id,
                "state": status.state,  # PRINTING or PAUSED
                "filename": status.filename,
                "user_name": user_name or "Unknown",
                "guest_card_id": guest_card_id,
                "progress_percent": round(progress, 1),
                "elapsed_seconds": elapsed,
                "remaining_seconds": remaining,
                "temp_nozzle": status.temp_nozzle,
                "temp_bed": status.temp_bed,
                "filament_used_mm": status.filament_used_mm,
            })
        return jobs
    
    def refresh_clients(self):
        """Reload clients from DB (call after machine config changes)."""
        with self._lock:
            self._clients.clear()
            self._init_clients()
