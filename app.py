"""CardScope SSH collector. Only the desktop process owns the input/output pipes."""
import argparse
import ctypes
import ipaddress
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

import paramiko

HERE = Path(__file__).resolve().parent
_BASE = (HERE / "probe.py").read_bytes()
PROBE = b"\n".join((_BASE, (HERE / "dcmi_probe.py").read_bytes(), b"serve(dcmi_query)"))
SMI_PROBE = _BASE + b"\nserve()\n"
MAX_RESULT = 16 * 1024 * 1024
STORE = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "CardScope" / "servers.bin"


def protect(data, decrypt=False):
    """Windows current-user DPAPI, no plaintext temporary file."""
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("ptr", ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data)
    source, result = Blob(len(data), ctypes.addressof(buf)), Blob()
    api = ctypes.windll.crypt32
    crypt = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not crypt(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.ptr, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.ptr))


class RequestError(Exception):
    pass


class VerifyHost(paramiko.MissingHostKeyPolicy):
    def __init__(self, fingerprint):
        self.expected = fingerprint

    def missing_host_key(self, client, hostname, key):
        if not self.expected:
            raise FirstContact(key.fingerprint)
        if self.expected != key.fingerprint:
            raise RequestError("服务器指纹变化，已停止连接。请先向管理员核实。")


class FirstContact(Exception):
    pass


def validate(data):
    try:
        host = str(ipaddress.ip_address(data["host"].strip()))
        port = int(data.get("port", 22))
        if "%" in host or not 1 <= port <= 65535:
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise RequestError("请输入有效的 IP 地址和 SSH 端口")
    user, password = data.get("user"), data.get("password")
    name = data.get("name") or host
    if not all(isinstance(x, str) and x.strip() for x in [user, password, name]):
        raise RequestError("请填写登录账号和密码")
    if len(name) > 64 or len(user) > 128:
        raise RequestError("服务器名称或用户名过长")
    fingerprint = data.get("fingerprint", "")
    if fingerprint and not re.fullmatch(r"SHA256:[a-zA-Z0-9+/]{43}", fingerprint):
        raise RequestError("SSH 指纹格式无效")
    return dict(host=host, port=port, name=name.strip(), user=user.strip(), password=password,
                fingerprint=fingerprint, remember=bool(data.get("remember") and os.name == "nt"))


class Server:
    def __init__(self, config):
        self.config = validate(config)
        self.id = secrets.token_hex(10)
        self.lock = threading.Lock()
        self.client = None
        self.reader = None
        self.retired = False
        self.auth_failed = False

    @property
    def address(self):
        return self.config["host"], self.config["port"]

    def public(self):
        return dict(id=self.id, **{k: self.config[k] for k in
                                    ("host", "port", "name", "user", "remember")})

    def close_probe(self):
        if self.reader is not None:
            self.reader.channel.close()
            self.reader = None

    def close(self):
        self.close_probe()
        if self.client:
            self.client.close()
            self.client = None

    def connect(self):
        if self.client and self.client.get_transport().is_active():
            return
        self.close()
        self.client = paramiko.SSHClient()
        cfg = self.config
        self.client.set_missing_host_key_policy(VerifyHost(cfg["fingerprint"]))
        host, port = self.address
        self.client.connect(host, port, username=cfg["user"], password=cfg["password"],
                            timeout=6, auth_timeout=8, banner_timeout=8, channel_timeout=8,
                            allow_agent=False, look_for_keys=False)

    def _read_sample(self, program):
        # Only the fixed source is executable. After the first response, each
        # newline requests one fresh sample, with no new SSH command or login.
        if self.reader is None or self.reader.channel.closed:
            channel = self.client.get_transport().open_session(timeout=8)
            channel.settimeout(23)
            self.reader = channel.makefile("rb")
            channel.exec_command(
                "python3 -I -B -u -c 'import sys; "
                f"exec(sys.stdin.buffer.read({len(program)}), dict(__name__=\"cardscope\"))'"
            )
            channel.sendall(program)
        else:
            self.reader.channel.sendall(b"\n")
        raw = self.reader.readline(MAX_RESULT)
        if len(raw) >= MAX_RESULT:
            raise RequestError("返回的进程信息超过 16 MiB")
        if not raw.endswith(b"\n"):
            raise EOFError
        return json.loads(raw)

    def _snapshot(self):
        try:
            return self._read_sample(PROBE)
        except TimeoutError:
            # A transport timeout is already longer than the native watchdog.
            # Don't repeat that wait on an unresponsive connection.
            raise
        except (EOFError, OSError, json.JSONDecodeError):
            self.close_probe()
            if not self.client.get_transport().is_active():
                raise
        # If the native reader exited or produced invalid output, use a new
        # channel with no native library calls for the rest of this session.
        try:
            return self._read_sample(SMI_PROBE)
        except EOFError:
            raise RequestError("远端采集失败，请检查 Linux 上的 Python 3.8+ 和命令权限")

    def sample(self):
        with self.lock:
            if self.retired:
                raise RequestError("服务器已移除")
            if self.auth_failed:
                raise RequestError("登录失败，已停止自动登录。请核对凭据后移除并重新添加。")
            try:
                self.connect()
                result = self._snapshot()
                if "error" in result:
                    raise RequestError(result["error"])
                result["time"] = int(time.time() * 1000)
                return result
            except paramiko.AuthenticationException:
                self.close()
                self.auth_failed = True
                raise RequestError("SSH 登录失败，请核对账号和密码")
            except (OSError, EOFError, paramiko.SSHException):
                self.close()
                raise RequestError("SSH 连接中断或超时，请检查网络、VPN 和端口")
            except (ValueError, TypeError):
                self.close()
                raise RequestError("采集结果无法解析，请检查远程登录脚本输出")
            except Exception:
                self.close()
                raise


