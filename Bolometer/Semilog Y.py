# -*- coding: utf-8 -*-
"""
Created on Thu Oct 16 09:19:59 2025

@author: cgeiger
"""

#!/usr/bin/env python3
"""
Omega CN740 temperature controller — simple Modbus RTU helper

Features
- Connects to a CN740 over RS‑485 (Modbus RTU) using minimalmodbus
- Set the temperature setpoint (SP)
- Read the current process value (PV)
- Log PV (and SP) to a CSV at a fixed interval
- Basic auto-retry and clear error messages

IMPORTANT — Register addresses & scaling
The CN740 can be configured for different units (°C/°F) and decimal places.
Register maps also vary by model/firmware. **Update the register addresses
below to match your unit’s Modbus map.** Check the CN740 manual.

Typical patterns (examples only — verify for your device!):
- Process Value (PV):        holding register 100 (0-based) or 101 (1-based)
- Setpoint (SP):             holding register 0 or 1
- Decimal places (scaling):  many devices use 1 decimal place => value 235 = 23.5°C

By default we assume 1 decimal place. Adjust DECIMALS if needed.

CLI examples
------------
On Windows with your ULinx adapter on **COM5**:

# Set SP to 37.5°C on COM5
python omega_cn740_modbus_logger.py set --port COM5 --slave 1 --sp 37.5

# Log PV every 2 seconds for 10 minutes to log.csv
python omega_cn740_modbus_logger.py log --port COM5 --slave 1 \
    --interval 2 --duration 600 --csv log.csv

# If your registers differ:
python omega_cn740_modbus_logger.py set --port COM5 --slave 3 \
    --sp 50.0 --sp-register 0 --pv-register 100 --decimals 1

Dependencies
------------
    pip install minimalmodbus pyserial

------------
    pip install minimalmodbus pyserial

Wiring/serial settings (typical defaults — confirm on your unit):
- RS‑485 2‑wire (A/B) with a USB‑RS485 adapter (e.g., ULinx USPTL4‑LS)
- 9600 baud, 8 data bits, no parity, 1 stop bit (8N1)
- Modbus RTU, slave address as configured on CN740
- **Windows COM ports**: Use names like `COM5` (your adapter is recognized as COM5)
 (typical defaults — confirm on your unit):
- RS‑485 2‑wire (A/B) with a USB‑RS485 adapter
- 9600 baud, 8 data bits, no parity, 1 stop bit (8N1)
- Modbus RTU, slave address as configured on CN740

"""
from __future__ import annotations

import argparse
import csv
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from typing import Optional

import minimalmodbus
import serial
import requests


