"""Read-only samples, one per request over the owning SSH channel."""
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET


def number(value):
    m = re.match(r"\s*(\d+)", value or "")
    return int(m[1]) if m else None


def device(kind, index, model, used=None, total=None):
    return dict(id=kind + " " + str(index), model=model, used=used, total=total)


def allocation(card, pid, memory):
    return dict(device=card["id"], pid=int(pid), used=memory)


def nvidia(data):
    root = ET.fromstring(data)
    cards, jobs, warnings = [], [], []
    for i, gpu in enumerate(root.findall("gpu")):
        card = device(
            "GPU", i, gpu.findtext("product_name", "NVIDIA"),
            number(gpu.findtext("fb_memory_usage/used")),
            number(gpu.findtext("fb_memory_usage/total")),
        )
        cards.append(card)
        processes = gpu.find("processes")
        if processes is None or (processes.text or "").strip() == "N/A":
            warnings.append(card["id"] + " 无法读取进程表")
        for process in gpu.findall("processes/process_info"):
            pid = number(process.findtext("pid"))
            if pid:
                jobs.append(allocation(card, pid, number(process.findtext("used_memory"))))
            else:
                warnings.append(card["id"] + " 存在不可见的进程")
    return cards, jobs, warnings


def ascend(data):
    """Support flat NPU IDs (950) and the NPU/Chip/Device table (910)."""
    cards, jobs, warnings = [], [], []
    lookup = {}
    physical = None
    flat = in_processes = False
    for line in data.splitlines():
        if not line.strip().startswith("|"):
            continue
        cols = [x.strip() for x in line.strip().strip("|").split("|")]
        first = cols[0].split()
        if re.search(r"Process\s+id\b", line, re.I):
            in_processes = True
            continue
        if in_processes:
            if "No running processes" in line:
                continue
            if len(cols) < 4 or not cols[1].isdigit():
                if line.strip("| "):
                    warnings.append("部分 NPU 进程记录不可读")
                continue
            key = tuple(first[:1 if flat else 2])
            if key in lookup:
                jobs.append(allocation(lookup[key], cols[1], number(cols[3])))
            else:
                warnings.append("部分 NPU 进程无法匹配到设备")
            continue
        if "NPU" in cols[0] and "Name" in line:
            flat = "NPU ID" in cols[0]
            continue
        if len(cols) < 3:
            continue
        # The second row holds utilization and HBM. The first may have
        # hugepage counters, which must never be used as device memory.
        if physical is not None and (not first or first[0] in ("-", "NA")
                                    or (len(first) >= 2 and first[1].isdigit())):
            key = (physical,) if flat else (physical, first[0] if first else "0")
            index = physical if flat else (first[-1] if first else physical)
            pairs = re.findall(r"(\d+)\s*/\s*(\d+)", cols[-1])
            used, total = map(int, pairs[-1]) if pairs else (None, None)
            card = device("NPU", index, model, used, total)
            if any(c["id"] == card["id"] for c in cards):
                card["id"] = "NPU " + ".".join(key)
            lookup[key] = card
            cards.append(card)
            if flat:
                physical = None
        elif first and first[0].isdigit():
            physical = first[0]
            model = cols[1] if flat else " ".join(first[1:]) or "Ascend"
    if not in_processes:
        warnings.append("NPU 未返回进程表")
    return cards, jobs, warnings


def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def link(path):
    try:
        return os.readlink(path)
    except OSError:
        return None


def command(path):
    argv = read(path + "/cmdline").split("\0")
    if argv[-1] == "":
        argv.pop()
    return " ".join(shlex.quote(arg) for arg in argv) if argv else None


def paths(path):
    # Only these two path fields leave the process. PWD can be inherited
    # unchanged across chdir(), so preserve cwd as independent evidence.
    values = {}
    try:
        with open(path + "/environ", "rb") as f:
            for pair in f.read().split(b"\0"):
                key, _, value = pair.partition(b"=")
                if key in (b"PWD", b"CARDSCOPE_DIR") and value.startswith(b"/"):
                    values[key] = value.decode("utf-8", "replace")
    except OSError:
        pass
    return dict(cwd=link(path + "/cwd"), pwd=values.get(b"PWD"),
                launch=values.get(b"CARDSCOPE_DIR"))


def runtime(cgroup, nested, mount, host_mount):
    match = re.search(r"(?:^|/)(?:(docker|cri-containerd|crio|libpod)[/-])?"
                      r"([a-f0-9]{64})(?:\.scope)?(?:$|/)", cgroup, re.M)
    if match:
        kind = {"docker": "Docker", "cri-containerd": "containerd",
                "crio": "CRI-O", "libpod": "Podman"}.get(match[1], "容器")
        return kind, match[2]
    if nested or "kubepods" in cgroup or "/lxc/" in cgroup:
        return "容器 / 独立 PID 空间", None
    if not mount or not host_mount:
        return "环境未知", None
    return ("宿主机" if mount == host_mount else "独立挂载空间"), None


