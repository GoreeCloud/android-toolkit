# Single-APK read-only preflight candidate

From a reviewed Android Toolkit checkout, run:

    python3 -m tools.apk_preflight /absolute/path/to/candidate.apk --adb /trusted/adb --aapt2 /trusted/aapt2 --apksigner /trusted/apksigner --expected-sha256 EXPECTED_DIGEST --expected-signer EXPECTED_CERT_DIGEST --expected-package PACKAGE

Supply expectations from independently trusted release records, not values copied from an untrusted APK. The tool snapshots a bounded regular file to a private temporary directory, verifies its SHA-256, reuses the existing APK archive inspector, obtains manifest evidence via trusted aapt2, verifies a single signer with apksigner (including current device API), compares current-user installed version, declared ABI/minimum SDK and raw free data storage. No APK code is run or installed. No installed APK or app-private data is pulled. This is evidence collection, not approval: installed signer/lineage, source provenance, full manifest/split compatibility, actual installation space, recovery, policy, consent remain unresolved. Missing min SDK/native ABI evidence is unknown, not a compatibility guarantee. Single-APK only; observed split markers refused, not exhaustive split detection. Trusted host, SDK and source checkout required; no automatic dependency installation. Uses a bounded 300 MiB snapshot and existing archive inspector's limits; temporary local storage is required. No remote service or network listener. Exit 2 on failed inspection; no mutation command exists. The CLI is separate from the installed USB command until qualification.

## Optional installed-signer comparison

Add --compare-installed-signer to explicitly read only the selected current-user third-party application's single installed base APK code into the same private temporary directory. Strict package-bound /data/app path validation, bounded streaming, pinned USB transport, size/digest checks before and after, current package version and manifest identity checks, and API-specific apksigner verification. No application data, split packages, system APKs, or arbitrary paths. The temporary APK code is discarded on normal completion; abrupt process/host termination can leave a private temp directory for owner cleanup. Exact single-signer match is evidence only; differing signer blocks the plan, rotation lineage and platform update acceptance are not qualified. No mutation authorization. The selected device and trusted SDK are required.

## Apps that came with the system

Android lists an updated system app twice: the running one, and the original it hides. The preflight compares with the running one. It still refuses when that record is missing, appears twice or names more than one version.
