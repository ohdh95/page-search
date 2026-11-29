#!/usr/bin/env python3
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location("nand_control", Path(__file__).resolve().parents[1]/"scripts/cylon-nand-counters.py")
control = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(control)


def snapshot(generation=0, reads=0, programs=0, new_pages=0, skips=0, legacy=False):
    data = dict.fromkeys(control.READ_FIELDS, 0)
    data.update(schema="femu-nand-reads-v1", generation=generation, page_bytes=4096,
                femu_mode=6, device_prefetch_degree=0, cxl_skip_ftl=0,
                cxl_demand_read=reads, total=reads, cxl_read_unmapped_programs=programs,
                count_point="model_issue")
    if not legacy:
        data.update(schema="femu-nand-reads-v2", prefetch_new_pages=new_pages,
                    prefetch_resident_skips=skips, prefetch_page_count_point="cache_admission")
    return json.dumps(data)


class FakeQMP:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def command(self, name, args=None):
        self.calls.append((name, args))
        return next(self.replies)


class CounterTests(unittest.TestCase):
    def perform(self, client, **kwargs):
        return control.perform(client, vm_name="test-vm", device_id="femu-cxlssd", **kwargs)

    def test_snapshot_and_query_ratio(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(reads=25)])
        result = self.perform(client, action="snapshot", queries=10)
        self.assertEqual(result["cxl_demand_nand_reads_per_query"], 2.5)
        self.assertEqual([cmd for cmd, _ in client.calls], ["query-name", "qom-get"])

    def test_reset_only(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(reads=25, new_pages=2, skips=2), {}, snapshot(generation=1)])
        result = self.perform(client, action="reset", quiescent=True)
        self.assertTrue(result["reset_observed_zero"])
        writes = [args for cmd, args in client.calls if cmd == "qom-set"]
        self.assertEqual(writes, [{"path": "/machine/peripheral/femu-cxlssd",
                                   "property": "nand-read-reset", "value": True}])
        self.assertFalse(result["cache_cleared"])

    def test_prefetch_pages_do_not_change_nand_total(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(reads=25, new_pages=2, skips=2)])
        result = self.perform(client, action="snapshot", queries=10)
        self.assertEqual(result["before"]["total"], 25)
        self.assertEqual(result["cxl_demand_nand_reads_per_query"], 2.5)
        self.assertEqual(result["prefetch_new_pages_per_query"], 0.2)

    def test_old_schema_does_not_invent_prefetch_counts(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(reads=25, legacy=True)])
        result = self.perform(client, action="snapshot", queries=10)
        self.assertEqual(result["cxl_demand_nand_reads_per_query"], 2.5)
        self.assertNotIn("prefetch_new_pages_per_query", result)

    def test_prefetch_nonzero_after_reset_is_reported(self):
        for kwargs in ({"new_pages": 1}, {"skips": 1}):
            client = FakeQMP([{"name": "test-vm"}, snapshot(), {}, snapshot(generation=1, **kwargs)])
            result = self.perform(client, action="reset", quiescent=True)
            self.assertFalse(result["reset_observed_zero"])
            self.assertNotEqual(result["status"], "ok")

    def test_reject_invalid_prefetch_fields(self):
        for key, value in (("prefetch_new_pages", -1), ("prefetch_resident_skips", True),
                           ("prefetch_page_count_point", "nand_read")):
            data = json.loads(snapshot())
            data[key] = value
            with self.subTest(key=key), self.assertRaises(control.CounterError):
                control.validate_snapshot(json.dumps(data))

    def test_no_unacknowledged_reset(self):
        client = FakeQMP([])
        with self.assertRaises(control.CounterError):
            self.perform(client, action="reset")
        self.assertFalse(client.calls)

    def test_wrong_vm_no_mutation(self):
        client = FakeQMP([{"name": "other-vm"}])
        with self.assertRaises(control.CounterError):
            self.perform(client, action="reset", quiescent=True)
        self.assertEqual(len(client.calls), 1)

    def test_active_boundary_reported(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(), {}, snapshot(generation=1, reads=2)])
        result = self.perform(client, action="reset", quiescent=True)
        self.assertNotEqual(result["status"], "ok")
        self.assertEqual(result["after"]["total"], 2)

    def test_unmapped_programs_not_hidden(self):
        client = FakeQMP([{"name": "test-vm"}, snapshot(reads=25, programs=1)])
        result = self.perform(client, action="snapshot", queries=10)
        self.assertFalse(result["valid_demand_read_comparison"])
        self.assertNotIn("cxl_demand_nand_reads_per_query", result)

    def test_reject_invalid_snapshots(self):
        for key, bad in (("total", 1), ("page_bytes", 0), ("schema", "old"),
                         ("cxl_demand_read", True), ("gc", -1)):
            data = json.loads(snapshot())
            data[key] = bad
            with self.subTest(key=key), self.assertRaises(control.CounterError):
                control.validate_snapshot(json.dumps(data))

    def test_invalid_config_no_ratio(self):
        for key, value in (("femu_mode", 1), ("cxl_skip_ftl", 1), ("device_prefetch_degree", 2)):
            data = json.loads(snapshot(reads=25))
            data[key] = value
            client = FakeQMP([{"name": "test-vm"}, json.dumps(data)])
            result = self.perform(client, action="snapshot", queries=10)
            self.assertFalse(result["valid_demand_read_comparison"])
            self.assertNotIn("cxl_demand_nand_reads_per_query", result)

    def test_default_does_not_connect(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            rc = control.main(["reset", "--socket", "/missing/socket", "--vm-name", "test-vm"])
        self.assertEqual(rc, 0)
        self.assertFalse(json.loads(out.getvalue())["connects"])

    def test_invalid_queries(self):
        for action, queries in (("snapshot", 0), ("reset", 10)):
            with self.subTest(action=action), self.assertRaises(control.CounterError):
                self.perform(FakeQMP([]), action=action, quiescent=True, queries=queries)


if __name__ == "__main__":
    unittest.main()