def detail(pid, root="/proc"):
    import pwd

    path = root + "/" + str(pid)
    info = dict(pid=pid)
    try:
        status = dict(line.split(":", 1) for line in read(path + "/status").splitlines()
                      if ":" in line)
        ns = status.get("NSpid", "").split()
        if len(ns) > 1:
            info["inner"] = int(ns[-1])
        uid = int(status["Uid"].split()[0])
        try:
            info["user"] = pwd.getpwuid(uid).pw_name
        except KeyError:
            info["user"] = str(uid)
        info.update(paths(path), exe=link(path + "/exe"))
        mount = link(path + "/ns/mnt")
        kind, container = runtime(read(path + "/cgroup"), len(ns) > 1,
                                  mount, link(root + "/1/ns/mnt"))
        info.update(kind=kind, container=container)
        info["command"] = command(path)
        # Keep the direct distributed launcher as well as worker argv.
        parent = int(status["PPid"])
        parent_path = root + "/" + str(parent)
        if parent > 1 and mount and mount == link(parent_path + "/ns/mnt"):
            try:
                name = read(parent_path + "/comm").strip()
                if re.match(r"(pt_elastic|torchrun|python|accelerate|deepspeed|mpirun|"
                            r"mpiexec|srun|bash|sh|zsh|ray)", name):
                    info["parent"] = dict(pid=parent, command=command(parent_path),
                                          cwd=link(parent_path + "/cwd"))
            except OSError:
                pass
    except PermissionError:
        info["warning"] = "账号无权读取部分进程信息"
    except OSError:
        info["warning"] = "进程已退出或信息不可读"
    return info


def run(args, timeout=8):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=timeout,
                                   env=dict(os.environ, LC_ALL="C")).decode("utf-8", "replace")


def fast_ascend(query):
    """Use a complete DCMI snapshot or discard it and run the original command."""
    try:
        cards, jobs = [], []
        for index, model, used, total, processes in query():
            card = device("NPU", index, model, used, total)
            cards.append(card)
            jobs.extend(allocation(card, pid, memory) for pid, memory in processes)
        if cards:
            return cards, jobs, []
    except (OSError, AttributeError, RuntimeError, ValueError):
        pass
    return None


def sample(dcmi=None):
    cards, jobs, warnings = [], [], []
    for args, parse in [(["npu-smi", "info"], ascend), (["nvidia-smi", "-q", "-x"], nvidia)]:
        if not shutil.which(args[0]):
            continue
        try:
            fast = fast_ascend(dcmi) if dcmi and parse is ascend else None
            items, entries, notes = fast or parse(run(args))
            if not items:
                warnings.append(args[0] + " 没有返回可识别的设备")
            cards.extend(items)
            jobs.extend(entries)
            warnings.extend(notes)
        except (subprocess.SubprocessError, OSError, ET.ParseError, ValueError):
            warnings.append(args[0] + " 采集失败，请检查驱动和权限")
    if not cards:
        return {"error": " · ".join(warnings) or "未找到 npu-smi 或 nvidia-smi，请检查 SSH 的 PATH"}
    if any(not c["total"] or c["used"] is None for c in cards):
        warnings.append("部分设备的显存读数不可用")
    tasks = [detail(pid) for pid in sorted({j["pid"] for j in jobs})]
    if any(t.get("container") for t in tasks) and shutil.which("docker"):
        try:
            listing = run(["docker", "--host", "unix:///var/run/docker.sock", "ps",
                           "--no-trunc", "--format", "{{.ID}} {{.Names}}"], 3)
            names = dict(line.split(None, 1) for line in listing.splitlines() if line)
            for task in tasks:
                if task.get("container") in names:
                    task.update(kind="Docker", name=names[task["container"]])
        except (subprocess.SubprocessError, OSError, ValueError):
            pass
    return dict(cards=cards, jobs=jobs, tasks=tasks, warnings=list(dict.fromkeys(warnings)))


def serve(dcmi=None):
    # Idle connections expire even if the client dies without a clean SSH EOF.
    stream = sys.stdin.buffer
    while True:
        print(json.dumps(sample(dcmi), separators=(",", ":")), flush=True)
        if not select.select([stream], [], [], 75)[0] or stream.read(1) != b"\n":
            return


if __name__ == "__main__":
    print(json.dumps(sample()))
