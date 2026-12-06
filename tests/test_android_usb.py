# SPDX-License-Identifier: Apache-2.0
import argparse
import unittest
import os
import sys
import time
from unittest.mock import patch
from tools.android_usb import (Device, Refused, parse_usb, parse_packages,
                               parse_processes, parse_services, parse_details,
                               bounded_capture, local_environment, checked, require_local_server, permission_details, lifecycle_record, component_package, removal_plan)

HEADER = "List of devices attached\n"
USB = "fake device usb:1-1 transport_id:8\n"
class ParserTests(unittest.TestCase):
    def test_usb(self): self.assertEqual(parse_usb(HEADER+USB), ("fake","8"))
    def test_wireless(self):
        with self.assertRaises(Refused): parse_usb(HEADER+"fake device transport_id:8\n")
    def test_unauthorized(self):
        with self.assertRaises(Refused): parse_usb(HEADER+"fake unauthorized usb:1 transport_id:8\n")
    def test_multiple(self):
        with self.assertRaises(Refused): parse_usb(HEADER+USB+"other device usb:2 transport_id:9\n")
    def test_offline(self):
        with self.assertRaises(Refused): parse_usb(HEADER+"fake offline usb:1 transport_id:8\n")
    def test_missing_transport(self):
        with self.assertRaises(Refused): parse_usb(HEADER+"fake device usb:1\n")
    def test_mixed_usb_tcp(self):
        self.assertEqual(parse_usb(HEADER+USB+"tcp device transport_id:2\n"),("fake","8"))
    def test_packages(self): self.assertEqual(parse_packages("package:org.example.app\n"),{"org.example.app"})
    def test_platform_package(self): self.assertEqual(parse_packages("package:android\n"),{"android"})
    def test_package_injection(self):
        with self.assertRaises(Refused): parse_packages("package:org.example;id\n")
    def test_duplicate(self):
        with self.assertRaises(Refused): parse_packages("package:org.example\npackage:org.example\n")
    def test_process_summary(self): self.assertEqual(parse_processes("PID NAME\n1 init\n"),{"visible_count":1})
    def test_process_names(self): self.assertEqual(parse_processes("PID NAME\n1 init\n",True)["processes"][0]["name"],"init")
    def test_process_bad(self):
        with self.assertRaises(Refused): parse_processes("USER PID\nroot 1\n")
    def test_services_empty(self): self.assertEqual(parse_services("ACTIVITY MANAGER SERVICES (dumpsys activity services)\n(nothing)\n")["visible_service_records"],0)
    def test_services_active(self): self.assertEqual(parse_services("ACTIVITY MANAGER SERVICES (dumpsys activity services)\n  * ServiceRecord{fake}\n")["visible_service_records"],1)
    def test_services_unknown(self):
        with self.assertRaises(Refused): parse_services("unexpected")
    def test_details(self):
        d=parse_details(" Package [org.example] (x):\n versionName=1.2\n versionCode=3 minSdk=26\n requested permissions:\n  android.permission.CAMERA\n install permissions:\n","org.example")
        self.assertEqual(d["requested_permissions"],["android.permission.CAMERA"])
        self.assertIsNone(d["granted_permissions"])
    def test_wrong_package(self):
        with self.assertRaises(Refused): parse_details("Package [org.other]\nversionName=1\nversionCode=1\n","org.example")
    def test_ambiguous_version(self):
        with self.assertRaises(Refused): parse_details("Package [org.example]\nversionName=1\nversionName=2\nversionCode=1\n","org.example")

