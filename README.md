# 🔧 Makerspace Machine Logger

Distributed RFID-authenticated usage logging system for makerspace machines.

## Architecture

```
┌─────────────────────────────────────────┐
│    Server (any Linux host, LXC or VM)   │
│  ┌───────────────────────────────────┐  │
│  │   Makerspace Logger (Flask)       │  │
│  │   • SQLite DB + WAL mode          │  │
│  │   • REST API (for ESP32)          │  │
│  │   • PrusaLink polling             │  │
│  │   • Telegram notifications        │  │
│  │   • Web Dashboard                 │  │
│  └───────────────────────────────────┘  │
└─────────────────────────────────────────┘
            │
    ┌───────┴───────┐
    │               │
┌───▼────┐     ┌────▼────┐
│ESP32   │     │ESP32    │
│+RFID   │     │+RFID    │
│+E-Paper│     │+E-Paper │
│Core One│     │Laser    │
└────────┘     └─────────┘
    │               │
┌───▼───────────┐   │
│ Prusa Core One│   │ (manual API)
│ (PrusaLink)   │   │
└───────────────┘   └──────────────┘
                    │ Vinyl Plotter  │
                    └────────────────┘
```

## Betrieb ohne Docker

| Dienst | Üblicher systemd-Name | Start |
|---|---|---|
| Flask Server :8080 | `makerspace-logger.service` | `server/run_flask_8080.py` |
| USB-Serial-Bridge | `usb-serial-bridge.service` | `server/usb_serial_bridge.py` |

Beide Skripte finden ihre Dateien relativ zum eigenen Ordner. Die Datenbank ist `server/data/makerspace.db`, in `.env`
mit `DATABASE_PATH` änderbar.

Die Firmware liegt als **Git-Submodule** in `esp32-firmware/` (eigene Historie,
URL `./esp32-firmware`). Nach Klon des Root-Repos: `git submodule update --init`.

**Verbindung Terminal ↔ Server:** Normal ist **WLAN**, die Terminals sprechen den Server direkt an.
Für Orte ohne brauchbares WLAN (z. B. Messen, Client-Isolation) gibt es **USB-Serial**: Der Python-Proxy
`server/usb_serial_bridge.py` liest den seriellen Port (automatisch erkannt, sonst `--port`) und reicht an
`localhost:8080/api/v1` durch. Umschalten: `USE_USB_SERIAL` in `esp32-firmware/.env` auf `0` (WLAN, Standard)
oder `1` (USB) setzen und neu flashen.

**Offener Punkt:** RFID-Scan-Loop über die Brücke (Karte scannen → `/scan` → Server-Log
→ DB-Eintrag) — noch nicht live verifiziert.

## Quick Start

### 1. Deploy the server

```bash
# On any Debian/Ubuntu machine, VM or LXC container

apt update && apt install -y git docker.io docker-compose

# Clone repo
git clone https://github.com/robotfreak/makerspace-logger.git
cd makerspace-logger

# Configure
cp .env.example .env
nano .env  # Add Telegram bot token, admin chat ID and ADMIN_PASSWORD

# Start
docker-compose up -d --build
```

### 2. Configure Telegram Bot

