# SPDX-License-Identifier: Apache-2.0
import hashlib
import tempfile
import unittest
import sys
from unittest.mock import patch
from pathlib import Path
from tools.android_usb import Refused
from tools.apk_preflight import snapshot, parse_badging, parse_signer, compare, installed_code_path, signer_evidence, stream_code, installed_version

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
    def test_base_path(self):
        self.assertEqual(installed_code_path("package:/data/app/~~abc=/org.example.app-abc=/base.apk\n","org.example.app"),"/data/app/~~abc=/org.example.app-abc=/base.apk")
    def test_code_paths_rejected(self):
        for path in ("package:/data/user/0/org.example.app/base.apk","package:/data/app/org.other-abc/base.apk","package:/data/app/org.example.app-abc/../base.apk","package:/system/app/foo/base.apk","package:/data/app/org.example.app-abc/base.apk;id","package:/data/app/org.example.app-abc/base.apk\npackage:/data/app/org.example.app-abc/split.apk"):
            with self.subTest(path=path):
                with self.assertRaises(Refused): installed_code_path(path,"org.example.app")
    def test_signer_match(self):
        self.assertEqual(signer_evidence(DIGEST,DIGEST),{"status":"exact_match","exact_match":True,"rotation_lineage_verified":False})
    def test_signer_difference(self):
        self.assertEqual(signer_evidence(DIGEST,"b"*64)["status"],"different_signer")
    def test_signer_unavailable(self):
        self.assertIsNone(signer_evidence(DIGEST,None)["exact_match"])
class InstalledVersionTests(unittest.TestCase):
    RUNNING="  Package [org.example.app] (1a):\n    versionCode=%s minSdk=26 targetSdk=35\n    versionName=%s\n"
    def dump(self,*running,hidden=()):
        text="Activity Resolver Table:\n  x\n\nPackages:\n"+"".join(self.RUNNING%v for v in running)
        if hidden: text+="\nHidden system packages:\n"+"".join(self.RUNNING%v for v in hidden)
        return text+"\nQueries:\n  none\n"
    def test_ordinary_app(self):
        self.assertEqual(installed_version(self.dump((2,"0.2")),"org.example.app"),2)
    def test_updated_system_app_counts_the_running_version(self):
        self.assertEqual(installed_version(self.dump((2,"0.2"),hidden=[(1,"0.1")]),"org.example.app"),2)
    def test_updated_system_app_still_blocks_a_downgrade(self):
        installed=installed_version(self.dump((9,"0.9"),hidden=[(1,"0.1")]),"org.example.app")
        manifest={"package":"org.example.app","version_code":5,"min_sdk":26,"target_sdk":35,"declared_native_abis":["arm64-v8a"]}
        self.assertEqual(compare(manifest,35,["arm64-v8a"],installed,10**9,1)["decision"],"blocked")
    def test_two_running_records_refused(self):
        with self.assertRaises(Refused): installed_version(self.dump((2,"0.2"),(3,"0.3")),"org.example.app")
    def test_only_hidden_refused(self):
        with self.assertRaises(Refused): installed_version(self.dump(hidden=[(1,"0.1")]),"org.example.app")
    def test_two_versions_in_one_record_refused(self):
        text=self.dump((2,"0.2")).replace("    versionName=0.2\n","    versionName=0.2\n    versionCode=3 minSdk=26\n")
        with self.assertRaises(Refused): installed_version(text,"org.example.app")
    def test_other_package_refused(self):
        with self.assertRaises(Refused): installed_version(self.dump((2,"0.2")),"org.example.other")

class InstalledStreamTests(unittest.TestCase):
    class FakeDevice:
        user="0"
        transport="7"
        def verify(self): pass
        def current_user(self): return self.user
    def trial(self, body, expected, timeout=2):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); executable=root/"fake-adb"
            executable.write_text("#!"+sys.executable+"\n"+body+"\n"); executable.chmod(0o700)
            device=self.FakeDevice(); device.adb=str(executable)
            output=root/"base.apk"
            with patch("tools.apk_preflight.require_local_server"):
                digest=stream_code(device,"/data/app/org.example.app-abc/base.apk",output,expected,timeout)
            return digest,output.read_bytes()
    def test_stream_exact(self):
        self.assertEqual(self.trial("import sys; sys.stdout.buffer.write(b'abc')",3),(hashlib.sha256(b"abc").hexdigest(),b"abc"))
    def test_stream_overflow(self):
        with self.assertRaises(Refused): self.trial("import sys; sys.stdout.buffer.write(b'abcdef')",3)
    def test_stream_short(self):
        with self.assertRaises(Refused): self.trial("print('x',end='')",3)
    def test_stream_diagnostic(self):
        with self.assertRaises(Refused): self.trial("import sys; sys.stderr.write('error'); sys.stdout.write('abc')",3)
    def test_stream_timeout(self):
        with self.assertRaises(Refused): self.trial("import time; time.sleep(10)",3,timeout=.1)

if __name__=="__main__": unittest.main()