class CN740:
    def __init__(
        self,
        port: str,
        slave: int,
        baudrate: int = 9600,
        bytesize: int = 8,
        parity: str = serial.PARITY_NONE,
        stopbits: int = 1,
        timeout: float = 0.5,
        pv_register: int = 100,
        sp_register: int = 0,
        decimals: int = 1,
        debug: bool = False,
    ) -> None:
        """Create a connection to the controller.

        Args:
            port: Serial port name (e.g., 'COM3' or '/dev/ttyUSB0').
            slave: Modbus slave address of the CN740 (1–247).
            baudrate/bytesize/parity/stopbits: Serial settings.
            timeout: Serial timeout in seconds.
            pv_register: Holding register address of PV (0-based).
            sp_register: Holding register address of SP (0-based).
            decimals: Number of decimals used by the device values.
            debug: If True, enable minimalmodbus debug prints.
        """
        self.instrument = minimalmodbus.Instrument(port, slave)
        self.instrument.serial.baudrate = baudrate
        self.instrument.serial.bytesize = bytesize
        self.instrument.serial.parity = parity
        self.instrument.serial.stopbits = stopbits
        self.instrument.serial.timeout = timeout
        self.instrument.mode = minimalmodbus.MODE_RTU
        self.instrument.clear_buffers_before_each_transaction = True
        self.instrument.close_port_after_each_call = False
        minimalmodbus.CLOSE_PORT_AFTER_EACH_CALL = False
        minimalmodbus.BAUDRATE = baudrate
        self.debug = debug
        minimalmodbus.CLOSE_PORT_AFTER_EACH_CALL = False
        minimalmodbus.TIMEOUT = timeout
        minimalmodbus._print_out = print if debug else lambda *_args, **_kwargs: None

        # Registers & scaling
        self.pv_register = pv_register
        self.sp_register = sp_register
        self.decimals = decimals

    # ----- Low-level helpers -----
    def _read_reg(self, reg: int, decimals: int | None = None) -> float:
        dec = self.decimals if decimals is None else decimals
        return self.instrument.read_register(reg, dec, functioncode=3, signed=False)

    def _write_reg(self, reg: int, value: float, decimals: int | None = None) -> None:
        dec = self.decimals if decimals is None else decimals
        self.instrument.write_register(reg, value, decimals=dec, functioncode=6, signed=False)

    # ----- High-level API -----
    def get_pv(self) -> float:
        """Read process value (PV) in engineering units (e.g., °C)."""
        return float(self._read_reg(self.pv_register))

    def get_sp(self) -> float:
        """Read setpoint (SP) in engineering units."""
        return float(self._read_reg(self.sp_register))

    def set_sp(self, value: float) -> None:
        """Write setpoint (SP)."""
        self._write_reg(self.sp_register, value)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Omega CN740 Modbus helper + GitHub repo initializer (Spyder-friendly)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_conn_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--port", required=True, help="Serial port (e.g. COM5 or /dev/ttyUSB0)")
        sp.add_argument("--slave", type=int, required=True, help="Modbus slave address (1-247)")
        sp.add_argument("--baudrate", type=int, default=9600)
        sp.add_argument("--bytesize", type=int, default=8)
        sp.add_argument("--parity", default="N", choices=["N", "E", "O"], help="Parity")
        sp.add_argument("--stopbits", type=int, default=1)
        sp.add_argument("--timeout", type=float, default=0.5)
        sp.add_argument("--pv-register", type=int, default=100, help="PV holding register (0-based)")
        sp.add_argument("--sp-register", type=int, default=0, help="SP holding register (0-based)")
        sp.add_argument("--decimals", type=int, default=1, help="Number of decimals for PV/SP")
        sp.add_argument("--debug", action="store_true")

    # set command
    sp_set = sub.add_parser("set", help="Set setpoint temperature")
    add_conn_args(sp_set)
    sp_set.add_argument("--sp", type=float, required=True, help="Setpoint value (engineering units)")

    # read command
    sp_read = sub.add_parser("read", help="Read current PV and SP once")
    add_conn_args(sp_read)

    # log command
    sp_log = sub.add_parser("log", help="Log PV (+SP) to CSV at an interval")
    add_conn_args(sp_log)
    sp_log.add_argument("--interval", type=float, default=1.0, help="Seconds between reads")
    durgrp = sp_log.add_mutually_exclusive_group(required=True)
    durgrp.add_argument("--duration", type=float, help="Total seconds to run")
    durgrp.add_argument("--count", type=int, help="Number of samples to record")
    sp_log.add_argument("--csv", required=True, help="Output CSV path")
    sp_log.add_argument("--append", action="store_true", help="Append if file exists")

    # scan command
    sp_scan = sub.add_parser("scan", help="Probe slave IDs and common PV registers")
    add_conn_args(sp_scan)
    sp_scan.add_argument("--slave-start", type=int, default=1, help="First slave ID to try")
    sp_scan.add_argument("--slave-end", type=int, default=8, help="Last slave ID to try")

    # initrepo command
    sp_repo = sub.add_parser("initrepo", help="Initialize local Git repo and push to GitHub (for Codex/ChatGPT)")
    sp_repo.add_argument("--repo-name", required=True, help="GitHub repository name")
    sp_repo.add_argument("--description", default="CN740 control and logging in Python", help="GitHub repo description")
    sp_repo.add_argument("--private", action="store_true", help="Create as a private repository")
    sp_repo.add_argument("--github-username", required=True, help="Your GitHub username (for remote URL)")
    sp_repo.add_argument("--token-env", default="GITHUB_TOKEN", help="Env var name holding a GitHub token")
    sp_repo.add_argument("--default-branch", default="main")
    sp_repo.add_argument("--skip-push", action="store_true", help="Initialize locally only (no GitHub push)")

    return p.parse_args(argv)




def build_device(ns: argparse.Namespace) -> CN740:
    parity_map = {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD}
    return CN740(
        port=ns.port,
        slave=ns.slave,
        baudrate=ns.baudrate,
        bytesize=ns.bytesize,
        parity=parity_map[ns.parity],
        stopbits=ns.stopbits,
        timeout=ns.timeout,
        pv_register=ns.pv_register,
        sp_register=ns.sp_register,
        decimals=ns.decimals,
        debug=ns.debug,
    )


