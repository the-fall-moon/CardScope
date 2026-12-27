"""Optional DCMI v2 reader for the SSH probe, using the driver on the host."""
import ctypes as c
import signal
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache


# Native layouts from the installed driver's dcmi_interface_api.h.
class Chip(c.Structure):
    _fields_ = [
        ("chip_type", c.c_char * 32), ("name", c.c_char * 32),
        ("version", c.c_char * 32), ("cores", c.c_uint), ("npu_name", c.c_char * 32),
    ]


class HBM(c.Structure):
    _fields_ = [
        ("total", c.c_ulonglong), ("frequency", c.c_uint), ("used", c.c_ulonglong),
        ("temperature", c.c_int), ("bandwidth", c.c_uint),
    ]


class ProcessMemory(c.Structure):
    _fields_ = [("pid", c.c_int), ("bytes", c.c_ulong)]


def check(status):
    if status:
        raise RuntimeError("DCMI query failed")


@lru_cache(maxsize=1)
def load_driver():
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    driver = c.CDLL("/usr/local/Ascend/driver/lib64/driver/libdcmi.so")
    check(driver.dcmiv2_init())
    return driver


def query(driver):
    ids = (c.c_int * 64)()
    count = c.c_int()
    check(driver.dcmiv2_get_device_list(ids, c.byref(count), len(ids)))
    devices = list(ids[:count.value])
    if not 0 < count.value < len(ids) or len(set(devices)) != count.value:
        raise ValueError("Incomplete device inventory")

    def memory(index):
        hbm = HBM()
        check(driver.dcmiv2_get_device_hbm_info(index, c.byref(hbm)))
        if not hbm.total or hbm.used > hbm.total:
            raise ValueError("Invalid HBM counters")
        return hbm.used, hbm.total

    # Only the slow per-device HBM calls need concurrency. Never share output buffers.
    with ThreadPoolExecutor(max_workers=min(8, len(devices))) as pool:
        readings = list(pool.map(memory, devices))

    result = []
    for index, (used, total) in zip(devices, readings):
        chip = Chip()
        check(driver.dcmiv2_get_device_chip_info(index, c.byref(chip)))
        name = chip.name.decode("utf-8").strip()
        if not name:
            raise ValueError("Unknown device model")
        records = (ProcessMemory * 1024)()
        size = c.c_int(len(records))
        check(driver.dcmiv2_get_device_proc_mem_info(index, records, c.byref(size)))
        if not 0 <= size.value < len(records):
            raise ValueError("Incomplete process list")
        processes = []
        for proc in records[:size.value]:
            if proc.pid <= 0:
                raise ValueError("Invalid process ID")
            processes.append((proc.pid, proc.bytes // (1024 * 1024)))
        result.append((index, name, used, total, processes))
    return result


def dcmi_query():
    # Bound even a blocked native call. The client retries a terminated probe
    # using only npu-smi. Never cache device, memory, or process information.
    signal.alarm(3)
    try:
        return query(load_driver())
    finally:
        signal.alarm(0)
