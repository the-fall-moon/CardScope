"""Offline regressions. All host information and passwords here are synthetic."""
import json
import os
import secrets
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

import app
import probe


class DeviceTests(unittest.TestCase):
    def test_950_hbm_and_host_pid(self):
        cards, jobs, warnings = probe.ascend("""
| NPU ID | Name | Health | Power(W) Temp(C) Hugepages-Usage(page) |
| 0 | Ascend950DT | OK | 392.0 49 0 / 0 |
|   |             | NA | 0 0 / 0 5088 / 98304 |
| 1 | Ascend950DT | OK | 391.0 49 0 / 0 |
|   |             | NA | 0 0 / 0 4800 / 98304 |
| NPU ID | Process id | Process name | Process memory(MB) | Process id in container |
| 0 | 23004 | python | 302 | 2 |
| No running processes found in NPU 1 |
""")
        self.assertEqual([c["used"] for c in cards], [5088, 4800])
        self.assertEqual(cards[0]["total"], 98304)
        self.assertEqual(jobs, [dict(pid=23004, device="NPU 0", used=302)])
        self.assertFalse(warnings)

    def test_multi_chip_device_mapping(self):
        cards, jobs, _ = probe.ascend("""
| NPU Name | Health | Power(W) Temp(C) Hugepages-Usage(page) |
| Chip Device | Bus-Id | AICore(%) Memory-Usage(MB) HBM-Usage(MB) |
| 1 910B | OK | 100 48 0 / 0 |
| 0 2 | NA | 0 0 / 0 33 / 65536 |
| 1 3 | NA | 0 0 / 0 44 / 65536 |
| NPU Chip | Process id | Process name | Process memory(MB) |
| 1 1 | 300 | train | 22 |
""")
        self.assertEqual([c["id"] for c in cards], ["NPU 2", "NPU 3"])
        self.assertEqual(jobs[0]["device"], "NPU 3")

    def test_sixteen_gpus_and_one_pid_across_devices(self):
        gpu = """
<gpu><product_name>NVIDIA H100</product_name>
<fb_memory_usage><total>81920 MiB</total><used>3032 MiB</used></fb_memory_usage>
<processes><process_info><pid>25</pid><type>C</type>
<used_memory>3000 MiB</used_memory></process_info></processes></gpu>"""
        xml = "<nvidia_smi_log>" + gpu * 16 + "</nvidia_smi_log>"
        with patch("probe.shutil.which", side_effect=lambda name: name == "nvidia-smi"), \
                patch("probe.run", return_value=xml), \
                patch("probe.detail", return_value={"pid": 25}) as detail:
            overview = probe.sample()
            detail.assert_not_called()
            result = probe.sample(True)
            detail.assert_called_once_with(25)
        self.assertEqual(overview["tasks"], [])
        self.assertEqual(len(result["cards"]), 16)
        self.assertEqual(result["cards"][-1]["used"], 3032)
        self.assertEqual(result["jobs"][-1], dict(pid=25, used=3000, device="GPU 15"))

    def test_unavailable_memory_does_not_look_idle(self):
        cards, jobs, notes = probe.nvidia("""
<nvidia_smi_log><gpu><fb_memory_usage><total>81920 MiB</total><used>N/A</used>
</fb_memory_usage><processes>N/A</processes></gpu></nvidia_smi_log>""")
        self.assertIsNone(cards[0]["used"])
        self.assertFalse(jobs)
        self.assertTrue(notes)