class Fleet:
    def __init__(self, presets=(), store=STORE):
        self.lock = threading.Lock()
        self.nodes = {}
        self.store = store
        self.saved = {}
        for cfg in presets:
            self.insert(Server(cfg))
        if os.name == "nt" and store is not None and store.exists():
            for cfg in json.loads(protect(store.read_bytes(), decrypt=True)):
                node = Server(cfg)
                self.saved[node.address] = node.config
                if not any(n.address == node.address for n in self.nodes.values()):
                    self.insert(node)

    def insert(self, node):
        if any(n.address == node.address for n in self.nodes.values()):
            raise RequestError("该 IP 和端口已添加")
        self.nodes[node.id] = node

    def persist(self, node, remove=False):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        data = self.saved.copy()
        if remove:
            data.pop(node.address)
        else:
            data[node.address] = node.config
        tmp = self.store.with_suffix(".tmp")
        tmp.write_bytes(protect(json.dumps(list(data.values())).encode()))
        tmp.replace(self.store)
        self.saved = data

    def handle(self, route, args):
        if route == "list":
            with self.lock:
                return dict(nodes=[n.public() for n in self.nodes.values()], save=os.name == "nt" and self.store is not None)
        if route == "add":
            node = Server(args)
            if self.store is None:
                node.config["remember"] = False
            with self.lock:
                if any(n.address == node.address for n in self.nodes.values()):
                    raise RequestError("该 IP 和端口已添加")
            try:
                sample = node.sample()
                with self.lock:
                    self.insert(node)
                    if node.config["remember"]:
                        try:
                            self.persist(node)
                        except OSError:
                            del self.nodes[node.id]
                            raise
                return dict(node=node.public(), sample=sample)
            except Exception:
                node.close()
                raise
        with self.lock:
            node = self.nodes.get(args.get("id"))
            if not node:
                raise RequestError("服务器已移除")
            if route == "remove":
                del self.nodes[node.id]
                if node.config["remember"]:
                    try:
                        self.persist(node, remove=True)
                    except OSError:
                        self.insert(node)
                        raise
            elif route != "sample":
                raise RequestError("接口不存在")
        if route == "remove":
            with node.lock:
                node.retired = True
                node.close()
            return {}
        return node.sample()


def serve_pipe(fleet, source, output):
    """One UTF-8 JSON line per call. SSH waits on one host never block another."""
    writer = threading.Lock()

    def reply(request):
        try:
            data = fleet.handle(request["op"], request["args"])
        except FirstContact as e:
            data = dict(fingerprint=str(e))
        except RequestError as e:
            data = dict(error=str(e))
        except OSError:
            data = dict(error="读写本地加密配置失败")
        except Exception:
            data = dict(error="请求处理失败")
        data["seq"] = request["seq"]
        response = json.dumps(data, separators=(",", ":")).encode("ascii") + b"\n"
        with writer:
            output.write(response)
            output.flush()

    for line in source:
        request = json.loads(line)
        threading.Thread(target=reply, args=(request,), daemon=True).start()
        del request, line


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile-stdin", action="store_true")
    parser.add_argument("--temporary", action="store_true")
    args = parser.parse_args()
    profiles = [json.loads(sys.stdin.buffer.readline())] if args.profile_stdin else []
    fleet = Fleet(profiles, store=None if args.temporary else STORE)
    try:
        serve_pipe(fleet, sys.stdin.buffer, sys.stdout.buffer)
    finally:
        for node in list(fleet.nodes.values()):
            node.close()


if __name__ == "__main__":
    main()