class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.inventory=HEADER+USB
        self.user="0"
        self.pinned_serial="fake"
        self.calls=[]
        self.third="package:org.example\n"
    def run_adb(self, adb, *args):
        self.calls.append(args)
        if args==("devices","-l"): return self.inventory
        if args==("-d","get-serialno"): return "fake\n"
        if args==("-t","8","get-serialno"): return self.pinned_serial+"\n"
        if args==("-t","8","get-state"): return "device\n"
        if args==("-t","8","shell","am","get-current-user"): return self.user+"\n"
        if args[-1]=="ro.build.version.sdk": return "37\n"
        if args[-1]=="-3": return self.third
        if args[-1]=="-s": return ""
        if args[-4:]==("list","packages","--user","0"): return "package:org.example\n"
        raise AssertionError(args)
    def test_status(self):
        self.assertEqual(Device("/fake",self.run_adb).execute(argparse.Namespace(command="status"))["android_api"],37)
    def test_target_swap(self):
        d=Device("/fake",self.run_adb)
        self.inventory=HEADER+"other device usb:1-1 transport_id:9\n"
        with self.assertRaises(Refused): d.shell("getprop","ro.build.version.sdk")
    def test_pinned_identity_mismatch(self):
        d=Device("/fake",self.run_adb); self.pinned_serial="other"
        with self.assertRaises(Refused): d.shell("getprop","ro.build.version.sdk")
    def test_user_swap(self):
        d=Device("/fake",self.run_adb); self.user="10"
        with self.assertRaises(Refused): d.shell("getprop","ro.build.version.sdk")
    def test_classification_drift(self):
        d=Device("/fake",self.run_adb); self.third="package:org.other\n"
        with self.assertRaises(Refused): d.execute(argparse.Namespace(command="packages",names=False))
    def test_package_summary_private(self):
        d=Device("/fake",self.run_adb)
        self.assertNotIn("packages",d.execute(argparse.Namespace(command="packages",names=False)))
    def test_injection_no_shell(self):
        d=Device("/fake",self.run_adb); count=len(self.calls)
        with self.assertRaises(Refused): d.execute(argparse.Namespace(command="inspect",package="org.example;id"))
        self.assertEqual(len(self.calls),count)
class PermissionTests(unittest.TestCase):
    def fixture(self):
        return ("Packages:\n  Package [org.example] (fixture):\n"
                "    versionName=1.2\n    versionCode=3 minSdk=26\n"
                "    requested permissions:\n      android.permission.CAMERA\n"
                "      android.permission.RECORD_AUDIO\n      org.example.CUSTOM\n"
                "    install permissions:\n      org.example.CUSTOM: granted=true\n"
                "    User 0: installed=true hidden=false\n      runtime permissions:\n"
                "        android.permission.CAMERA: granted=true, flags=[ USER_SET]\n"
                "        android.permission.RECORD_AUDIO: granted=false\n"
                "    User 10: installed=true hidden=false\n      runtime permissions:\n"
                "        android.permission.CAMERA: granted=false\n"
                "Queries:\n    User 0:\n      runtime permissions:\n"
                "        android.permission.CAMERA: granted=false\n")
    def test_current_profile(self):
        d=permission_details(self.fixture(),"org.example","0")
        self.assertEqual(d["runtime_permission_states"],{"android.permission.CAMERA":"granted","android.permission.RECORD_AUDIO":"denied"})
        self.assertEqual(d["install_permission_states"],{"org.example.CUSTOM":"granted"})
        self.assertEqual(d["runtime_unknown"],["org.example.CUSTOM"])
        self.assertIsNone(d["granted_permissions"])
    def test_other_profile(self):
        d=permission_details(self.fixture(),"org.example","10")
        self.assertEqual(d["runtime_permission_states"],{"android.permission.CAMERA":"denied"})
        self.assertIn("android.permission.RECORD_AUDIO",d["runtime_unknown"])
    def test_missing_user(self):
        with self.assertRaises(Refused): permission_details(self.fixture(),"org.example","99")
    def test_not_installed(self):
        with self.assertRaises(Refused): permission_details(self.fixture().replace("User 0: installed=true","User 0: installed=false"),"org.example","0")
    def test_duplicate_user(self):
        with self.assertRaises(Refused): permission_details(self.fixture().replace("User 10:","User 0:"),"org.example","0")
    def test_wrong_package(self):
        with self.assertRaises(Refused): permission_details(self.fixture(),"org.other","0")
    def test_missing_runtime(self):
        text=self.fixture().replace("      runtime permissions:\n        android.permission.CAMERA: granted=true, flags=[ USER_SET]\n        android.permission.RECORD_AUDIO: granted=false\n","")
        self.assertIsNone(permission_details(text,"org.example","0")["runtime_permission_states"])
    def test_empty_runtime(self):
        text=self.fixture().replace("        android.permission.CAMERA: granted=true, flags=[ USER_SET]\n        android.permission.RECORD_AUDIO: granted=false\n","")
        self.assertEqual(permission_details(text,"org.example","0")["runtime_permission_states"],{})
    def test_unrequested_row(self):
        with self.assertRaises(Refused): permission_details(self.fixture().replace("android.permission.CAMERA: granted=true","android.permission.OTHER: granted=true"),"org.example","0")
    def test_duplicate_grant(self):
        text=self.fixture().replace("        android.permission.RECORD_AUDIO: granted=false","        android.permission.CAMERA: granted=false")
        with self.assertRaises(Refused): permission_details(text,"org.example","0")
    def test_malformed_grant(self):
        with self.assertRaises(Refused): permission_details(self.fixture().replace("granted=false","granted=maybe"),"org.example","0")
    def test_duplicate_packages_heading(self):
        with self.assertRaises(Refused): permission_details(self.fixture()+"Packages:\n","org.example","0")

