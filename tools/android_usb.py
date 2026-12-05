#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Owner-local, read-only USB Android inventory. No mutation or network API."""
import argparse
import json
import os
import selectors
import socket
import time
import re
import subprocess
import sys
from pathlib import Path

VERSION = "0.1.3-dev"
PACKAGE = re.compile(r"(?:android|[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+)")
MAX_OUTPUT = 2_000_000

class Refused(Exception):
    pass

ADB_HOST = "127.0.0.1"
ADB_PORT = 5037
READ_TIMEOUT = 15.0

def local_environment():
    # Do not inherit endpoint, serial, key-path, loader or Python overrides.
    return {"HOME": str(Path.home()), "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}

def require_local_server():
    # A pre-existing loopback listener is required. This is reachability,
    # not authentication of the daemon; the local owner/host is trusted.
    try:
        with socket.create_connection((ADB_HOST, ADB_PORT), timeout=1.0):
            pass
    except OSError:
        raise Refused("Existing local ADB server unavailable") from None

def bounded_capture(argv, *, timeout=READ_TIMEOUT, limit=MAX_OUTPUT, env=None):
    if timeout <= 0 or limit < 1:
        raise Refused("Invalid read limits")
    deadline = time.monotonic() + timeout
    buffers = [bytearray(), bytearray()]
    try:
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env=env, close_fds=True) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    for i, stream in enumerate((proc.stdout, proc.stderr)):
                        os.set_blocking(stream.fileno(), False)
                        selector.register(stream, selectors.EVENT_READ, i)
                    while selector.get_map():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise Refused("ADB read timed out")
                        events = selector.select(remaining)
                        if not events:
                            raise Refused("ADB read timed out")
                        for key, _ in events:
                            target = buffers[key.data]
                            try:
                                chunk = os.read(key.fd, min(65536, limit - len(target) + 1))
                            except BlockingIOError:
                                continue
                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue
                            if len(target) + len(chunk) > limit:
                                raise Refused("ADB response exceeded streaming output limit")
                            target.extend(chunk)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Refused("ADB read timed out")
                code = proc.wait(timeout=remaining)
                return code, bytes(buffers[0]), bytes(buffers[1])
            except BaseException:
                # Kill only this client, never the shared ADB daemon.
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2)
                raise
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("ADB unavailable or timed out") from None

def checked(adb, *args):
    require_local_server()
    code, stdout, stderr = bounded_capture(
        [adb, "-H", ADB_HOST, "-P", str(ADB_PORT), *args],
        env=local_environment())
    if code or stderr.strip():
        raise Refused("ADB failed or emitted a diagnostic")
    try:
        output = stdout.decode("utf-8", errors="strict")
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

def package_block(output, package):
    lines = output.splitlines()
    starts = [i for i, line in enumerate(lines) if line == "Packages:"]
    if len(starts) != 1:
        raise Refused("Unique package section unavailable")
    group = []
    for line in lines[starts[0]+1:]:
        if line and not line.startswith(" "):
            break
        group.append(line)
    headers = [i for i, line in enumerate(group) if re.match(r"^  Package \[", line)]
    matching = [i for i in headers if re.match(r"^  Package \[" + re.escape(package) + r"\] ", group[i])]
    if len(matching) != 1:
        raise Refused("Unique package record unavailable")
    start = matching[0]
    end = next((j for j in headers if j > start), len(group))
    return group[start:end]

def child_section(lines, heading, indent):
    needle = " " * indent + heading
    hits = [i for i, line in enumerate(lines) if line == needle]
    if not hits:
        return None
    if len(hits) != 1:
        raise Refused("Duplicate permission section")
    rows = []
    for line in lines[hits[0]+1:]:
        if not line.strip():
            continue
        width = len(line)-len(line.lstrip(" "))
        if width <= indent:
            break
        if width != indent+2:
            raise Refused("Unexpected permission indentation")
        rows.append(line.strip())
    return rows

def grant_rows(rows, requested):
    if rows is None:
        return None
    states = {}
    for row in rows:
        m = re.fullmatch(r"([^: ]+): granted=(true|false)(?:, flags=\[[^\r\n]*\])?", row)
        if not m or not PACKAGE.fullmatch(m[1]) or m[1] not in requested or m[1] in states:
            raise Refused("Unrecognized or contradictory permission evidence")
        states[m[1]] = "granted" if m[2]=="true" else "denied"
    return states

def permission_details(output, package, user):
    block = package_block(output, package)
    details = parse_details("\n".join(block), package)
    req = child_section(block, "requested permissions:", 4)
    if req is None:
        details.update({"permission_evidence":"requested section unavailable",
                        "install_permission_states":None, "runtime_permission_states":None})
        return details
    if any(not PACKAGE.fullmatch(name) for name in req) or len(set(req)) != len(req):
        raise Refused("Malformed requested permission evidence")
    users = [i for i, line in enumerate(block) if re.match(r"^    User [0-9]+:", line)]
    matches = [i for i in users if block[i].startswith("    User " + user + ":")]
    if len(matches)!=1 or not re.search(r"\binstalled=true(?:\s|$)", block[matches[0]]):
        raise Refused("Current user package record unavailable")
    start = matches[0]
    end = next((j for j in users if j>start), len(block))
    section = block[start:end]
    requested = set(req)
    install = grant_rows(child_section(block[:users[0]], "install permissions:", 4), requested)
    runtime = grant_rows(child_section(section, "runtime permissions:", 6), requested)
    if install is not None and runtime is not None and any(install[k]!=runtime[k] for k in install.keys() & runtime.keys()):
        raise Refused("Conflicting install and runtime permission evidence")
    # Absence is not denial; package-wide installation evidence is not a user-specific grant.
    details.update({"user":int(user), "requested_permissions":sorted(requested),
                    "install_permission_states":install, "runtime_permission_states":runtime,
                    "runtime_unknown":sorted(requested-set(runtime or {})),
                    "grant_note":"Runtime states are observed for the current user; install states are package-wide. Missing evidence is unknown. AppOps, special access, policy and effective access are not evaluated."})
    return details

