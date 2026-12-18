"""Run with python3 -m unittest discover -s tests from the skill root."""
import argparse
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import dv_preflight as pf


class NativeDirectedTests(unittest.TestCase):
    def evaluate(self, opts="", *, sim="", bare=False, **fields):
        args = argparse.Namespace(repo=".", python=sys.executable, sim_opts=sim)
        entry = dict(test="case", gen_test="riscv_instr_base_test", gen_opts=opts, **fields)
        report = pf.Report()
        with patch.object(pf, "check_directed_catalog") as probe:
            pf.check_nanhu_directed(args, [entry], bare, report)
        return probe, {e["code"] for e in report.items if e["level"] == "error"}

    def test_automatic_selection_and_global_options(self):
        for arg in ("+enable_random_directed_instr", "+random_directed_instr=1"):
            probe, errors = self.evaluate(arg, min_checked_hits=1)
            self.assertFalse(errors)
            probe.assert_called_once()
        probe, errors = self.evaluate("+enable_random_directed_instr=1", sim="+enable_random_directed_instr=0")
        self.assertFalse(errors)
        probe.assert_not_called()

    def test_explicit_weights_keep_closed_pool(self):
        probe, errors = self.evaluate("+enable_random_directed_instr=1 +directed_instr_0=riscv_loop_instr,5")
        self.assertFalse(errors)
        probe.assert_not_called()

    def test_mandatory_primary_is_registered(self):
        probe, errors = self.evaluate("+directed_instr_0=riscv_checked_csr_stream,1",
                                      min_checked_hits=1, check_primary_stream=True)
        self.assertFalse(errors)
        self.assertEqual(probe.call_args.args[2], {"riscv_checked_csr_stream"})

    def test_bad_primary_or_minimum(self):
        _, errors = self.evaluate(check_primary_stream=True, min_checked_hits=True)
        self.assertIn("NANHU_PRIMARY", errors)
        self.assertIn("NANHU_MIN_HITS", errors)

    def test_layout_gate(self):
        for opts in ("+enable_page_table_exception=1", "+enable_random_pmp_exception=1",
                     "+bare_program_mode=1", "+set_mstatus_mprv=1", "+no_data_page=1", "+num_of_harts=2"):
            _, errors = self.evaluate("+enable_random_phys_layout=1", sim=opts)
            self.assertIn("NANHU_LAYOUT", errors)
        _, errors = self.evaluate("+enable_random_phys_layout=1", bare=True)
        self.assertIn("NANHU_LAYOUT", errors)
        for opts in ("+enable_random_boot_mode=1", "+boot_mode=u", "+boot_mode=s",
                     "+boot_mode=m +enable_interrupt=1"):
            _, errors = self.evaluate("+enable_random_phys_layout=1", sim=opts)
            self.assertFalse(errors)

    def test_reject_disabled_mandatory_hits(self):
        _, errors = self.evaluate("+enable_random_directed_instr=1 +random_directed_instr_ratio=0",
                                  min_checked_hits=1)
        self.assertIn("NANHU_DIRECTED_DISABLED", errors)

    def test_irq_filters_pool_but_cannot_run_mandatory_checks(self):
        _, errors = self.evaluate("+enable_random_directed_instr=1 +enable_nanhu_nmi_handler=1")
        self.assertFalse(errors)
        _, errors = self.evaluate("+enable_random_directed_instr=1 +enable_interrupt=1", min_checked_hits=1)
        self.assertIn("NANHU_DIRECTED_CONFIG", errors)

    def test_missing_vector_isa(self):
        _, errors = self.evaluate("+directed_instr_0=riscv_checked_vector_stream,1")
        self.assertIn("NANHU_DIRECTED_VECTOR", errors)

    def test_catalog_uses_selected_repository(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "scripts/__init__.py").touch()
            (root / "scripts/directed_catalog.py").write_text(
                "def catalog_streams(entries):\n    return [item['stream'] for item in entries]\n")
            (root / "yaml").mkdir()
            catalog = root / "yaml/nanhu_directed.yaml"
            catalog.write_text("- stream: registered\n")
            report = pf.Report()
            pf.check_directed_catalog(sys.executable, root, {"registered"}, report)
            self.assertEqual(report.error_count, 0)
            pf.check_directed_catalog(sys.executable, root, {"missing"}, report)
            self.assertEqual(report.error_count, 1)
            catalog.write_text("[invalid")
            pf.check_directed_catalog(sys.executable, root, set(), report)
            self.assertEqual(report.error_count, 2)
