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
Requires exactly one authorized USB target, including a transport ID and explicit USB selection match; validates the transport and foreground profile before and after each read. No APK mutation, wireless pairing, root, daemon, remote API, profile switching or background monitoring. Names opt-in for package/process inventories; targeted inspection intentionally returns requested permissions. No raw dumps, device serials or private content in output. Package-wide metadata and service/process visibility may span profiles; per-profile granted/denied parsing is deliberately unavailable. Snapshots are not atomic and Android/OEM visibility varies. Fifteen-second per-command timeout; oversized captured responses rejected before parsing (capture itself is not streaming-bounded). Exit 2 indicates refusal, not absence. No automatic retry or installation. Use only a trusted ADB binary and owner-controlled terminal; a malicious local binary or compromised host is outside this trust boundary. Public repository fixtures must remain synthetic.