def cmd_set(ns: argparse.Namespace) -> int:
    dev = build_device(ns)
    try:
        dev.set_sp(ns.sp)
        current_sp = dev.get_sp()
        print(f"SP written: requested {ns.sp} -> readback {current_sp}")
        return 0
    except (IOError, ValueError, minimalmodbus.NoResponseError) as e:
        print(f"ERROR: failed to set SP — {e}", file=sys.stderr)
        return 2


def cmd_read(ns: argparse.Namespace) -> int:
    dev = build_device(ns)
    try:
        pv = dev.get_pv()
        sp = dev.get_sp()
        print(f"PV={pv}, SP={sp}")
        return 0
    except (IOError, ValueError, minimalmodbus.NoResponseError) as e:
        print(f"ERROR: read failed — {e}", file=sys.stderr)
        return 2


def cmd_log(ns: argparse.Namespace) -> int:
    dev = build_device(ns)
    interval = max(0.05, float(ns.interval))

    # Determine stop condition
    if ns.duration is not None:
        stop_time = datetime.now() + timedelta(seconds=float(ns.duration))
        samples_remaining: Optional[int] = None
    else:
        stop_time = None
        samples_remaining = int(ns.count)

    mode = "a" if ns.append else "w"
    wrote_header = False

    try:
        with open(ns.csv, mode, newline="") as f:
            writer = csv.writer(f)
            if not ns.append or f.tell() == 0:
                writer.writerow(["timestamp_iso", "pv", "sp"])  # header
                wrote_header = True

            while True:
                try:
                    pv = dev.get_pv()
                    sp = dev.get_sp()
                    writer.writerow([datetime.now().isoformat(), pv, sp])
                    f.flush()
                except (IOError, ValueError, minimalmodbus.NoResponseError) as e:
                    # Log error row with NaNs so you can see gaps
                    writer.writerow([datetime.now().isoformat(), "nan", "nan"])
                    f.flush()
                    print(f"WARN: read error — {e}")

                # Stop conditions
                if stop_time is not None and datetime.now() >= stop_time:
                    break
                if samples_remaining is not None:
                    samples_remaining -= 1
                    if samples_remaining <= 0:
                        break

                time.sleep(interval)
        print(f"Logged to {ns.csv}")
        return 0
    except KeyboardInterrupt:
        print("Interrupted. CSV closed.")
        return 130
    except OSError as e:
        if not wrote_header:
            print("ERROR: could not open CSV for writing —", e, file=sys.stderr)
        else:
            print("ERROR: CSV write failed —", e, file=sys.stderr)
        return 3


def cmd_scan(ns: argparse.Namespace) -> int:
    """Scan a range of slave IDs and common PV registers to help identify settings.

    This is a best‑effort helper — consult your CN740 manual for definitive addresses.
    """
    # Build a temporary device with provided serial params; we'll vary slave IDs
    parity_map = {"N": serial.PARITY_NONE, "E": serial.PARITY_EVEN, "O": serial.PARITY_ODD}

    pv_candidates = [100, 101, 0, 1, 200]  # 0-based guesses — adjust as needed
    decimals_to_try = [1, 0]
    slave_start = getattr(ns, "slave_start", 1)
    slave_end = getattr(ns, "slave_end", 8)

    print(f"Scanning slave IDs {slave_start}..{slave_end} on {ns.port} at {ns.baudrate} baud...")
    found = False
    for addr in range(slave_start, slave_end + 1):
        instr = minimalmodbus.Instrument(ns.port, addr)
        instr.serial.baudrate = ns.baudrate
        instr.serial.bytesize = ns.bytesize
        instr.serial.parity = parity_map[ns.parity]
        instr.serial.stopbits = ns.stopbits
        instr.serial.timeout = ns.timeout
        instr.mode = minimalmodbus.MODE_RTU
        instr.clear_buffers_before_each_transaction = True
        try:
            # Try reading a holding register we expect to be PV
            for reg in pv_candidates:
                for dec in decimals_to_try:
                    try:
                        val = instr.read_register(reg, dec, functioncode=3, signed=False)
                        # Heuristic sanity check: temperature in -50..300
                        if -50 <= val <= 300:
                            print(f"Possible device at slave {addr}: PV reg {reg}, decimals {dec}, value={val}")
                            found = True
                            raise StopIteration
                    except (IOError, ValueError, minimalmodbus.NoResponseError):
                        continue
        except StopIteration:
            continue
        except minimalmodbus.NoResponseError:
            continue
        except Exception as e:
            print(f"Slave {addr}: error during scan — {e}")
    if not found:
        print("No candidates found. Check wiring, termination, and slave/baud settings.")
        return 1
    return 0

