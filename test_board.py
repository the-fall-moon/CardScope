"""Offline regressions. All host information and passwords here are synthetic."""
import json
import os
import queue
import secrets
import shlex
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import app
import dcmi_probe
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
            result = probe.sample()
            detail.assert_called_once_with(25)
        self.assertEqual(result["tasks"], [{"pid": 25}])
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

    def test_npu_snapshot_includes_owners_and_drops_finished_tasks(self):
        cid = "a" * 64
        rows = [(2, "Ascend", 800, 4096, [(41, 200)]),
                (5, "Ascend", 900, 4096, [(41, 300)])]
        reader = Mock(side_effect=[rows, [(2, "Ascend", 600, 4096, [])]])
        task = dict(pid=41, user="demo", container=cid, command="python train.py")
        with patch("probe.shutil.which", side_effect=lambda name: name != "nvidia-smi"), \
                patch("probe.detail", return_value=task) as detail, \
                patch("probe.run", return_value=cid + " worker\n") as run:
            occupied = probe.sample(reader)
            idle = probe.sample(reader)
        detail.assert_called_once_with(41)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][0], "docker")
        self.assertEqual(occupied["tasks"][0]["name"], "worker")
        self.assertEqual(occupied["tasks"][0]["command"], "python train.py")
        self.assertEqual([j["device"] for j in occupied["jobs"]], ["NPU 2", "NPU 5"])
        self.assertEqual((idle["jobs"], idle["tasks"]), ([], []))

    def test_failed_driver_falls_back_to_complete_smi_snapshot(self):
        def partial():
            yield (0, "Ascend", 100, 4096, [(12, 75)])
            raise RuntimeError("second device failed")

        smi = """| NPU ID | Name | Health | Power |
| 0 | Ascend | OK | 400 |
|   |        | NA | 180 / 4096 |
| NPU ID | Process id | Process name | Process memory(MB) |
| 0 | 32 | python | 90 |
"""
        with patch("probe.shutil.which", side_effect=lambda name: name == "npu-smi"), \
                patch("probe.run", return_value=smi) as run, \
                patch("probe.detail", side_effect=lambda pid: {"pid": pid}):
            result = probe.sample(partial)
        run.assert_called_once_with(["npu-smi", "info"])
        self.assertEqual([c["used"] for c in result["cards"]], [180])
        self.assertEqual(result["tasks"], [{"pid": 32}])

    def test_native_query_preserves_logical_ids_and_converts_process_bytes(self):
        class Driver:
            def dcmiv2_get_device_list(self, ids, size, capacity):
                ids[:2] = [4, 7]
                size._obj.value = 2
                return 0

            def dcmiv2_get_device_hbm_info(self, index, hbm):
                hbm._obj.used, hbm._obj.total = 500 + index, 8192
                return 0

            def dcmiv2_get_device_chip_info(self, index, chip):
                chip._obj.name = b"Ascend"
                return 0

            def dcmiv2_get_device_proc_mem_info(self, index, records, size):
                size._obj.value = int(index == 7)
                records[0].pid, records[0].bytes = 53, 123 * 1024**2
                return 0

        driver = Driver()
        self.assertEqual(dcmi_probe.query(driver), [
            (4, "Ascend", 504, 8192, []),
            (7, "Ascend", 507, 8192, [(53, 123)]),
        ])
        driver.dcmiv2_get_device_hbm_info = Mock(return_value=1)
        with self.assertRaises(RuntimeError):
            dcmi_probe.query(driver)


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
                    node.sample()
            connect.assert_called_once()

    def test_probe_reuses_channel_but_reads_a_new_snapshot(self):
        server = app.Server(self.config)
        server.client = Mock()
        transport = server.client.get_transport.return_value
        channel = transport.open_session.return_value
        channel.closed = False
        reader = channel.makefile.return_value
        reader.channel = channel
        reader.readline.side_effect = [b'{"tasks":[{"pid":9}]}\n', b'{"tasks":[]}\n']
        self.assertEqual(server.sample()["tasks"], [{"pid": 9}])
        self.assertEqual(server.sample()["tasks"], [])
        transport.open_session.assert_called_once()
        self.assertEqual(channel.sendall.call_args_list, [call(app.PROBE), call(b"\n")])
        server.close()
        channel.close.assert_called_once()

    def test_transport_timeout_does_not_repeat_a_slow_request(self):
        server = app.Server(self.config)
        server.client = Mock()
        with patch.object(server, "_read_sample", side_effect=TimeoutError) as read:
            with self.assertRaisesRegex(app.RequestError, "超时"):
                server.sample()
        read.assert_called_once_with(app.PROBE)
        self.assertIsNone(server.client)

    def test_native_worker_eof_retries_without_native_code(self):
        server = app.Server(self.config)
        server.client = Mock()
        first, second = Mock(), Mock()
        server.client.get_transport.return_value.open_session.side_effect = [first, second]
        for ch, data in [(first, b""), (second, b'{"tasks":[{"pid":10}]}\n')]:
            ch.makefile.return_value.channel = ch
            ch.makefile.return_value.readline.return_value = data
        self.assertEqual(server.sample()["tasks"], [{"pid": 10}])
        first.close.assert_called_once()
        second.sendall.assert_called_once_with(app.SMI_PROBE)
        self.assertNotIn(b"dcmiv2_init", app.SMI_PROBE)

    def test_idle_worker_exits_without_spontaneous_sampling(self):
        with patch("probe.select.select", return_value=([], [], [])) as wait, \
                patch("probe.sample", return_value={"tasks": []}) as collect, \
                patch("builtins.print"):
            probe.serve()
        collect.assert_called_once()
        self.assertEqual(wait.call_args.args[-1], 75)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_encrypted_roundtrip_and_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "servers.bin"
            fleet = app.Fleet(store=store)
            with patch.object(app.Server, "sample", return_value={"cards": []}):
                fleet.handle("add", dict(self.config, remember=True))
                fleet.handle("add", dict(self.config, host="192.0.2.10"))
            self.assertNotIn(self.config["password"].encode(), store.read_bytes())
            restored = app.Fleet(store=store)
            node, = restored.nodes.values()
            self.assertEqual(node.config["password"], self.config["password"])
            self.assertNotIn("password", restored.handle("list", {})["nodes"][0])
            restored.handle("remove", {"id": node.id})
            self.assertFalse(app.Fleet(store=store).nodes)


class DesktopTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows embedded runtime")
    def test_standalone_payload_reads_existing_encrypted_profile_without_system_python(self):
        runtime = app.HERE / ".build" / "runtime.zip"
        exe = app.HERE / "CardScope.exe"
        if not runtime.is_file() or not exe.is_file():
            self.skipTest("Build the desktop application before testing the embedded runtime")
        self.assertTrue(runtime.read_bytes() in exe.read_bytes(), "EXE has a stale embedded runtime")
        with tempfile.TemporaryDirectory(prefix="CardScope 单文件 ") as folder:
            root = Path(folder)
            with zipfile.ZipFile(runtime) as package:
                package.extractall(root)
            for script in ("app.py", "probe.py", "dcmi_probe.py"):
                self.assertEqual((root / script).read_bytes(), (app.HERE / script).read_bytes())
            profile = dict(ConnectionTests.config, remember=True, name="训练 · Demo")
            store = root / "CardScope" / "servers.bin"
            store.parent.mkdir()
            store.write_bytes(app.protect(json.dumps([profile]).encode()))
            env = dict(os.environ, LOCALAPPDATA=folder,
                       PATH=str(Path(os.environ["WINDIR"]) / "System32"),
                       PYTHONHOME=str(root / "absent"), PYTHONPATH=str(root / "absent"))
            code = (
                "import ctypes,runpy,sys; "
                "assert not ctypes.windll.kernel32.GetConsoleWindow(); "
                "assert sys.flags.isolated; "
                "runpy.run_path('app.py',run_name='__main__')"
            )
            with subprocess.Popen(
                [str(root / "python" / "pythonw.exe"), "-I", "-B", "-u", "-X", "utf8", "-c", code],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
            ) as proc:
                try:
                    proc.stdin.write(b'{"seq":9,"op":"list","args":{}}\n')
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=6), 0)
                    self.assertNotIn(profile["password"].encode(), line)
                    response = json.loads(line)
                    self.assertTrue(response["save"])
                    self.assertEqual(response["nodes"][0]["name"], profile["name"])
                finally:
                    if proc.poll() is None:
                        proc.kill()

    @unittest.skipUnless(os.name == "nt", "Windows PE")
    def test_window_launcher_has_no_console(self):
        launcher = app.HERE / "CardScope.exe"
        if not launcher.exists():
            self.skipTest("Run desktop/build.ps1 to test the compiled launcher")
        desktop = launcher.read_bytes()
        self.assertTrue("pythonw.exe".encode("utf-16le") in desktop)
        with zipfile.ZipFile(app.HERE / ".build" / "runtime.zip") as archive:
            collector = archive.read("python/pythonw.exe")
        for data in (desktop, collector):
            pe = struct.unpack_from("<I", data, 0x3C)[0]
            self.assertEqual(data[pe:pe + 4], b"PE\x00\x00")
            # IMAGE_OPTIONAL_HEADER.Subsystem = IMAGE_SUBSYSTEM_WINDOWS_GUI
            self.assertEqual(struct.unpack_from("<H", data, pe + 24 + 68)[0], 2)

    def test_window_pipe_owns_service_lifetime(self):
        # No SSH access, local ports, existing profiles or user data are needed.
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(
            [sys.executable, "-B", str(app.HERE / "app.py"), "--temporary", "--profile-stdin"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, LOCALAPPDATA=tmp),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proc:
            try:
                profile = dict(ConnectionTests.config, name="示例 · 训练")
                proc.stdin.write(json.dumps(profile, ensure_ascii=False).encode() + b"\n")
                proc.stdin.write(b'{"seq":42,"op":"list","args":{}}\n')
                proc.stdin.flush()
                line = proc.stdout.readline()
                response = json.loads(line)
                self.assertNotIn(profile["password"].encode(), line)
                self.assertFalse(response["save"])
                self.assertEqual(response["seq"], 42)
                node, = response["nodes"]
                self.assertEqual(node["name"], profile["name"])
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=4), 0)
                self.assertFalse(list(Path(tmp).rglob("servers.bin")))
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_slow_host_does_not_block_another_reply(self):
        unblock = threading.Event()
        slow = threading.Event()
        messages = queue.Queue()

        def handle(op, args):
            if args["id"] == "slow":
                slow.set()
                unblock.wait(5)
            return {"host": args["id"]}

        def requests():
            yield b'{"seq":1,"op":"sample","args":{"id":"slow"}}\n'
            self.assertTrue(slow.wait(3))
            yield b'{"seq":2,"op":"sample","args":{"id":"fast"}}\n'

        output = Mock(write=messages.put)
        try:
            app.serve_pipe(Mock(handle=handle), requests(), output)
            self.assertEqual(json.loads(messages.get(timeout=3)), {"seq": 2, "host": "fast"})
        finally:
            unblock.set()
        self.assertEqual(json.loads(messages.get(timeout=3)), {"seq": 1, "host": "slow"})

    def test_first_contact_does_not_save_a_server(self):
        fleet = app.Fleet(store=None)
        request = dict(seq=3, op="add", args=dict(ConnectionTests.config, fingerprint=""))
        key = ConnectionTests.config["fingerprint"]
        messages = queue.Queue()
        with patch.object(app.Server, "sample", side_effect=app.FirstContact(key)):
            app.serve_pipe(fleet, [json.dumps(request).encode()], Mock(write=messages.put))
            self.assertEqual(json.loads(messages.get(timeout=3)), {"seq": 3, "fingerprint": key})
        self.assertEqual(fleet.handle("list", {})["nodes"], [])


if __name__ == "__main__":
    unittest.main()
