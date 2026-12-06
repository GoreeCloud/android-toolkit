# SPDX-License-Identifier: Apache-2.0
import hashlib
import tempfile
import unittest
from pathlib import Path
from tools.android_usb import Refused
from tools.apk_preflight import snapshot, parse_badging, parse_signer, compare

DIGEST="a"*64
BADGING="package: name='org.example.app' versionCode='7' versionName='1'\nsdkVersion:'26'\ntargetSdkVersion:'35'\nnative-code: 'arm64-v8a'\n"
SIGN="Verifies\nNumber of signers: 1\nSigner #1 certificate SHA-256 digest: "+DIGEST+"\n"
class PreflightTests(unittest.TestCase):
    def test_manifest(self):
        self.assertEqual(parse_badging(BADGING)["version_code"],7)
    def test_split(self):
        with self.assertRaises(Refused): parse_badging(BADGING.replace(" versionCode"," split='config' versionCode"))
    def test_sdk_unknown(self):
        self.assertIsNone(parse_badging(BADGING.replace("sdkVersion:'26'\n",""))["min_sdk"])
    def test_bad_sdk(self):
        with self.assertRaises(Refused): parse_badging(BADGING.replace("sdkVersion:'26'","sdkVersion:'future'"))
    def test_duplicate_package(self):
        with self.assertRaises(Refused): parse_badging(BADGING+BADGING)
    def test_signer(self):
        self.assertEqual(parse_signer(SIGN,DIGEST),DIGEST)
    def test_signer_mismatch(self):
        with self.assertRaises(Refused): parse_signer(SIGN,"b"*64)
    def test_multiple_signers(self):
        with self.assertRaises(Refused): parse_signer(SIGN.replace("signers: 1","signers: 2"),DIGEST)
    def test_signature_missing(self):
        with self.assertRaises(Refused): parse_signer(SIGN.replace("Verifies","Does not verify"),DIGEST)
    def test_plan_never_allows_mutation(self):
        d=compare(parse_badging(BADGING),37,["arm64-v8a"],6,1000,100)
        self.assertEqual(d["version_relation"],"upgrade"); self.assertFalse(d["mutation_allowed"])
        self.assertIn("installed_signer_or_lineage",d["unresolved_checks"])
    def test_blockers(self):
        d=compare(parse_badging(BADGING),25,["x86"],8,10,100)
        self.assertEqual(set(d["known_blockers"]),{"minimum_sdk","native_abi","downgrade","insufficient_raw_storage"})
    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"source"; p.write_bytes(b"fixture")
            q=Path(tmp)/"copy"; self.assertEqual(snapshot(p,q,hashlib.sha256(b"fixture").hexdigest()),7)
            self.assertEqual(q.read_bytes(),b"fixture")
    def test_snapshot_wrong_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"source"; p.write_bytes(b"fixture")
            with self.assertRaises(Refused): snapshot(p,Path(tmp)/"copy",DIGEST)
    def test_snapshot_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"source"; p.write_bytes(b"fixture"); q=Path(tmp)/"link"; q.symlink_to(p)
            with self.assertRaises(Refused): snapshot(q,Path(tmp)/"copy",hashlib.sha256(b"fixture").hexdigest())
if __name__=="__main__": unittest.main()