PY_GITIGNORE = """# Python
__pycache__/
*.py[cod]
*$py.class

# Virtual envs
.venv/
venv/
ENV/

# IDEs
.vscode/
.idea/

# OS
.DS_Store
Thumbs.db

# Logs / artifacts
*.log
*.csv
*.tmp

# Spyder
.spyproject/
"""

README_TMPL = """# {name}

{desc}

## Quick start (Windows + Spyder)
```bash
# create venv (optional)
python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt

# Example: read once on COM5, slave 1
python omega_cn740_modbus_logger.py read --port COM5 --slave 1

# Log for 10 minutes every 2s
python omega_cn740_modbus_logger.py log --port COM5 --slave 1 --interval 2 --duration 600 --csv log.csv
```

## Commands
- `set` — write setpoint
- `read` — read PV/SP once
- `log` — CSV logger
- `scan` — probe slave IDs/registers
- `initrepo` — initialize local Git and (optionally) create/push to GitHub
"""

REQS = """minimalmodbus
pyserial
requests
"""


def run(cmd: list[str]) -> None:
    print("$", " ".join(cmd))
    subprocess.check_call(cmd)


def create_or_update(path: str, content: str) -> None:
    if os.path.exists(path):
        return
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def init_repo(ns: argparse.Namespace) -> int:
    # Ensure git is available
    try:
        subprocess.check_output(["git", "--version"])  # noqa: S603
    except Exception:
        print("ERROR: git is not installed or not on PATH.")
        return 1

    # Create helpful files if missing
    create_or_update(".gitignore", PY_GITIGNORE)
    create_or_update("requirements.txt", REQS)
    create_or_update("README.md", README_TMPL.format(name=ns.repo_name, desc=ns.description))

    # Initialize local repo
    if not os.path.isdir(".git"):
        run(["git", "init"])  # noqa: S603
    run(["git", "add", "."])  # noqa: S603
    run(["git", "commit", "-m", "Initial commit: CN740 control + logger"])  # noqa: S603
    run(["git", "branch", "-M", ns.default_branch])  # noqa: S603

    if ns.skip_push:
        print("Local repo initialized. Skipping GitHub push as requested.")
        return 0

    token = os.environ.get(ns.token_env)
    if not token:
        print(f"ERROR: Environment variable {ns.token_env} not set with a GitHub token.")
        print("Create a classic PAT with 'repo' scope or a fine-grained PAT and set it, e.g.:")
        print(f"  setx {ns.token_env} YOUR_TOKEN_HERE  # then restart Spyder")
        return 2

    # Create GitHub repo via API
    api = "https://api.github.com/user/repos"
    headers = {"Authorization": f"token {token}", "Accept": "application/vnd.github+json"}
    payload = {"name": ns.repo_name, "description": ns.description, "private": bool(ns.private)}

    try:
        r = requests.post(api, headers=headers, json=payload, timeout=15)
        if r.status_code == 201:
            print("Created GitHub repo.")
        elif r.status_code == 422 and "already exists" in r.text:
            print("GitHub repo already exists — continuing.")
        elif r.status_code == 401:
            print("ERROR: Unauthorized. Check token scopes and value.")
            return 3
        else:
            print(f"ERROR: GitHub API response {r.status_code}: {r.text}")
            return 3
    except requests.RequestException as e:
        print(f"ERROR: Failed to call GitHub API — {e}")
        return 3

    remote_https = f"https://github.com/{ns.github_username}/{ns.repo_name}.git"
    # Set remote (idempotent)
    try:
        run(["git", "remote", "remove", "origin"])  # noqa: S603
    except subprocess.CalledProcessError:
        pass  # no existing remote
    run(["git", "remote", "add", "origin", remote_https])  # noqa: S603
    run(["git", "push", "-u", "origin", ns.default_branch])  # noqa: S603

    print("All set — repository pushed to GitHub and ready for Codex/ChatGPT integration.")
    return 0


CMD_TABLE = {
    "set": cmd_set,
    "read": cmd_read,
    "log": cmd_log,
    "scan": cmd_scan,
    "initrepo": init_repo,
}


def main(argv: list[str] | None = None) -> int:
    ns = parse_args(argv or sys.argv[1:])
    return CMD_TABLE[ns.cmd](ns)
(argv: list[str] | None = None) -> int:
    ns = parse_args(argv or sys.argv[1:])
    return CMD_TABLE[ns.cmd](ns)


if __name__ == "__main__":
    raise SystemExit(main())