class LifecycleTests(unittest.TestCase):
    def fixture(self):
        return ("Packages:\n  Package [org.example] (fixture):\n"
                "    versionName=1.2\n    versionCode=3 minSdk=26\n"
                "    pkgFlags=[ HAS_CODE ]\n    privateFlags=[ ]\n"
                "    User 0: installed=true hidden=false suspended=false stopped=false enabled=0\n"
                "    User 10: installed=true hidden=false suspended=false stopped=true enabled=3\n"
                "Queries:\n    User 0:\n")
    def test_state(self):
        self.assertEqual(lifecycle_record(self.fixture(),"org.example","0")["user_state"]["enabled"],0)
    def test_other_user(self):
        self.assertTrue(lifecycle_record(self.fixture(),"org.example","10")["user_state"]["stopped"])
    def test_missing_user(self):
        with self.assertRaises(Refused): lifecycle_record(self.fixture(),"org.example","9")
    def test_invalid_state(self):
        with self.assertRaises(Refused): lifecycle_record(self.fixture().replace("enabled=0","enabled=9"),"org.example","0")
    def test_duplicate_state(self):
        with self.assertRaises(Refused): lifecycle_record(self.fixture().replace("enabled=0","enabled=0 enabled=1"),"org.example","0")
    def test_missing_flags(self):
        with self.assertRaises(Refused): lifecycle_record(self.fixture().replace("    privateFlags=[ ]\n",""),"org.example","0")
    def test_component(self):
        self.assertEqual(component_package("priority=0\norg.example/.Home\n"),"org.example")
    def test_unknown_component(self):
        for value in ("null","No activity found","org.example/;id",""):
            self.assertIsNone(component_package(value))
    def plan(self,kind="third_party",home="org.home",ime="org.ime",fixture=None):
        state=lifecycle_record(fixture or self.fixture(),"org.example","0")
        return removal_plan("org.example","0",kind,state,home,ime)
    def test_review_not_approval(self):
        p=self.plan(); self.assertEqual(p["decision"],"review_required"); self.assertFalse(p["mutation_allowed"])
        self.assertIn("device_admin_and_owner_policy",p["unresolved_checks"])
    def test_system(self):
        self.assertIn("system_package",self.plan(kind="system")["known_blockers"])
    def test_home(self):
        self.assertIn("active_home",self.plan(home="org.example")["known_blockers"])
    def test_ime(self):
        self.assertIn("active_input_method",self.plan(ime="org.example")["known_blockers"])
    def test_unknown_roles(self):
        p=self.plan(home=None,ime=None)
        self.assertIn("current_home",p["unresolved_checks"]); self.assertIn("current_input_method",p["unresolved_checks"])
    def test_flag_protection(self):
        f=self.fixture().replace("HAS_CODE","SYSTEM UPDATED_SYSTEM_APP PERSISTENT").replace("privateFlags=[ ]","privateFlags=[ PRIVILEGED ]")
        p=self.plan(fixture=f); self.assertEqual(p["decision"],"blocked_protected")
        self.assertEqual(set(p["known_blockers"]),{"system_package","persistent_package","privileged_package"})
    def test_shared_user(self):
        f=self.fixture().replace("    pkgFlags=", "    sharedUser=synthetic\n    pkgFlags=")
        self.assertIn("shared_user",self.plan(fixture=f)["known_blockers"])

