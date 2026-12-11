import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "tools" / "benchmark.py"
_SPEC = importlib.util.spec_from_file_location("localvision_benchmark", _PATH)
benchmark = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(benchmark)


def _report(field_ok, decision_ok, status_ok):
    def check(ok):
        return {"expected": "x", "actual": "x" if ok else "y"}
    return {"field_checks": [check(field_ok)], "decisions": [check(decision_ok)], "status": check(status_ok)}


class IntervalTests(unittest.TestCase):
    def test_perfect_small_samples_still_leave_real_uncertainty(self):
        low, high = benchmark.wilson_interval(22, 22)
        self.assertAlmostEqual(low, 0.851, places=3)
        self.assertEqual(high, 1.0)
        self.assertIsNone(benchmark.wilson_interval(0, 0))

    def test_interval_is_symmetric_at_one_half(self):
        low, high = benchmark.wilson_interval(5, 10)
        self.assertAlmostEqual(0.5 - low, high - 0.5, places=9)


class AttributionTests(unittest.TestCase):
    def test_each_wrong_check_is_blamed_on_the_first_run_that_gets_it_wrong(self):
        right = _report(True, True, True)
        # Wrong even on perfect text: the rules.
        causes = benchmark.attribute_errors(_report(False, True, True), _report(False, True, True),
                                            _report(False, True, True))
        self.assertEqual(causes["extraction"], 1)
        # Right on perfect text, wrong on the engine's text even when fully trusted: a misread.
        causes = benchmark.attribute_errors(right, _report(True, False, True), _report(True, False, True))
        self.assertEqual(causes["ocr_text"], 1)
        # Right on the engine's text when trusted, wrong with its reported confidence.
        # This holds even if the photo had harmless misreads elsewhere.
        causes = benchmark.attribute_errors(right, right, _report(True, True, False))
        self.assertEqual(causes["ocr_confidence"], 1)
        self.assertEqual(causes["correct"], 2)


class CalibrationTests(unittest.TestCase):
    def test_confidence_is_compared_with_exact_lines(self):
        cases = [{"expected_text": "TOTAL: $5.00\nTAX: $0.40"}]
        results = [{"lines": [
            {"text": "TOTAL:  $5.00", "confidence": 1.0},
            {"text": "TAХ: $0.40", "confidence": 1.0},  # Cyrillic Х, a confident misread
            {"text": "noise", "confidence": 0.3},
            {"text": "unscored", "confidence": None},
        ]}]
        report = benchmark.confidence_calibration(cases, results, thresholds=(0.0, 0.5))
        self.assertEqual(report["lines"], 3)
        self.assertEqual(report["correct_lines"], 1)
        self.assertEqual(report["distinct_confidences"], 2)
        top = report["bins"][-1]
        self.assertEqual((top["lines"], top["accuracy"]), (2, 0.5))
        self.assertEqual(report["risk_coverage"][1], {"threshold": 0.5, "coverage": 2 / 3, "accepted": 2, "errors": 1})


class CutoffTests(unittest.TestCase):
    def test_lower_cutoffs_handle_more_photos_and_count_their_mistakes(self):
        profile = {"name": "Serial", "fields": [
            {"name": "serial", "type": "regex", "pattern": r"SERIAL: (\S+)", "required": True}]}
        cases = [
            {"profile": "p", "expected_fields": {"serial": "A1"}, "expected_decisions": {}, "expected_status": "ok"},
            {"profile": "p", "expected_fields": {"serial": "B2"}, "expected_decisions": {}, "expected_status": "ok"},
        ]
        results = [
            {"status": "review", "lines": [{"text": "SERIAL: A1", "confidence": 0.5}]},
            # A misread that the engine was unsure about.
            {"status": "review", "lines": [{"text": "SERIAL: B7", "confidence": 0.3}]},
        ]
        rows = {row["threshold"]: row for row in benchmark.review_cutoffs(
            cases, results, {"p": profile}, thresholds=(0.0, 0.4, 0.6))}
        self.assertEqual((rows[0.6]["automatic"], rows[0.6]["automatic_wrong"]), (0, 0))
        self.assertEqual((rows[0.4]["automatic"], rows[0.4]["automatic_wrong"]), (1, 0))
        self.assertEqual((rows[0.0]["automatic"], rows[0.0]["automatic_wrong"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