1. Message [@BotFather](https://t.me/BotFather) on Telegram
2. Create a new bot (`/newbot`) and copy the token
3. Send `/start` to your new bot
4. Get your chat ID: `https://api.telegram.org/bot<TOKEN>/getUpdates`
5. Add both to `.env`

### 3. Register Your Prusa Core One

Open the dashboard at `http://<server-ip>:5000`

1. Click **+ Add Machine**
2. Fill in:
   - **ID:** `prusacoreone_01`
   - **Name:** `Prusa Core One`
   - **Type:** `3D Printer`
   - **API Host:** Printer's IP address
   - **API Key:** From printer Settings → Network → API Key
   - **API Type:** `prusalink`
3. Click Save

### 4. Flash ESP32 Terminal

#### Hardware
- ESP32-S3-DevKitC-1
- PN532 NFC module (I2C)
- Waveshare 2.9" e-Paper display

#### Wiring
| PN532 | ESP32-S3 |
|-------|----------|
| VCC   | 3.3V     |
| GND   | GND      |
| SDA   | GPIO 8   |
| SCL   | GPIO 9   |
| IRQ   | GPIO 4   |

#### Build & Flash
```bash
cd esp32-firmware
cp .env.example .env
nano .env  # WiFi, API_BASE_URL (http://<server>:8080/api/v1); USE_USB_SERIAL=1 for the USB bridge
pio run --target upload
```

#### Provisioning
All terminals run the same firmware. What a terminal does depends on its machine and its settings.

1. Power on the ESP32. It creates its own token, registers with the server and shows a code.
2. On dashboard → **Terminals**, click **Einrichten** on the new terminal. If the code is the same, click
   **Ja, freigeben**.
3. Select the machine, check the connected hardware and save. The terminal takes over the config within 30 seconds.

| Machine type | Default hardware | Behaviour |
|---|---|---|
| 3D printer | filament scale | session for the printer, weighing of spools |
| Vinyl plotter | relay, current sensor | card switches the power on, 5 s without current end the usage |
| Laser | relay, current sensor | same, but 60 s without current, so that pauses do not cut the power |

Calibration (dashboard → **Einrichten**, the terminal sends its raw values every 30 seconds):

- **Scale:** first save the empty scale as zero, then put a known weight on it and let the factor be calculated.
- **Current sensor (DC):** take over the value while the machine is off. Then look at the value while it runs and
  set the threshold clearly below the difference.

### 5. Register a User

1. On dashboard → **Users** → **Register User**
2. Enter name, click **Capture**
3. Scan the RFID card on any terminal
4. Enter the UID shown on the terminal display
5. Click Save

### 6. Test

**Authorized print:**
1. Scan your card on the terminal near the Core One
2. Dashboard shows "Session started" ✅
3. Start a print from PrusaSlicer or PrusaConnect
4. Watch the dashboard → job appears as "running"
5. When done: Telegram notification with duration and filament

**Unauthorized print:**
1. Do NOT scan any card
2. Start a print from PrusaSlicer
3. Server detects it within ~6 seconds and **ABORTS** the job
4. Dashboard shows job as "cancelled_unauthorized"
5. Telegram alert received

## API Reference

### `POST /api/v1/scan`
Called by ESP32 when a card is scanned.

```json
{
  "machine_id": "prusacoreone_01",
  "rfid_uid": "A1B2C3D4"
}
```

Response:
```json
{
  "authorized": true,
  "user_name": "Peter",
  "expires_at": "2025-04-27T14:35:00"
}
```

### `POST /api/v1/terminal/register`
Called by ESP32 on boot.

```json
{
  "terminal_id": "terminal_abc123"
}
```

### `GET /api/v1/terminal/config?terminal_id=abc123`
ESP32 polls this for its machine assignment.

### `POST /api/v1/usage/start` / `POST /api/v1/usage/end`
For machines without network APIs (laser, plotter), the ESP32 calls these manually.

## Dashboard Features

- **Stats cards:** Jobs, hours, unauthorized attempts (7 days)
- **Machines table:** Online/offline status, API config
- **Recent activity:** Live feed of scans & prints
- **User management:** Register, deactivate RFID cards
- **Filament labels:** "🏷 Label" in the filament list opens the spool in
  [Labelwerk](https://github.com/robotfreak/labelwerk) (`/labelwerk/filament/<id>`) and prints it on a
  Phomemo label printer. Set `LABELWERK_URL` if Labelwerk does not run on `http://localhost:8765`.
  Labelwerk can also list all spools via `GET /api/v1/filaments`.
- **Terminals:** Approve new ESP32s, assign them to machines, set hardware and calibration, block them

## Database

SQLite with WAL mode enabled. Data persisted in `./data/makerspace.db`.

For **multi-server setups** or heavy loads, switch to PostgreSQL by:
1. Setting `DATABASE_PATH` to a `postgresql://` URI
2. Adding `psycopg2-binary` to `requirements.txt`

## Security Notes

- Dashboard and admin API need a login: user `admin`, password `ADMIN_PASSWORD` from `.env`.
  Without a password both stay locked.
- Every terminal has its own token. It creates it at the first start, keeps it in flash and sends it as
  `X-Terminal-Token` together with `X-Terminal-Id`. The server stores only a hash. A terminal works after its
  approval in the dashboard, only for its assigned machine, and can be blocked there.
- Terminals with old firmware still work: with the shared `TERMINAL_TOKEN`, or without any check if it is empty.
  This stays a way in for others too. Once all terminals are updated and approved, set
  `TERMINAL_OWN_TOKEN_ONLY=true` in the server's `.env` and restart.
- Update order: server (and `usb_serial_bridge.py`) first, then flash the terminals. A flashed terminal has to be
  approved once, until then it rejects cards.
- Over plain HTTP the token can be read by anyone who can sniff the WiFi.
- `GET /api/v1/filaments` stays open so that Labelwerk can read the spool list.
- Set `ABORT_UNAUTHORIZED=false` for a trial phase that only logs and reports.
- Run exactly one gunicorn worker. The printer poller runs inside the app process.

- PrusaLink API key must not be exposed publicly
- ESP32 → server communication runs over local network
- Consider adding HTTPS reverse proxy (nginx + Let's Encrypt) if exposing dashboard externally
- `.env` contains secrets — never commit it

## Troubleshooting

### ESP32 not registering
```
Check WiFi credentials in `esp32-firmware/.env`
Verify server is reachable: curl http://SERVER:5000/api/v1/machines
Check container network: docker exec makerspace-logger ip addr
```

### Unauthorized prints not being aborted
```
Verify PrusaLink API: curl -H "X-Api-Key: KEY" http://PRINTER_IP/api/v1/status
Check server logs: docker logs -f makerspace-logger
```

### Database locked
```
SQLite WAL mode is enabled by default. If you see DB locks,
ensure only one process accesses the DB file.
```

## Hardware BOM (per terminal)

| Item | Est. Cost |
|------|----------|
| ESP32-S3-DevKitC-1 | €8 |
| PN532 NFC Module | €6 |
| Waveshare 2.9" e-Paper | €15 |
| USB-C Cable + PSU | €5 |
| 3D-printed enclosure | €2 |
| **Total** | **~€36** |

## License

MIT — built by makers, for makers.
