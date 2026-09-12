# Makerspace Terminal — Kurzanleitung

## Vorbereitung

- Terminal mit USB-C-Strom versorgen
- Warten bis Display "BEREIT" zeigt (ca. 10 Sek. nach dem Einschalten)

---

## 1. Mitgliedskarte scannen (Maschinennutzung)

```
Karte an das NFC-Feld halten → "OK" ertönt → Maschine freigeschaltet
```

| Anzeige | Bedeutung |
|---------|-----------|
| **Name + Guthaben** | Freigabe erfolgt, 5 Minuten gültig |
| **"GAST" + Betrag** | Gastkarte erkannt |
| **"GESPERT"** | Karte deaktiviert oder Guthaben zu niedrig |
| **"UNBEKANNT"** | Karte nicht im System → Admin kontaktieren |

> 💡 Die Maschine startet erst, wenn der Druck-/Plot-Job über das jeweilige Gerät gestartet wird. Das Terminal gibt nur die Freigabe.

---

## 2. Filament-Spule wiegen

```
Neue oder bestehende Spule auf die Waage legen
```

| Anzeige | Bedeutung |
|---------|-----------|
| **"WAGEN" + Gramm | Live-Anzeige, Werte zappeln noch |
| **"WAGEN [STABIL]"** | Gewicht stabilisiert sich |
| **"GEWICHT" + Gramm + grün** | Endgewicht erkannt (3 Sek. stabil) |
| **"Sync OK"** (nur seriell) | Automatisch an Server übertragen |

### Ablauf

1. **Spule auflegen** → Terminal erkennt Gewicht > 5g
2. **Warten bis "STABIL"** erscheint (±1g für 3 Sekunden)
3. **"GEWICHT" erscheint** (grün, 5 Sekunden sichtbar)
4. **Spule entnehmen** → Terminal springt auf "BEREIT"

### Was passiert im Hintergrund

- Das Gewicht wird automatisch in die Datenbank übertragen
- SpoolMan (und damit der K1-Drucker) sieht sofort den neuen Restwert
- Kein manuelles Eintippen nötig

---

## 3. Neue Spule registrieren

```
Wiegen → Anzeige "GEWICHT" → NFC-Tag anlegen → Admin verknüpft Tag in Dashboard
```

> Neue Spulen müssen einmalig im Dashboard mit einem NFC-Tag verknüpft werden (`+ Add Filament`). Danach funktioniert das automatische Wiegen.

---

## 4. Display-Farben

| Farbe | Status |
|-------|--------|
| **Blau** | Bereit / Idle |
| **Grün** | Autorisiert / Gewicht OK |
| **Gelb** | Warnung (z. B. niedriges Filament) |
| **Rot** | Abgelehnt / Fehler |
| **Orange blinkend** | Bitte Spule auflegen |

---

## 5. Probleme

| Problem | Lösung |
|---------|--------|
| Display bleibt dunkel | Strom prüfen (USB-C muss fest sitzen) |
| Waage zappelt stark | Keine Kabel auf der Waage liegen lassen |
| NFC reagiert nicht | Tag genauer über die Mitte halten |
| "Sync ERR" | WLAN prüfen, nach 5 Sek. erneut wiegen |

---

## Zusammenhang: Terminal → Server → SpoolMan → K1

```
┌──────────┐   POST /filament/weight   ┌──────────┐
│ Terminal │ ────────────────────────→ │  Server  │
│  (Waage) │                           │  (Pi500) │
└──────────┘                           └────┬─────┘
                                            │
                                            ▼
                                      ┌──────────┐
                                      │ SpoolMan │
                                      │ (Docker) │
                                      └────┬─────┘
                                           │
                                           ▼
                                     ┌──────────┐
                                     │  K1 (Klipper) │
                                     │   Fluidd    │
                                     └──────────┘
```

> Nach dem Wiegen ist der Wert **sofort** in SpoolMan und im K1 sichtbar. Kein manueller Zwischenschritt nötig.
