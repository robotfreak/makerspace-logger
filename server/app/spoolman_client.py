"""SpoolMan API client for syncing filaments from Makerspace Logger.

SpoolMan data model:
  Vendor  = Hersteller/Marke ("Prusament")
  Filament = Material-Vorlage ("PLA Galaxy Black", d=1.75mm, density=1.24)
  Spool = Physische Spule mit Gewicht, NFC-Tag, etc.

Our DB 'filaments' maps to SpoolMan 'Spool'.
We auto-create matching 'Vendor' and 'Filament' objects as needed.
"""

import requests
import logging
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)

SPOOLMAN_BASE_URL = "http://localhost:7912"
TIMEOUT = 5

# ── Vendors ──────────────────────────────────────────────

def list_vendors() -> List[Dict[str, Any]]:
    r = requests.get(f"{SPOOLMAN_BASE_URL}/api/v1/vendor", timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def get_vendor_by_name(name: str) -> Optional[Dict[str, Any]]:
    for v in list_vendors():
        if v.get("name", "").lower() == name.lower():
            return v
    return None

def create_vendor(name: str) -> Dict[str, Any]:
    r = requests.post(
        f"{SPOOLMAN_BASE_URL}/api/v1/vendor",
        json={"name": name},
        timeout=TIMEOUT
    )
    r.raise_for_status()
    logger.info(f"[SpoolMan] Created vendor: {name} (id={r.json().get('id')})")
    return r.json()

def get_or_create_vendor(name: str) -> Dict[str, Any]:
    v = get_vendor_by_name(name)
    if v:
        return v
    return create_vendor(name)

# ── Filaments (Materialvorlagen) ──────────────────────────

def list_filaments() -> List[Dict[str, Any]]:
    r = requests.get(f"{SPOOLMAN_BASE_URL}/api/v1/filament", timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def find_filament(vendor_id: int, material: str, color_name: str,
                  diameter: float = 1.75) -> Optional[Dict[str, Any]]:
    """Match by vendor + material + color name + diameter."""
    for f in list_filaments():
        if (f.get("vendor_id") == vendor_id and
            f.get("material", "").lower() == material.lower() and
            f.get("name", "").lower() == color_name.lower() and
            abs(f.get("diameter", 0) - diameter) < 0.1):
            return f
    return None

def _material_density(material: str) -> float:
    densities = {
        "PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07,
        "TPU": 1.21, "NYLON": 1.14, "PC": 1.20, "WOOD": 1.30,
    }
    return densities.get(material.upper(), 1.24)

def create_filament(vendor_id: int, material: str, color_name: str,
                    color_hex: Optional[str], diameter: float = 1.75) -> Dict[str, Any]:
    payload = {
        "name": color_name,
        "vendor_id": vendor_id,
        "material": material.upper(),
        "density": _material_density(material),
        "diameter": diameter,
        "weight": 1000,          # default net filament weight
        "spool_weight": 200,     # generic empty spool weight
        "color_hex": color_hex or "000000"
    }
    r = requests.post(
        f"{SPOOLMAN_BASE_URL}/api/v1/filament",
        json=payload,
        timeout=TIMEOUT
    )
    r.raise_for_status()
    logger.info(f"[SpoolMan] Created filament: {material} {color_name} (id={r.json().get('id')})")
    return r.json()

def get_or_create_filament(vendor_id: int, material: str, color_name: str,
                           color_hex: Optional[str], diameter: float = 1.75) -> Dict[str, Any]:
    f = find_filament(vendor_id, material, color_name, diameter)
    if f:
        return f
    return create_filament(vendor_id, material, color_name, color_hex, diameter)

# ── Spools (physische Spulen) ───────────────────────────

def list_spools() -> List[Dict[str, Any]]:
    r = requests.get(f"{SPOOLMAN_BASE_URL}/api/v1/spool", timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

def get_spool(spool_id: int) -> Optional[Dict[str, Any]]:
    r = requests.get(f"{SPOOLMAN_BASE_URL}/api/v1/spool/{spool_id}", timeout=TIMEOUT)
    if r.status_code == 200:
        return r.json()
    return None

def find_spool_by_tag_uid(tag_uid: str) -> Optional[Dict[str, Any]]:
    """Search spools by NFC tag UID stored in comment."""
    search_term = f"NFC:{tag_uid}"
    for s in list_spools():
        comment = s.get("comment", "") or ""
        if search_term in comment or tag_uid.upper() in comment:
            return s
    return None

def create_spool(filament_id: int, tag_uid: str,
                 initial_weight: int = 1000,
                 spool_weight: int = 200,
                 remaining_weight: Optional[float] = None,
                 comment: str = "") -> Dict[str, Any]:
    if remaining_weight is None:
        remaining_weight = initial_weight
    payload = {
        "filament_id": filament_id,
        "initial_weight": initial_weight,
        "spool_weight": spool_weight,
        "remaining_weight": remaining_weight,
        "comment": f"NFC:{tag_uid} {comment}".strip(),
    }
    r = requests.post(
        f"{SPOOLMAN_BASE_URL}/api/v1/spool",
        json=payload,
        timeout=TIMEOUT
    )
    r.raise_for_status()
    logger.info(f"[SpoolMan] Created spool for NFC:{tag_uid} (id={r.json().get('id')})")
    return r.json()

def update_spool_weight(spool_id: int, remaining_weight: float) -> Optional[Dict[str, Any]]:
    r = requests.patch(
        f"{SPOOLMAN_BASE_URL}/api/v1/spool/{spool_id}",
        json={"remaining_weight": remaining_weight},
        timeout=TIMEOUT
    )
    if r.status_code in (200, 204):
        logger.info(f"[SpoolMan] Updated spool {spool_id} remaining_weight={remaining_weight:.0f}g")
        return r.json() if r.content else None
    logger.warning(f"[SpoolMan] Failed to update spool {spool_id}: HTTP {r.status_code}")
    return None

def update_spool_comment(spool_id: int, tag_uid: str, comment: str = "") -> Optional[Dict[str, Any]]:
    r = requests.patch(
        f"{SPOOLMAN_BASE_URL}/api/v1/spool/{spool_id}",
        json={"comment": f"NFC:{tag_uid} {comment}".strip()},
        timeout=TIMEOUT
    )
    if r.status_code in (200, 204):
        return r.json() if r.content else None
    return None

def delete_spool(spool_id: int) -> bool:
    r = requests.delete(f"{SPOOLMAN_BASE_URL}/api/v1/spool/{spool_id}", timeout=TIMEOUT)
    if r.status_code in (200, 204):
        logger.info(f"[SpoolMan] Deleted spool {spool_id}")
        return True
    logger.warning(f"[SpoolMan] Failed to delete spool {spool_id}: HTTP {r.status_code}")
    return False

# ── High-level sync functions ─────────────────────────────

def sync_filament(db_filament: 'Filament') -> Optional[Dict[str, Any]]:
    """Sync a Makerspace Logger Filament to SpoolMan Spool.
    Returns the SpoolMan spool dict, or None if sync disabled.
    """
    from app.database import Database  # late import
    
    # Check if sync is globally enabled
    if not hasattr(sync_filament, '_enabled'):
        sync_filament._enabled = True
    if not sync_filament._enabled:
        return None

    try:
        # 1. Get or create Vendor (brand)
        brand = db_filament.brand or "Generic"
        vendor = get_or_create_vendor(brand)
        vendor_id = vendor["id"]

        # 2. Get or create Filament (material template)
        color_name = db_filament.color_name or "Unknown"
        filament = get_or_create_filament(
            vendor_id=vendor_id,
            material=db_filament.material,
            color_name=color_name,
            color_hex=db_filament.color_hex,
            diameter=db_filament.diameter_mm or 1.75
        )
        filament_id = filament["id"]

        # 3. Find existing spool by NFC tag
        tag_uid = db_filament.tag_uid.upper()
        existing = find_spool_by_tag_uid(tag_uid)

        remaining_weight = db_filament.remaining_g if db_filament.remaining_g is not None else 1000

        if existing:
            update_spool_weight(existing["id"], remaining_weight)
            # Also update comment if tag changed
            return get_spool(existing["id"])

        # 4. Create new spool
        initial_weight = db_filament.spool_weight_g or 1000
        spool_weight = db_filament.spool_weight_g - initial_weight if db_filament.spool_weight_g and initial_weight else 200
        if spool_weight <= 0:
            spool_weight = 200

        notes = db_filament.notes or ""
        spool = create_spool(
            filament_id=filament_id,
            tag_uid=tag_uid,
            initial_weight=initial_weight,
            spool_weight=spool_weight,
            remaining_weight=remaining_weight,
            comment=notes
        )

        # Store SpoolMan spool_id in our DB (via external_id pattern)
        # We'll update the filament record with the spoolman_spool_id
        try:
            db = Database()
            db._exec_raw(
                "UPDATE filaments SET notes = ? WHERE id = ?",
                (f"[SM:{spool['id']}] {notes}".strip(), db_filament.id)
            )
        except Exception:
            pass

        return spool

    except requests.exceptions.ConnectionError:
        logger.warning("[SpoolMan] Connection refused. Is SpoolMan running?")
        return None
    except Exception as e:
        logger.error(f"[SpoolMan] Sync error: {e}")
        return None


def sync_weight_change(tag_uid: str, new_remaining_g: float) -> Optional[Dict[str, Any]]:
    """Update SpoolMan spool weight after terminal weighing.
    Called from the weighing endpoint or scan handler.
    """
    if not getattr(sync_filament, '_enabled', True):
        return None
    try:
        tag_uid = tag_uid.upper()
        existing = find_spool_by_tag_uid(tag_uid)
        if existing:
            update_spool_weight(existing["id"], new_remaining_g)
            return get_spool(existing["id"])
        # Not found in SpoolMan — maybe hasn't been synced yet
        logger.warning(f"[SpoolMan] Spool not found for NFC:{tag_uid}")
        return None
    except requests.exceptions.ConnectionError:
        logger.warning("[SpoolMan] Connection refused during weight sync.")
        return None
    except Exception as e:
        logger.error(f"[SpoolMan] Weight sync error: {e}")
        return None


def enable_sync(enabled: bool = True):
    """Toggle SpoolMan sync globally."""
    sync_filament._enabled = enabled
    sync_weight_change._enabled = enabled
    logger.info(f"[SpoolMan] Sync {'enabled' if enabled else 'disabled'}")


def is_sync_enabled() -> bool:
    return getattr(sync_filament, '_enabled', True)


def health_check() -> bool:
    try:
        r = requests.get(f"{SPOOLMAN_BASE_URL}/api/v1/filament", timeout=TIMEOUT)
        return r.status_code == 200
    except Exception:
        return False