class CaptureTests(unittest.TestCase):
    def run_python(self, source, **kw):
        return bounded_capture([sys.executable, "-I", "-c", source], **kw)
    def test_dual_stream(self):
        code, out, err = self.run_python("import sys; print('ok'); print('note', file=sys.stderr)")
        self.assertEqual((code,out,err),(0,b"ok\n",b"note\n"))
    def test_exact_limit(self):
        self.assertEqual(self.run_python("import sys; sys.stdout.write('x'*64)", limit=64)[1], b"x"*64)
    def test_stdout_overflow(self):
        with self.assertRaises(Refused):
            self.run_python("import sys; sys.stdout.write('x'*1000000)", limit=64)
    def test_stderr_overflow(self):
        with self.assertRaises(Refused):
            self.run_python("import sys; sys.stderr.write('x'*1000000)", limit=64)
    def test_timeout(self):
        start=time.monotonic()
        with self.assertRaises(Refused):
            self.run_python("import time; time.sleep(10)", timeout=0.1)
        self.assertLess(time.monotonic()-start, 3)
    def test_exit_code(self):
        self.assertEqual(self.run_python("raise SystemExit(7)")[0],7)
    def test_env_allowlist(self):
        with patch.dict(os.environ, {"ADB_SERVER_SOCKET":"tcp:fake:5037","ANDROID_SERIAL":"fake","LD_PRELOAD":"fake"}):
            env=local_environment()
        self.assertEqual(set(env),{"HOME","PATH","LANG","LC_ALL"})
    def test_local_endpoint(self):
        with patch("tools.android_usb.require_local_server") as server, patch("tools.android_usb.bounded_capture", return_value=(0,b"device\n",b"")) as run:
            self.assertEqual(checked("/fake","-d","get-state"),"device\n")
        server.assert_called_once()
        self.assertEqual(run.call_args.args[0],["/fake","-H","127.0.0.1","-P","5037","-d","get-state"])
    def test_server_unavailable(self):
        with patch("tools.android_usb.socket.create_connection", side_effect=OSError):
            with self.assertRaises(Refused): require_local_server()
    def test_diagnostic_refuses(self):
        with patch("tools.android_usb.require_local_server"), patch("tools.android_usb.bounded_capture", return_value=(0,b"partial",b"warning")):
            with self.assertRaises(Refused): checked("/fake","devices","-l")
    def test_denial_refuses(self):
        with patch("tools.android_usb.require_local_server"), patch("tools.android_usb.bounded_capture", return_value=(0,b"Permission Denial",b"")):
            with self.assertRaises(Refused): checked("/fake","devices","-l")
    def test_invalid_utf8_refuses(self):
        with patch("tools.android_usb.require_local_server"), patch("tools.android_usb.bounded_capture", return_value=(0,bytes([255]),b"")):
            with self.assertRaises(Refused): checked("/fake","devices","-l")

if __name__=="__main__": unittest.main()
