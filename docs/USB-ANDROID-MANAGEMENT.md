# Read-only USB Android management candidate

Run with Python 3.10+ and an explicitly trusted local Android SDK platform-tools executable:
```sh
python3 tools/android_usb.py --adb /absolute/path/to/adb status
python3 tools/android_usb.py --adb /absolute/path/to/adb packages
python3 tools/android_usb.py --adb /absolute/path/to/adb packages --names
python3 tools/android_usb.py --adb /absolute/path/to/adb inspect org.example.app
python3 tools/android_usb.py --adb /absolute/path/to/adb processes
python3 tools/android_usb.py --adb /absolute/path/to/adb services org.example.app
python3 -m unittest discover -s tests -p test_android_usb.py -v
```
Requires exactly one authorized USB target, including a transport ID and explicit USB selection match; validates the transport serial internally and foreground profile before and after each read. No APK mutation, wireless pairing, root, daemon, remote API, profile switching or background monitoring. Names opt-in for package/process inventories; targeted inspection intentionally returns requested permissions. No raw dumps, device serials or private content in output. Package-wide metadata and service/process visibility may span profiles; the inspect command reports separately observed current-user runtime and package-wide install permission states. Unreported requested permissions remain unknown; this does not establish effective access, AppOps, special access, device policy, or behavior. Ambiguous/malformed sections refuse the read. Format qualification is limited to tested Android/OEM versions. Snapshots are not atomic and Android/OEM visibility varies. Fifteen-second per-client deadline and streaming 2 MB limit per stdout/stderr channel; excess or diagnostic output refuses the read. Existing loopback ADB listener (127.0.0.1:5037) required, explicit host/port selection and minimal child environment; inherited remote endpoints, serial, key-path and loader overrides are not passed. Local daemon and host remain trusted; reachability is not daemon authentication. ADB client behavior during a server restart race is not guaranteed. POSIX host only. Exit 2 indicates refusal, not absence. No automatic retry or installation; no explicit start/stop/reconfiguration of the shared ADB daemon. Use only a trusted ADB binary and owner-controlled terminal; a malicious local binary or compromised host is outside this trust boundary. Public repository fixtures must remain synthetic.

## Removal planning (read-only)

`removal-plan PACKAGE` reports current-user package state, system/privileged/persistent/shared-user flags and observed current HOME and input-method matches. It never permits or executes a mutation. Missing role observations, administrative policy, dependency and other critical-role checks, other profiles, recovery and explicit authorization remain unresolved. A third-party classification is not proof of safe removal. No command to stop, disable, clear or uninstall is provided. No app-private data is accessed.
