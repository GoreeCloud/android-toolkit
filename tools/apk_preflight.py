#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Read-only single-APK evidence collection; never authorizes installation."""
import argparse
import hashlib
import json
import os
import re
import stat
import selectors
import subprocess
import time
import sys
import tempfile
from pathlib import Path

from tools.android_usb import Device, Refused, PACKAGE, bounded_capture, local_environment, package_block, parse_details, require_local_server

MAX_APK = 300 * 1024 * 1024
HEX = re.compile(r"[0-9a-fA-F]{64}")

def snapshot(source, target, expected):
    if not HEX.fullmatch(expected):
        raise Refused("Invalid independently supplied APK digest")
    # Reject symlinks and non-regular inputs; never write to the source.
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_APK:
                raise Refused("APK input must be a bounded regular file")
            digest, size = hashlib.sha256(), 0
            with target.open("xb") as out:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_APK:
                        raise Refused("APK exceeded size limit")
                    digest.update(chunk)
                    out.write(chunk)
            after = os.fstat(stream.fileno())
            if size != info.st_size or (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise Refused("APK input changed during snapshot")
        if digest.hexdigest() != expected.lower():
            raise Refused("APK digest mismatch")
        target.chmod(0o400)
        return size
    except OSError:
        raise Refused("APK snapshot unavailable") from None

def tool_output(argv, timeout=45):
    code, out, err = bounded_capture(argv, timeout=timeout, env=local_environment())
    if code or err.strip():
        raise Refused("Trusted SDK or archive tool refused APK")
    try:
        return out.decode("utf-8", errors="strict")
    except UnicodeError:
        raise Refused("Invalid inspection output") from None

def parse_badging(output):
    rows = [l for l in output.splitlines() if l.startswith("package:")]
    if len(rows) != 1:
        raise Refused("Unique manifest package unavailable")
    line = rows[0]
    def field(name):
        matches = re.findall(r"(?:^| )"+name+r"='([^']*)'", line)
        if len(matches) != 1:
            raise Refused("Manifest identity or version unavailable")
        return matches[0]
    package, version = field("name"), field("versionCode")
    if not PACKAGE.fullmatch(package) or not re.fullmatch(r"[0-9]{1,10}", version):
        raise Refused("Invalid manifest package/version")
    if re.search(r"(?:^| )split='", line) or any(l.startswith(("uses-split:","split:")) for l in output.splitlines()):
        raise Refused("Split APK not supported")
    def sdk(name):
        values = re.findall(r"^"+name+r":'([0-9]{1,4})'$", output, re.M)
        present = [l for l in output.splitlines() if l.startswith(name+":")]
        if not present:
            return None
        if len(values) != 1 or len(present) != 1:
            raise Refused("Unsupported or ambiguous SDK requirement")
        return int(values[0])
    native = [l for l in output.splitlines() if l.startswith("native-code:")]
    if len(native)>1:
        raise Refused("Ambiguous native ABI list")
    abis = re.findall(r"'([A-Za-z0-9_-]+)'", native[0]) if native else []
    if native and not abis:
        raise Refused("Unknown native ABI requirement")
    return {"package":package,"version_code":int(version),"min_sdk":sdk("sdkVersion"),
            "target_sdk":sdk("targetSdkVersion"),"declared_native_abis":abis}

def parse_signer(output, expected):
    if not HEX.fullmatch(expected):
        raise Refused("Invalid independently supplied signer digest")
    counts = re.findall(r"^Number of signers: ([0-9]+)$", output, re.M)
    certs = re.findall(r"^Signer #[0-9]+ certificate SHA-256 digest: ([0-9a-fA-F]{64})$", output, re.M)
    if counts != ["1"] or len(certs)!=1 or "Verifies" not in output.splitlines():
        raise Refused("Single verified signer evidence unavailable")
    if certs[0].lower()!=expected.lower():
        raise Refused("APK signer digest mismatch")
    return certs[0].lower()

def installed_version(output, package):
    # An app that came with the system and was updated is listed twice: the running
    # one under "Packages:", the original under "Hidden system packages:". Only the
    # running one counts, and it must be there exactly once with one version.
    return parse_details("\n".join(package_block(output, package)), package)["version_code"]

def installed_code_path(output, package):
    # Only a single selected third-party base APK in Android's package code area.
    # Never read app data, arbitrary paths, system APKs, or split packages.
    lines = output.strip().splitlines()
    pattern = r"package:/data/app/(?:~~[A-Za-z0-9_=-]+/)?" + re.escape(package) + r"-[A-Za-z0-9_=-]+/base\.apk"
    if len(lines)!=1 or not re.fullmatch(pattern, lines[0]):
        raise Refused("Single installed third-party base APK path unavailable")
    return lines[0][8:]

def stream_code(device, remote, target, expected_size, timeout=90):
    if not 0 < expected_size <= MAX_APK:
        raise Refused("Installed APK size outside bounds")
    device.verify()
    if device.current_user()!=device.user:
        raise Refused("Current user changed")
    require_local_server()
    argv=[device.adb,"-H","127.0.0.1","-P","5037","-t",device.transport,
          "exec-out","cat",remote]
    # The remote path was validated by installed_code_path; no caller-supplied shell fragments.
    digest=hashlib.sha256()
    deadline=time.monotonic()+timeout
    size=0
    try:
        with target.open("xb") as out, subprocess.Popen(argv,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=local_environment(),close_fds=True) as proc:
            try:
                with selectors.DefaultSelector() as sel:
                    for label, pipe in (("data",proc.stdout),("diagnostic",proc.stderr)):
                        os.set_blocking(pipe.fileno(),False)
                        sel.register(pipe,selectors.EVENT_READ,label)
                    while sel.get_map():
                        remaining=deadline-time.monotonic()
                        if remaining<=0: raise Refused("Installed APK read timed out")
                        events=sel.select(remaining)
                        if not events: raise Refused("Installed APK read timed out")
                        for key,_ in events:
                            try: chunk=os.read(key.fd,65536)
                            except BlockingIOError: continue
                            if not chunk:
                                sel.unregister(key.fileobj)
                                continue
                            if key.data=="diagnostic":
                                raise Refused("Installed APK read diagnostic")
                            size+=len(chunk)
                            if size>expected_size or size>MAX_APK:
                                raise Refused("Installed APK read exceeded expected size")
                            digest.update(chunk)
                            out.write(chunk)
                if proc.wait(timeout=max(.001,deadline-time.monotonic())) or size!=expected_size:
                    raise Refused("Incomplete installed APK code read")
            except BaseException:
                if proc.poll() is None: proc.kill()
                proc.wait(timeout=2)
                raise
        target.chmod(0o400)
    except (OSError,subprocess.TimeoutExpired):
        raise Refused("Installed APK code read unavailable") from None
    device.verify()
    if device.current_user()!=device.user:
        raise Refused("Current user changed during installed code read")
    return digest.hexdigest()

def installed_signer(device, package, version, sdk, aapt, signer, target):
    if package not in device.packages("-3") or package in device.packages("-s"):
        raise Refused("Installed signer comparison limited to third-party packages")
    def path():
        return installed_code_path(device.shell("pm","path","--user",device.user,package),package)
    remote=path()
    def remote_digest():
        text=device.shell("sha256sum",remote).strip()
        match=re.fullmatch(r"([a-fA-F0-9]{64})  "+re.escape(remote),text)
        if not match: raise Refused("Installed APK digest unavailable")
        return match[1].lower()
    def current_version():
        return parse_details(device.shell("dumpsys","package",package),package)["version_code"]
    before=remote_digest()
    length=device.shell("stat","-c","%s",remote).strip()
    if not re.fullmatch(r"[0-9]{1,10}",length):
        raise Refused("Installed APK size unavailable")
    if current_version()!=version: raise Refused("Installed version changed")
    local=stream_code(device,remote,target,int(length))
    if local!=before or path()!=remote or remote_digest()!=before or current_version()!=version:
        raise Refused("Installed APK changed during read")
    manifest=parse_badging(tool_output([aapt,"dump","badging",str(target)]))
    if manifest["package"]!=package or manifest["version_code"]!=version:
        raise Refused("Installed APK manifest identity mismatch")
    output=tool_output([signer,"verify","--verbose","--print-certs","--min-sdk-version",str(sdk),"--max-sdk-version",str(sdk),str(target)])
    counts=re.findall(r"^Number of signers: ([0-9]+)$",output,re.M)
    certs=re.findall(r"^Signer #[0-9]+ certificate SHA-256 digest: ([a-fA-F0-9]{64})$",output,re.M)
    if counts!=["1"] or len(certs)!=1 or "Verifies" not in output.splitlines():
        raise Refused("Installed single signer unavailable")
    if path()!=remote or remote_digest()!=before or current_version()!=version:
        raise Refused("Installed APK changed during verification")
    return certs[0].lower()

def signer_evidence(incoming, installed):
    if installed is None:
        return {"status":"unavailable","exact_match":None,"rotation_lineage_verified":False}
    return {"status":"exact_match" if incoming==installed else "different_signer",
            "exact_match":incoming==installed,"rotation_lineage_verified":False}

def compare(manifest, sdk, abis, installed, free, size):
    blockers, unknown = [], ["source_provenance_and_approval", "installed_signer_or_lineage",
                             "android_install_policy_and_special_constraints", "recovery_and_data_preservation",
                             "explicit_owner_authorization", "complete_split_and_manifest_compatibility"]
    if manifest["min_sdk"] is None:
        unknown.append("min_sdk")
    elif manifest["min_sdk"]>sdk:
        blockers.append("minimum_sdk")
    if manifest["declared_native_abis"] and not set(manifest["declared_native_abis"]) & set(abis):
        blockers.append("native_abi")
    if not manifest["declared_native_abis"]:
        unknown.append("native_abi_not_declared")
    if free < size:
        blockers.append("insufficient_raw_storage")
    unknown.append("actual_install_space_required")
    if installed is not None:
        relation = "upgrade" if manifest["version_code"]>installed else "same_version" if manifest["version_code"]==installed else "downgrade"
        if relation=="downgrade":
            blockers.append("downgrade")
    else:
        relation="new_for_current_user"
    return {"version_relation":relation,"known_blockers":blockers,"unresolved_checks":unknown,
            "decision":"blocked" if blockers else "review_required","mutation_allowed":False,"read_only":True}

def trusted_executable(path):
    p=Path(path)
    if not p.is_absolute() or not p.is_file() or not os.access(p,os.X_OK):
        raise Refused("Explicit trusted absolute executable required")
    return str(p)

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("apk",type=Path)
    p.add_argument("--compare-installed-signer",action="store_true",help="Opt in to temporary read of selected installed APK code only")
    for n in ("adb","aapt2","apksigner","expected-sha256","expected-signer","expected-package"):
        p.add_argument("--"+n,required=True)
    a=p.parse_args(argv)
    try:
        if not PACKAGE.fullmatch(a.expected_package):
            raise Refused("Invalid expected package")
        adb,aapt,signer=map(trusted_executable,(a.adb,a.aapt2,a.apksigner))
        device=Device(adb)
        sdktext=device.shell("getprop","ro.build.version.sdk").strip()
        if not re.fullmatch(r"[0-9]{1,4}",sdktext):
            raise Refused("Device SDK unavailable")
        sdk=int(sdktext)
        abi=device.shell("getprop","ro.product.cpu.abilist").strip().split(",")
        if not abi or any(not re.fullmatch(r"[A-Za-z0-9_-]+",v) for v in abi):
            raise Refused("Device ABI unavailable")
        with tempfile.TemporaryDirectory(prefix="gc-apk-preflight-") as tmp:
            copy=Path(tmp)/"candidate.apk"
            size=snapshot(a.apk,copy,a.expected_sha256)
            archive=Path(__file__).resolve().with_name("apk_inspect.py")
            result=json.loads(tool_output([sys.executable,"-I",str(archive),str(copy)],timeout=90))
            if not result.get("ok") or result.get("sha256")!=a.expected_sha256.lower():
                raise Refused("Archive evidence mismatch")
            manifest=parse_badging(tool_output([aapt,"dump","badging",str(copy)]))
            if manifest["package"]!=a.expected_package:
                raise Refused("Expected package identity mismatch")
            cert=parse_signer(tool_output([signer,"verify","--verbose","--print-certs",str(copy)]),a.expected_signer)
            # Verify the exact platform API as well, not just the APK's declared range.
            parse_signer(tool_output([signer,"verify","--verbose","--print-certs","--min-sdk-version",str(sdk),"--max-sdk-version",str(sdk),str(copy)]),a.expected_signer)
            installed=None
            if manifest["package"] in device.packages():
                installed=installed_version(device.shell("dumpsys","package",manifest["package"]),manifest["package"])
            df=device.shell("df","-k","/data").splitlines()
            if len(df)!=2 or len(df[1].split())!=6 or not df[1].split()[3].isdigit():
                raise Refused("Device storage evidence unavailable")
            free=int(df[1].split()[3])*1024
            outcome=compare(manifest,sdk,abi,installed,free,size)
            evidence=signer_evidence(cert,None)
            if a.compare_installed_signer and installed is not None:
                observed=installed_signer(device,manifest["package"],installed,sdk,aapt,signer,Path(tmp)/"installed-base.apk")
                evidence=signer_evidence(cert,observed)
                if not evidence["exact_match"]:
                    outcome["known_blockers"].append("installed_signer_differs")
                    outcome["decision"]="blocked"
            if evidence["exact_match"]:
                outcome["unresolved_checks"].remove("installed_signer_or_lineage")
                outcome["unresolved_checks"].append("rotation_lineage_and_platform_update_acceptance")
            outcome["installed_signer_evidence"]=evidence

            print(json.dumps({**outcome,"manifest":manifest,"apk_sha256":a.expected_sha256.lower(),
                "apk_bytes":size,"signer_sha256":cert,"signature_verified":True,
                "android_api":sdk,"user":int(device.user),"installed_version_code":installed,
                "available_data_bytes":free},sort_keys=True))
        return 0
    except (Refused,OSError,ValueError,KeyError,TypeError):
        print(json.dumps({"error":"Preflight refused; check trusted input, device and tool evidence","mutation_allowed":False}),file=sys.stderr)
        return 2

if __name__=="__main__":
    sys.exit(main())
