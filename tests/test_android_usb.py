# SPDX-License-Identifier: Apache-2.0
import argparse
import unittest
from tools.android_usb import (Device, Refused, parse_usb, parse_packages,
                               parse_processes, parse_services, parse_details)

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
        self.calls=[]
        self.third="package:org.example\n"
    def run_adb(self, adb, *args):
        self.calls.append(args)
        if args==("devices","-l"): return self.inventory
        if args==("-d","get-serialno"): return "fake\n"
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
if __name__=="__main__": unittest.main()