class ProcessTests(unittest.TestCase):
    def test_paths_command_and_launcher(self):
        cid = "a" * 64
        args = ["python", "一 long.py", "", "don't", "x\ny", "a" * 70000]
        files = {
            "/proc/88/status": "NSpid:\t88 12\nUid:\t1000\nPPid:\t23\n",
            "/proc/88/cgroup": "0::/system.slice/docker-" + cid + ".scope\n",
            "/proc/88/cmdline": "\0".join(args) + "\0",
            "/proc/23/comm": "pt_elastic\n",
            "/proc/23/cmdline": "torchrun\0my file.py\0",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "88"
            path.mkdir()
            fields = [b"PWD=/old", b"IGNORED=test", b"CARDSCOPE_DIR=/run", b""]
            (path / "environ").write_bytes(b"\0".join(fields))
            dirs = probe.paths(str(path))
        self.assertEqual(dirs, dict(launch="/run", pwd="/old", cwd=None))
        dirs["cwd"] = "/current"
        user = SimpleNamespace(pw_name="research")
        with patch.dict(sys.modules, pwd=SimpleNamespace(getpwuid=lambda uid: user)), \
                patch("probe.read", side_effect=files.__getitem__), \
                patch("probe.link", return_value="mount"), \
                patch("probe.paths", return_value=dirs):
            task = probe.detail(88)
        self.assertEqual(shlex.split(task["command"]), args)
        self.assertEqual(task["parent"]["command"], "torchrun 'my file.py'")
        self.assertEqual((task["kind"], task["container"], task["inner"]), ("Docker", cid, 12))
        self.assertEqual((task["pwd"], task["cwd"], task["launch"]), ("/old", "/current", "/run"))

    def test_host_and_container_runtime(self):
        self.assertEqual(probe.runtime("0::/user.slice", False, "a", "a"), ("宿主机", None))
        cid = "b" * 64
        self.assertEqual(probe.runtime("1:cpu:/docker/" + cid, False, "b", "a"),
                         ("Docker", cid))
        self.assertEqual(probe.runtime("0::/kubepods/cri-containerd-" + cid + ".scope",
                                       True, "b", "a"), ("containerd", cid))

    def test_exited_and_unreadable_pid(self):
        with patch.dict(sys.modules, pwd=Mock()), patch("probe.read", side_effect=[
                FileNotFoundError(), PermissionError()]):
            self.assertIn("退出", probe.detail(11)["warning"])
            self.assertIn("无权", probe.detail(12)["warning"])


class ConnectionTests(unittest.TestCase):
    config = dict(host="192.0.2.9", port=22, password=secrets.token_urlsafe(18),
                  user="demo", fingerprint="SHA256:" + "a" * 43)

    def test_first_contact_and_changed_key(self):
        key = SimpleNamespace(fingerprint=self.config["fingerprint"])
        with self.assertRaises(app.FirstContact):
            app.VerifyHost("").missing_host_key(None, None, key)
        app.VerifyHost(key.fingerprint).missing_host_key(None, None, key)
        with self.assertRaises(app.RequestError):
            app.VerifyHost("different").missing_host_key(None, None, key)

    def test_invalid_ip(self):
        with self.assertRaises(app.RequestError):
            app.Server(dict(self.config, host="not an IP"))

    def test_failed_logins_do_not_repeat(self):
        node = app.Server(self.config)
        with patch.object(node, "connect", side_effect=app.paramiko.AuthenticationException) as connect:
            for _ in range(2):
                with self.assertRaises(app.RequestError):
                    node.sample(False)
            connect.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_encrypted_roundtrip_and_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "servers.bin"
            fleet = app.Fleet(store=store)
            with patch.object(app.Server, "sample", return_value={"cards": []}):
                fleet.handle("/api/add", dict(self.config, remember=True))
                fleet.handle("/api/add", dict(self.config, host="192.0.2.10"))
            self.assertNotIn(self.config["password"].encode(), store.read_bytes())
            restored = app.Fleet(store=store)
            node, = restored.nodes.values()
            self.assertEqual(node.config["password"], self.config["password"])
            self.assertNotIn("password", restored.handle("/api/list", {})["nodes"][0])
            restored.handle("/api/remove", {"id": node.id})
            self.assertFalse(app.Fleet(store=store).nodes)


class DesktopTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PE")
    def test_window_launcher_has_no_console(self):
        launcher = app.HERE / "CardScope.exe"
        if not launcher.exists():
            self.skipTest("Run desktop/build.ps1 to test the compiled launcher")
        data = launcher.read_bytes()
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        self.assertEqual(data[pe:pe + 4], b"PE\x00\x00")
        # IMAGE_OPTIONAL_HEADER.Subsystem = IMAGE_SUBSYSTEM_WINDOWS_GUI
        self.assertEqual(struct.unpack_from("<H", data, pe + 24 + 68)[0], 2)

    def test_window_pipe_owns_service_lifetime(self):
        # A simulated profile is sent on the same pipe held by the real window.
        # Reading /api/list must not trigger an SSH connection.
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, "-B", str(app.HERE / "app.py"), "--desktop", "--profile-stdin"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, LOCALAPPDATA=tmp),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proc:
            try:
                proc.stdin.write(json.dumps(ConnectionTests.config).encode() + b"\n")
                proc.stdin.flush()
                url = urlsplit(proc.stdout.readline().decode().strip())
                self.assertEqual(url.hostname, "127.0.0.1")
                request = Request("http://" + url.netloc + "/api/list", data=b"{}",
                                  headers={"X-CardScope": url.fragment})
                with build_opener(ProxyHandler({})).open(request, timeout=3) as response:
                    node, = json.load(response)["nodes"]
                    self.assertEqual(node["host"], ConnectionTests.config["host"])
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=4), 0)
                with socket.socket() as sock:
                    sock.settimeout(0.3)
                    self.assertNotEqual(sock.connect_ex((url.hostname, url.port)), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()


if __name__ == "__main__":
    unittest.main()
