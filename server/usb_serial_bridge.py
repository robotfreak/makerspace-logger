#!/usr/bin/env python3
"""
USB Serial Bridge: ESP32 Terminal <-> Makerspace Logger Server

Reads REQ:{json} lines from the ESP32 over USB serial,
forwards them as HTTP requests to the Flask server on localhost:8080,
and sends back RES:{json} responses.

Protocol:
  ESP32 → Host: REQ:{"m":"POST","e":"/scan","b":"{...}"}\n
  Host → ESP32: RES:{"s":200,"b":"{...}"}\n

Usage:
  python3 usb_serial_bridge.py [--port /dev/ttyUSB0] [--baud 115200] [--server http://localhost:8080]
"""

import serial
import json
import requests
import argparse
import sys
import time
import os

def find_esp32_port():
    """Try common ESP32 USB-CDC / CH340 / CP2102 device names."""
    candidates = []
    for prefix in ["/dev/ttyUSB", "/dev/ttyACM"]:
        for i in range(5):
            p = f"{prefix}{i}"
            if os.path.exists(p):
                candidates.append(p)
    return candidates

def main():
    parser = argparse.ArgumentParser(description="USB Serial Bridge for Makerspace Logger Terminal")
    parser.add_argument("--port", default=None, help="Serial port (e.g. /dev/ttyUSB0)")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate")
    parser.add_argument("--server", default="http://localhost:8080", help="Flask server URL")
    parser.add_argument("--api-prefix", default="/api/v1", help="API prefix")
    args = parser.parse_args()
    
    headers = {"Content-Type": "application/json"}
    if os.environ.get("TERMINAL_TOKEN"):
        headers["X-Terminal-Token"] = os.environ["TERMINAL_TOKEN"]

    # Find port
    port = args.port
    if not port:
        candidates = find_esp32_port()
        if not candidates:
            print("[BRIDGE] No serial ports found!", file=sys.stderr)
            sys.exit(1)
        port = candidates[0]
        print(f"[BRIDGE] Auto-detected port: {port}")

    print(f"[BRIDGE] Connecting to {port} @ {args.baud} baud...")
    print(f"[BRIDGE] Server: {args.server}{args.api_prefix}")

    # Connect with retry
    while True:
        try:
            ser = serial.Serial(port, baudrate=args.baud, timeout=1.0)
            break
        except serial.SerialException as e:
            print(f"[BRIDGE] Cannot open {port}: {e}, retrying in 3s...", file=sys.stderr)
            time.sleep(3)

    print(f"[BRIDGE] Connected! Waiting for ESP32 requests...")
    print(f"[BRIDGE] Send Ctrl+C to stop.\n")

    buffer = b""
    request_count = 0

    while True:
        try:
            data = ser.read(1024)
            if not data:
                continue

            buffer += data

            # Process complete lines
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                line = line.decode("utf-8", errors="replace").strip()

                if not line:
                    continue

                # Skip debug/log lines
                if not line.startswith("REQ:"):
                    # Print non-REQ lines as debug (for monitoring)
                    if line.startswith("[") or line.startswith("{"):
                        print(f"  [ESP32] {line}")
                    continue

                request_count += 1
                req_json = line[4:]  # strip "REQ:"
                try:
                    req = json.loads(req_json)
                except json.JSONDecodeError as e:
                    print(f"  [ERROR] Bad JSON: {e}")
                    continue

                # Token of the terminal, if it has its own. Taken out before anything is printed.
                token, terminal_id = req.pop("t", None), req.pop("id", None)
                req_headers = dict(headers)
                if token and terminal_id:
                    req_headers["X-Terminal-Id"] = terminal_id
                    req_headers["X-Terminal-Token"] = token
                print(f"\n[{request_count}] REQ: {json.dumps(req)[:200]}")

                method = req.get("m", "GET")
                endpoint = req.get("e", "")
                body = req.get("b", "")

                # Build full URL
                url = f"{args.server}{args.api_prefix}{endpoint}"

                # Make HTTP request
                try:
                    if method == "GET":
                        resp = requests.get(url, headers=req_headers, timeout=10)
                    elif method == "POST":
                        resp = requests.post(url, json=json.loads(body) if body else {},
                                           headers=req_headers,
                                           timeout=10)
                    else:
                        resp = requests.request(method, url, data=body,
                                               headers=req_headers,
                                               timeout=10)

                    status = resp.status_code
                    resp_body = resp.text

                    print(f"  → {method} {endpoint} → {status}")
                    if status in (200, 201, 403):
                        print(f"  ← {resp_body[:200]}")
                    else:
                        print(f"  ← ERROR {status}: {resp_body[:200]}")

                except requests.exceptions.RequestException as e:
                    print(f"  [HTTP ERROR] {e}")
                    status = 0
                    resp_body = json.dumps({"error": "bridge_http_error", "detail": str(e)})

                # Send response back to ESP32
                res_obj = {"s": status, "b": resp_body}
                if "i" in req:  # request id, lets the terminal discard late answers
                    res_obj["i"] = req["i"]
                res_str = "RES:" + json.dumps(res_obj) + "\n"
                ser.write(res_str.encode("utf-8"))
                ser.flush()

        except serial.SerialException as e:
            print(f"\n[BRIDGE] Serial error: {e}")
            print("[BRIDGE] Reconnecting in 3s...")
            time.sleep(3)
            try:
                ser.close()
            except:
                pass
            while True:
                try:
                    ser = serial.Serial(port, baudrate=args.baud, timeout=1.0)
                    print("[BRIDGE] Reconnected!")
                    buffer = b""
                    break
                except serial.SerialException:
                    time.sleep(3)

        except KeyboardInterrupt:
            print("\n[BRIDGE] Shutting down...")
            ser.close()
            sys.exit(0)

if __name__ == "__main__":
    main()