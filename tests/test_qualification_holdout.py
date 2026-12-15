import sys
from pathlib import Path
import unittest

BENCH_DIR = str(Path(__file__).resolve().parents[1] / "benchmarks")
if BENCH_DIR not in sys.path:
    sys.path.insert(0, BENCH_DIR)

from conv_qualification import run_qualification


class QualificationHoldoutTests(unittest.TestCase):
    def test_held_out_qualification_gates_pass(self) -> None:
        res = run_qualification()
        self.assertGreaterEqual(res["answerable_probes"]["rate_pct"], 95.0)
        self.assertEqual(res["answerable_probes"]["exact_id_matches"], 200)
        self.assertGreaterEqual(res["ambiguous_unanswerable"]["rate_pct"], 95.0)
        self.assertEqual(res["adversarial_cases"]["critical_errors"], 0)
        self.assertEqual(res["interrupted_continuations"]["failures"], 0)
        self.assertEqual(res["paired_tasks"]["critical_losses"], 0)
        self.assertGreaterEqual(res["paired_tasks"]["reduction_pct"], 25.0)


if __name__ == "__main__":
    unittest.main()
