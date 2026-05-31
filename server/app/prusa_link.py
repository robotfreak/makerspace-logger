"""PrusaLink API client."""

import requests
from dataclasses import dataclass
from typing import Optional, Dict, Any

@dataclass
class PrinterStatus:
    state: str
    temp_nozzle: float = 0.0
    temp_bed: float = 0.0
    target_nozzle: float = 0.0
    target_bed: float = 0.0
    progress: Optional[float] = None
    time_printing: Optional[int] = None
    time_remaining: Optional[int] = None
    filename: Optional[str] = None
    job_id: Optional[int] = None
    job_start_timestamp: Optional[int] = None  # Unix timestamp when job started on printer
    filament_used_mm: Optional[float] = None

class PrusaLinkClient:
    def __init__(self, host: str, api_key: str, timeout: int = 5):
        self.base_url = f"http://{host}/api"
        self.headers = {"X-Api-Key": api_key}
        self.timeout = timeout
        self._last_error: Optional[str] = None
    
    def _request(self, method: str, endpoint: str, **kwargs) -> Any:
        url = f"{self.base_url}/{endpoint}"
        try:
            resp = requests.request(
                method, url, headers=self.headers,
                timeout=self.timeout, **kwargs
            )
            resp.raise_for_status()
            return resp.json() if resp.content else None
        except requests.exceptions.ConnectTimeout:
            self._last_error = "timeout"
            raise
        except requests.exceptions.ConnectionError:
            self._last_error = "connection_error"
            raise
        except requests.HTTPError as e:
            self._last_error = f"http_{e.response.status_code}"
            raise
    
    def get_status(self) -> PrinterStatus:
        data = self._request("GET", "v1/status")
        printer = data.get("printer", {})
        job = data.get("job", {})
        
        # Attempt to get filament used from telemetry
        filament_used = None
        try:
            telem = self._request("GET", "v1/telemetry")
            # Prusa firmware may expose filament_used differently
            filament_used = telem.get("filament_used")
            if filament_used is None:
                filament_used = telem.get("material")  # fallback
        except Exception:
            pass
        
        return PrinterStatus(
            state=printer.get("state", "UNKNOWN"),
            temp_nozzle=printer.get("temp_nozzle", 0.0),
            temp_bed=printer.get("temp_bed", 0.0),
            target_nozzle=printer.get("target_nozzle", 0.0),
            target_bed=printer.get("target_bed", 0.0),
            progress=job.get("progress"),
            time_printing=job.get("time_printing"),
            time_remaining=job.get("time_remaining"),
            filename=job.get("file", {}).get("display_name") if job.get("file") else None,
            job_id=job.get("id"),
            job_start_timestamp=job.get("start_timestamp"),  # may be present in newer firmware
            filament_used_mm=filament_used
        )
    
    def is_printing(self) -> bool:
        status = self.get_status()
        return status.state in ("PRINTING", "PAUSED")
    
    def has_active_job(self) -> bool:
        status = self.get_status()
        return status.state in ("PRINTING", "PAUSED", "FINISHED", "STOPPED")
    
    def abort_job(self) -> bool:
        """Abort the current job using OctoPrint-compatible endpoint.
        Falls back to DELETE /api/v1/job for Prusa-specific API."""
        # 1) Try OctoPrint-compatible endpoint first (Prusa Core One)
        try:
            url = f"http://{self.base_url.split('/')[-1]}/api/job"
            resp = requests.request(
                "POST", url,
                headers={**self.headers, "Content-Type": "application/json"},
                json={"command": "cancel"},
                timeout=self.timeout
            )
            if resp.status_code == 204:
                return True
        except Exception:
            pass
        
        # 2) Fallback: DELETE /api/v1/job (older PrusaLink API)
        try:
            self._request("DELETE", "v1/job")
            return True
        except requests.exceptions.HTTPError as e:
            if e.response and e.response.status_code == 409:  # No job running
                return False
            return False
        except Exception:
            return False
    
    def get_telemetry(self) -> Dict[str, Any]:
        return self._request("GET", "v1/telemetry") or {}
    
    @property
    def is_online(self) -> bool:
        try:
            self._request("GET", "v1/status")
            return True
        except Exception:
            return False

    # ── Filament estimate methods ──────────────────────────────────
    def get_job_info(self) -> Dict[str, Any]:
        """OctoPrint-compatible /api/job endpoint.
        Returns dict with 'job.file' and 'progress'."""
        url = f"http://{self.base_url.split('/')[-1]}/api/job"
        try:
            resp = requests.get(url, headers=self.headers, timeout=self.timeout)
            resp.raise_for_status()
            return resp.json() or {}
        except Exception:
            return {}

    def get_file_info(self, filename: str) -> Dict[str, Any]:
        """OctoPrint-compatible /api/files/local/{filename} endpoint.
        Returns dict with 'gcodeAnalysis' which may contain filament length."""
        safe_name = filename.replace(' ', '+')  # basic url encoding
        url = f"http://{self.base_url.split('/')[-1]}/api/files/local/{safe_name}"
        try:
            resp = requests.get(url, headers=self.headers, timeout=self.timeout)
            resp.raise_for_status()
            return resp.json() or {}
        except Exception:
            return {}

    def parse_gcode_filament_estimate(self, raw_gcode: str) -> Optional[float]:
        """Parse estimated filament length (mm) from GCODE comments.
        PrusaSlicer embeds comments like:
          ; filament used [mm] = 1234.56
          ; estimated printing time (normal mode) = 2h 15m
        Returns float in mm or None if not found."""
        import re
        # PrusaSlicer / Cura common patterns
        patterns = [
            r';\s*(?:total\s*)?filament\s*used\s*\[mm\]\s*=\s*([0-9]+\.?[0-9]*)',
            r';\s*FILAMENT_USED\s*=\s*([0-9]+\.?[0-9]*)',
            r';\s*Filament used:\s*([0-9]+\.?[0-9]*)\s*m',
        ]
        for pat in patterns:
            m = re.search(pat, raw_gcode, re.IGNORECASE)
            if m:
                val = float(m.group(1))
                # If pattern matched 'm' unit, convert to mm
                if 'm' in pat and 'mm' not in pat:
                    val *= 1000.0
                return val
        return None

    def estimate_filament_needed_mm(self, filename: str) -> Optional[float]:
        """Best-effort estimate of filament length (mm) for the given file.
        Tries:
          1) GCODE analysis endpoint (OctoPrint file info)
          2) Raw GCODE download + comment parsing
        """
        # 1) Try file metadata via /api/files/local
        file_info = self.get_file_info(filename)
        analysis = file_info.get('gcodeAnalysis', {})
        if analysis:
            # OctoPrint format: filament.tool0.length
            tool_data = analysis.get('filament', {})
            if tool_data:
                # Sum across all extruders
                total = sum(v.get('length', 0) for v in tool_data.values())
                if total > 0:
                    return float(total)
        # 2) Fallback: download raw GCODE and parse comments
        raw = self._download_gcode(filename)
        if raw:
            estimate = self.parse_gcode_filament_estimate(raw)
            if estimate and estimate > 0:
                return estimate
        return None

    def _download_gcode(self, filename: str) -> Optional[str]:
        """Download raw GCODE content from printer storage."""
        safe_name = filename.replace(' ', '+')
        url = f"http://{self.base_url.split('/')[-1]}/api/files/local/{safe_name}"
        try:
            # PrusaLink files endpoint supports ?download=1 for raw file
            resp = requests.get(f"{url}?download=1", headers=self.headers, timeout=30)
            resp.raise_for_status()
            return resp.text
        except Exception:
            return None

