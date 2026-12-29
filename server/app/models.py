"""Dataclasses for Makerspace Logger models."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Dict, Any, ClassVar

@dataclass
class User:
    id: Optional[int] = None
    rfid_uid: str = ""
    name: str = ""
    email: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    is_active: bool = True
    created_at: Optional[datetime] = None
    balance_euro: float = 0.00
    credit_limit_euro: float = 20.00
    discount_percent: float = 25.0
    billing_mode: str = "credit"  # "credit" | "prepaid"

@dataclass
class Machine:
    id: str = ""           # e.g. "prusacoreone_01"
    name: str = ""
    type: str = ""         # "3dprinter", "laser", "plotter", "cnc"
    location: str = ""
    api_host: Optional[str] = None
    api_key: Optional[str] = None
    api_type: str = "none"  # "prusalink", "octoprint", "none"
    last_filament_id: Optional[int] = None  # last active filament for 3D printers
    is_active: bool = True

@dataclass
class Session:
    id: Optional[int] = None
    user_id: int = 0
    machine_id: str = ""
    rfid_uid: str = ""
    scanned_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    authorized: bool = True
    guest_card_id: Optional[int] = None
    job_id: Optional[int] = None          # PrusaLink job id during active print
    job_started_at: Optional[datetime] = None  # When job started (from printer)
    filament_id: Optional[int] = None      # ID of filament scanned for this session

@dataclass
class UsageLog:
    id: Optional[int] = None
    session_id: Optional[int] = None
    user_id: Optional[int] = None
    machine_id: str = ""
    started_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    status: str = ""       # "completed", "cancelled_unauthorized", "failed", "user_cancelled", "running"
    duration_seconds: Optional[int] = None
    metadata: Optional[Dict[str, Any]] = None
    guest_card_id: Optional[int] = None
    sheets_count: Optional[int] = None  # For flat_per_sheet pricing mode
    filament_id: Optional[int] = None    # ID of filament used in the print

@dataclass
class Terminal:
    id: str = ""           # terminal_id (e.g. MAC address)
    machine_id: Optional[str] = None
    status: str = "unprovisioned"  # "unprovisioned", "active", "blocked"
    last_seen: Optional[datetime] = None
    ip_address: Optional[str] = None
    token_hash: Optional[str] = None     # approved token (SHA-256)
    pending_hash: Optional[str] = None   # token waiting for approval in the dashboard
    settings: Dict[str, Any] = field(default_factory=dict)  # see terminal_settings.py

@dataclass
class GuestCard:
    id: Optional[int] = None
    rfid_uid: str = ""
    balance_euro: float = 0.00
    name: Optional[str] = None
    note: Optional[str] = None
    is_active: bool = True
    created_at: Optional[datetime] = None

@dataclass
class MachinePricing:
    machine_id: str = ""
    pricing_mode: str = "flat_hourly"  # "flat_hourly" | "time_and_material" | "flat_per_sheet"
    hourly_rate_euro: float = 0.00
    material_rate_per_gram_euro: float = 0.00
    sheet_rate_euro: float = 0.00
    minimum_balance_euro: float = 0.00
    currency: str = "EUR"

@dataclass
class GuestTransaction:
    id: Optional[int] = None
    guest_card_id: int = 0
    machine_id: str = ""
    usage_log_id: Optional[int] = None
    type: str = ""  # "debit" | "credit" | "refund"
    amount_euro: float = 0.00
    balance_after_euro: float = 0.00
    description: Optional[str] = None
    created_at: Optional[datetime] = None

@dataclass
class Filament:
    id: Optional[int] = None
    tag_uid: str = ""
    brand: Optional[str] = None
    material: str = "PLA"
    color_name: Optional[str] = None
    color_hex: Optional[str] = None
    nozzle_temp_c: int = 210
    bed_temp_c: int = 60
    spool_weight_g: int = 1000
    remaining_g: Optional[float] = None
    diameter_mm: float = 1.75
    notes: Optional[str] = None
    is_active: bool = True
    created_at: Optional[datetime] = None
    spoolman_spool_id: Optional[int] = None

    # Material density map  (g/cm³)  — used to compute length from weight
    _DENSITY: ClassVar[Dict[str, float]] = {
        "PLA": 1.24,
        "PETG": 1.27,
        "ABS": 1.04,
        "ASA": 1.07,
        "TPU": 1.21,
        "NYLON": 1.14,
        "PC": 1.20,
        "WOOD": 1.30,
        "METAL_FILL": 1.90,
        "CARBON_FILL": 1.35,
    }

    @property
    def remaining_m(self) -> Optional[float]:
        """Convert remaining grams to approximate meters."""
        if self.remaining_g is None:
            return None
        density = self._DENSITY.get(self.material.upper(), 1.24)  # default PLA
        r_cm = (self.diameter_mm / 2.0) / 10.0  # radius in cm
        cross_section_cm2 = 3.14159265 * (r_cm ** 2)
        volume_per_m_cm3 = cross_section_cm2 * 100.0  # 1 m = 100 cm
        mass_per_m_g = volume_per_m_cm3 * density
        if mass_per_m_g <= 0:
            return 0.0
        return round(self.remaining_g / mass_per_m_g, 0)

    @property
    def grams_per_meter(self) -> float:
        """Approximate grams per meter of filament at current diameter."""
        density = self.density_g_per_cm3
        r_cm = (self.diameter_mm / 2.0) / 10.0
        cross_section_cm2 = 3.14159265 * (r_cm ** 2)
        volume_per_m_cm3 = cross_section_cm2 * 100.0
        return round(volume_per_m_cm3 * density, 3)

    @property
    def density_g_per_cm3(self) -> float:
        return self._DENSITY.get(self.material.upper(), 1.24)