def component_package(output):
    lines = output.strip().splitlines()
    if not lines:
        return None
    component = lines[-1]
    if "/" not in component:
        return None
    package, cls = component.split("/", 1)
    if not PACKAGE.fullmatch(package) or not re.fullmatch(r"[A-Za-z0-9_.$]+", cls):
        return None
    return package

def lifecycle_record(output, package, user):
    block = package_block(output, package)
    details = parse_details("\n".join(block), package)
    records = [line for line in block if re.match(r"^    User [0-9]+:", line)]
    matches = [line for line in records if line.startswith("    User "+user+":")]
    if len(matches) != 1:
        raise Refused("Unique current-user state unavailable")
    state = {}
    for key in ("installed", "hidden", "suspended", "stopped", "enabled"):
        values = re.findall(r"(?:^| )"+key+r"=([^ ]+)", matches[0])
        allowed = ("0","1","2","3","4") if key=="enabled" else ("true","false")
        if len(values)!=1 or values[0] not in allowed:
            raise Refused("Unrecognized package lifecycle state")
        state[key] = int(values[0]) if key=="enabled" else values[0]=="true"
    if not state["installed"]:
        raise Refused("Package not installed in current user")
    flags = {}
    for key in ("pkgFlags", "privateFlags"):
        rows = [line for line in block if line.startswith("    "+key+"=")]
        if len(rows)!=1:
            raise Refused("Unique package flags unavailable")
        match = re.fullmatch(r"    "+key+r"=\[([A-Za-z0-9_ ]*)\]", rows[0])
        if not match:
            raise Refused("Unrecognized package flags")
        flags[key] = set(match[1].split())
    return {"version_name":details["version_name"],"version_code":details["version_code"],
            "user_state":state, "system_flag":"SYSTEM" in flags["pkgFlags"],
            "persistent":"PERSISTENT" in flags["pkgFlags"],
            "updated_system":"UPDATED_SYSTEM_APP" in flags["pkgFlags"],
            "privileged":"PRIVILEGED" in flags["privateFlags"],
            "shared_user_record":any(line.startswith("    sharedUser=") for line in block)}

def removal_plan(package, user, kind, state, home, ime):
    blockers = []
    if kind=="system" or package=="android" or state["system_flag"] or state["updated_system"]:
        blockers.append("system_package")
    if state["persistent"]: blockers.append("persistent_package")
    if state["privileged"]: blockers.append("privileged_package")
    if state["shared_user_record"]: blockers.append("shared_user")
    if home==package: blockers.append("active_home")
    if ime==package: blockers.append("active_input_method")
    unresolved = ["device_admin_and_owner_policy", "dependencies_and_other_critical_roles",
                  "other_profiles", "data_recovery_and_reinstall", "explicit_owner_authorization"]
    if home is None: unresolved.append("current_home")
    if ime is None: unresolved.append("current_input_method")
    return {"package":package,"user":int(user),"kind":kind,"observed":state,
            "known_blockers":blockers,"unresolved_checks":unresolved,
            "decision":"blocked_protected" if blockers else "review_required",
            "mutation_allowed":False,"read_only":True,
            "note":"No removal authorization or safety guarantee. Package-wide flags and active roles are partial observations."}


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
        if self.run(self.adb, "-t", self.transport, "get-serialno").strip() != self.serial:
            raise Refused("Pinned transport identity mismatch")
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
        if args.command == "removal-plan":
            system, third = self.packages("-s"), self.packages("-3")
            if (package in system)==(package in third):
                raise Refused("Package classification ambiguous")
            state = lifecycle_record(self.shell("dumpsys", "package", package), package, self.user)
            def observe_role(*parts):
                try:
                    return component_package(self.shell(*parts))
                except Refused:
                    # An unavailable role cannot become a negative result.
                    return None
            home = observe_role("cmd","package","resolve-activity","--brief","--user",self.user,
                                "-a","android.intent.action.MAIN","-c","android.intent.category.HOME")
            ime = observe_role("settings","--user",self.user,"get","secure","default_input_method")
            self.verify()
            if self.current_user()!=self.user:
                raise Refused("Current Android user changed during planning")
            if package not in self.packages():
                raise Refused("Package disappeared during planning")
            return removal_plan(package,self.user,"system" if package in system else "third_party",
                                state,home,ime)
        if args.command == "inspect":
            return permission_details(self.shell("dumpsys", "package", package), package, self.user)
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
    for command in ("inspect", "services", "removal-plan"):
        subs.add_parser(command).add_argument("package")
    args = parser.parse_args(argv)
    try:
        adb = Path(args.adb)
        if not adb.is_absolute() or not adb.is_file() or not os.access(adb, os.X_OK):
            raise Refused("ADB must be an existing absolute executable path")
        result = Device(str(adb)).execute(args)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except Refused as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
