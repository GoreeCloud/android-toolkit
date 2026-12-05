#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Owner-local, read-only USB Android inventory. No mutation or network API."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

VERSION = "0.1.0-dev"
PACKAGE = re.compile(r"(?:android|[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+)")
MAX_OUTPUT = 2_000_000

class Refused(Exception):
    pass

def checked(adb, *args):
    try:
        result = subprocess.run([adb, *args], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("ADB unavailable or timed out") from None
    if result.returncode or len(result.stdout) > MAX_OUTPUT or len(result.stderr) > MAX_OUTPUT:
        raise Refused("ADB failed or response exceeded output limit")
    try:
        output = result.stdout.decode("utf-8", errors="strict")
    except UnicodeError:
        raise Refused("Invalid ADB response encoding") from None
    if re.search(r"Permission Denial|SecurityException|^error:|^Error:", output, re.M):
        raise Refused("Device denied or failed the read")
    return output

def parse_usb(output):
    lines = output.splitlines()
    if not lines or lines[0].strip() != "List of devices attached":
        raise Refused("Unexpected device inventory format")
    candidates = []
    for line in lines[1:]:
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 2:
            raise Refused("Malformed device inventory")
        if any(f.startswith("usb:") for f in fields[2:]):
            ids = [f[13:] for f in fields[2:] if f.startswith("transport_id:")]
            if fields[1] != "device" or len(ids) != 1 or not ids[0].isascii() or not ids[0].isdigit():
                raise Refused("USB target not authorized or transport unavailable")
            candidates.append((fields[0], ids[0]))
    if len(candidates) != 1:
        raise Refused("Exactly one authorized USB target is required")
    return candidates[0]

def parse_packages(output):
    packages = set()
    for line in output.splitlines():
        if not line:
            continue
        if not line.startswith("package:") or not PACKAGE.fullmatch(line[8:]):
            raise Refused("Unexpected package inventory format")
        if line[8:] in packages:
            raise Refused("Duplicate package identity")
        packages.add(line[8:])
    return packages

def parse_processes(output, names=False):
    lines = output.splitlines()
    if not lines or lines[0].split() != ["PID", "NAME"]:
        raise Refused("Unexpected process inventory format")
    rows = []
    for line in lines[1:]:
        fields = line.split(None, 1)
        if len(fields) != 2 or not fields[0].isascii() or not fields[0].isdigit():
            raise Refused("Malformed process row")
        rows.append({"pid": int(fields[0]), "name": fields[1]})
    return {"visible_count": len(rows), **({"processes": rows} if names else {})}

def parse_services(output):
    if not output.startswith("ACTIVITY MANAGER SERVICES (dumpsys activity services)"):
        raise Refused("Unexpected service query format")
    count = sum(bool(re.match(r"^\s*\* ServiceRecord\{", l)) for l in output.splitlines())
    if not count and "(nothing)" not in output:
        raise Refused("Service visibility could not be established")
    return {"visible_service_records": count, "scope": "package query; may span profiles"}

def parse_details(output, package):
    # Do not expose package-wide dumps or claim per-user grants from mixed sections.
    if not re.search(r"^\s*Package \[" + re.escape(package) + r"\]", output, re.M):
        raise Refused("Package identity not established")
    versions = re.findall(r"^\s*versionName=([^\r\n]{1,200})$", output, re.M)
    codes = re.findall(r"^\s*versionCode=(\d+)(?:\s|$)", output, re.M)
    if len(set(versions)) != 1 or len(set(codes)) != 1:
        raise Refused("Package version ambiguous or unavailable")
    requested = set()
    in_requested = False
    heading_seen = False
    for line in output.splitlines():
        s = line.strip()
        if s == "requested permissions:":
            in_requested = True
            heading_seen = True
            continue
        if in_requested:
            if PACKAGE.fullmatch(s):
                requested.add(s)
            else:
                in_requested = False
    return {"package": package, "version_name": versions[0], "version_code": int(codes[0]),
            "requested_permissions": sorted(requested) if heading_seen else None,
            "granted_permissions": None,
            "grant_note": "Per-profile grant parsing not qualified; no inference from mixed dumps."}

class Device:
    def __init__(self, adb, run=checked):
        self.adb, self.run = adb, run
        self.serial, self.transport = parse_usb(run(adb, "devices", "-l"))
        self.verify()
        self.user = self.current_user()

    def verify(self):
        if parse_usb(self.run(self.adb, "devices", "-l")) != (self.serial, self.transport):
            raise Refused("USB target changed")
        if self.run(self.adb, "-d", "get-serialno").strip() != self.serial:
            raise Refused("USB selection mismatch")
        if self.run(self.adb, "-t", self.transport, "get-state").strip() != "device":
            raise Refused("Pinned transport unavailable")

    def current_user(self):
        user = self.run(self.adb, "-t", self.transport, "shell", "am", "get-current-user").strip()
        if not re.fullmatch(r"[0-9]{1,9}", user):
            raise Refused("Current Android user unavailable")
        return user

    def shell(self, *args):
        self.verify()
        if self.current_user() != self.user:
            raise Refused("Current Android user changed")
        output = self.run(self.adb, "-t", self.transport, "shell", *args)
        self.verify()
        if self.current_user() != self.user:
            raise Refused("Current Android user changed during read")
        return output

    def packages(self, *flags):
        return parse_packages(self.shell("pm", "list", "packages", "--user", self.user, *flags))

    def execute(self, args):
        if args.command == "status":
            sdk = self.shell("getprop", "ro.build.version.sdk").strip()
            if not re.fullmatch(r"[0-9]{1,4}", sdk):
                raise Refused("Android API level unavailable")
            return {"usb": "authorized", "android_api": int(sdk), "user": int(self.user)}
        if args.command == "packages":
            all_apps, system, third = self.packages(), self.packages("-s"), self.packages("-3")
            if system & third or system | third != all_apps:
                raise Refused("Package inventory changed or classification incomplete")
            out = {"user": int(self.user), "total": len(all_apps), "system": len(system),
                   "third_party": len(third)}
            if args.names:
                out["packages"] = [{"package": p, "kind": "system" if p in system else "third_party"}
                                   for p in sorted(all_apps)]
            return out
        if args.command == "processes":
            return parse_processes(self.shell("ps", "-A", "-o", "PID,NAME"), args.names)
        package = args.package
        if not PACKAGE.fullmatch(package) or len(package) > 255:
            raise Refused("Invalid package identifier")
        if package not in self.packages():
            raise Refused("Package not installed in current user")
        if args.command == "inspect":
            return parse_details(self.shell("dumpsys", "package", package), package)
        return {"package": package, **parse_services(self.shell("dumpsys", "activity", "services", package))}

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--adb", required=True, help="Explicit trusted absolute ADB executable path")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("status")
    for command in ("packages", "processes"):
        p = subs.add_parser(command)
        p.add_argument("--names", action="store_true", help="Explicitly disclose names to local stdout")
    for command in ("inspect", "services"):
        subs.add_parser(command).add_argument("package")
    args = parser.parse_args(argv)
    try:
        adb = Path(args.adb)
        if not adb.is_absolute() or not adb.is_file():
            raise Refused("ADB must be an existing absolute executable path")
        result = Device(str(adb)).execute(args)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except Refused as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
