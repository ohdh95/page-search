#!/usr/bin/env python3
"""Host QMP NAND counters. Dry-run by default; never boots/stops a VM or clears cache."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys

READ_FIELDS = ("cxl_demand_read", "cxl_write_fetch", "nvme_read",
               "nvme_write_fetch", "prefetch", "gc", "other")
PREFETCH_PAGE_FIELDS = ("prefetch_new_pages", "prefetch_resident_skips")
MAX_LINE = 128 * 1024


class CounterError(RuntimeError):
    pass


def validate_snapshot(value):
    if not isinstance(value, str):
        raise CounterError("nand-read-stats must return a JSON string")
    data = json.loads(value)
    if not isinstance(data, dict) or data.get("schema") not in (
            "femu-nand-reads-v1", "femu-nand-reads-v2"):
        raise CounterError("unsupported NAND counter schema")
    if data.get("count_point") != "model_issue":
        raise CounterError("wrong counter semantics")
    for key in (*READ_FIELDS, "total", "generation", "page_bytes", "cxl_read_unmapped_programs",
                "femu_mode", "device_prefetch_degree", "cxl_skip_ftl"):
        if type(data.get(key)) is not int or not 0 <= data[key] < (1 << 64):
            raise CounterError(f"invalid counter: {key}")
    if data["page_bytes"] == 0 or data["total"] != sum(data[key] for key in READ_FIELDS):
        raise CounterError("page size or category sum is invalid")
    if data["schema"] == "femu-nand-reads-v2":
        if data.get("prefetch_page_count_point") != "cache_admission":
            raise CounterError("wrong prefetch page counter semantics")
        for key in PREFETCH_PAGE_FIELDS:
            if type(data.get(key)) is not int or not 0 <= data[key] < (1 << 64):
                raise CounterError(f"invalid prefetch page counter: {key}")
    return data


class QMP:
    def __init__(self, path):
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            raise CounterError("--socket must name a UNIX socket, not a symlink")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(10)
            self.sock.connect(str(path))
            self.pid, uid, _ = struct.unpack("3i", self.sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if uid != os.getuid():
                raise CounterError("QMP peer is not owned by the invoking user")
            self.stream = self.sock.makefile("rb")
            self.sequence = 0
            if "QMP" not in self.receive():
                raise CounterError("missing QMP greeting")
            self.command("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def close(self):
        if hasattr(self, "stream"):
            self.stream.close()
        self.sock.close()

    def receive(self):
        line = self.stream.readline(MAX_LINE + 1)
        if not line or len(line) > MAX_LINE:
            raise CounterError("closed connection or oversized QMP response")
        data = json.loads(line)
        if not isinstance(data, dict):
            raise CounterError("invalid QMP response")
        return data

    def command(self, name, arguments=None):
        self.sequence += 1
        request = {"execute": name, "id": self.sequence}
        if arguments is not None:
            request["arguments"] = arguments
        self.sock.sendall(json.dumps(request).encode() + b"\n")
        for _ in range(256):
            reply = self.receive()
            if "event" in reply:
                continue
            if reply.get("id") != self.sequence:
                raise CounterError("unexpected QMP response ID")
            if "error" in reply:
                raise CounterError(f"QMP {name} rejected: {reply['error']}")
            if "return" not in reply:
                raise CounterError("missing QMP return value")
            return reply["return"]
        raise CounterError("excessive asynchronous QMP events")


def perform(client, *, vm_name, device_id, action, quiescent=False, queries=None):
    if action not in ("snapshot", "reset") or not re.fullmatch(r"[A-Za-z0-9_.-]+", device_id):
        raise CounterError("invalid action/device ID")
    if action == "reset" and not quiescent:
        raise CounterError("reset requires --quiescent: stop search/loading and drain work first")
    if queries is not None and (action != "snapshot" or queries <= 0):
        raise CounterError("--queries requires snapshot and a positive completed-query count")
    if client.command("query-name").get("name") != vm_name:
        raise CounterError("VM name mismatch; no counter operation was sent")
    target = {"path": f"/machine/peripheral/{device_id}", "property": "nand-read-stats"}
    before = validate_snapshot(client.command("qom-get", target))
    result = {"schema": "cylon-nand-counter-control-v1", "vm_name": vm_name,
              "device_id": device_id, "action": action, "cache_cleared": False,
              "caller_asserted_quiescent": quiescent, "before": before}
    if action == "reset":
        client.command("qom-set", {"path": target["path"],
                                  "property": "nand-read-reset", "value": True})
        after = validate_snapshot(client.command("qom-get", target))
        result["after"] = after
        result["reset_observed_zero"] = (
            after["generation"] == before["generation"] + 1
            and after["total"] == 0 and after["cxl_read_unmapped_programs"] == 0
            and (after["schema"] == "femu-nand-reads-v1"
                 or all(after[key] == 0 for key in PREFETCH_PAGE_FIELDS)))
        if not result["reset_observed_zero"]:
            result["status"] = "reset-boundary-not-quiescent-or-concurrent-reset"
            return result
    if queries is not None:
        result["completed_queries"] = queries
        if before["schema"] == "femu-nand-reads-v2":
            result["prefetch_new_pages_per_query"] = before["prefetch_new_pages"] / queries
        result["valid_demand_read_comparison"] = (
            before["cxl_read_unmapped_programs"] == 0 and before["femu_mode"] == 6
            and before["cxl_skip_ftl"] == 0 and before["device_prefetch_degree"] == 0)
        # Do not silently report optimistic read/query for first-touch programs.
        if result["valid_demand_read_comparison"]:
            result["cxl_demand_nand_reads_per_query"] = before["cxl_demand_read"] / queries
        else:
            result["warning"] = ("read/query requires CXLSSD mode6, skip_ftl=0, upstream prefetch=0, "
                                 "and no unmapped-read programs; inspect raw counters/config")
    result["status"] = "ok"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("snapshot", "reset"))
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--vm-name", required=True)
    parser.add_argument("--device-id", default="femu-cxlssd")
    parser.add_argument("--queries", type=int)
    parser.add_argument("--quiescent", action="store_true",
                        help="acknowledge loading/search and prior FTL work have finished; not auto-detected")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({**vars(args), "socket": str(args.socket), "connects": False}, indent=2))
        return 0
    try:
        if args.action == "reset" and not args.quiescent:
            raise CounterError("reset requires --quiescent")
        lock_path = str(args.socket) + ".nand-counters.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise CounterError("counter lock is not a regular file")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with contextlib.closing(QMP(args.socket)) as client:
                result = perform(client, vm_name=args.vm_name, device_id=args.device_id,
                                 action=args.action, quiescent=args.quiescent, queries=args.queries)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "ok" else 1
    except (CounterError, OSError, ValueError) as error:
        print(f"NAND_COUNTER_ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
