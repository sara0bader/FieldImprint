"""Measure recognition, rules, and caching against the synthetic demo corpus."""

from __future__ import annotations

import argparse
import json
import math
import unicodedata
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from localvision import LocalVision
from localvision.ocr import OCRLine
from localvision.rules import Ruleset, interpret

DEMO_DIR = Path(__file__).resolve().parents[1] / "src/localvision/demo"


def edit_distance(reference, observed) -> int:
    previous = list(range(len(observed) + 1))
    for position, expected in enumerate(reference, start=1):
        current = [position]
        for index, actual in enumerate(observed, start=1):
            current.append(min(
                current[index - 1] + 1,
                previous[index] + 1,
                previous[index - 1] + (actual != expected),
            ))
        previous = current
    return previous[-1]


def normalize_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def recognition_scores(reference: str, observed: str) -> dict:
    reference = normalize_text(reference)
    observed = normalize_text(observed)
    return {
        "character_edits": edit_distance(reference, observed),
        "characters": len(reference),
        "word_edits": edit_distance(reference.split(), observed.split()),
        "words": len(reference.split()),
    }


def check_interpretation(case: dict, result: dict, config: dict, *, transcript_only: bool) -> dict:
    expected = case.get("transcript_expectation", case) if transcript_only else case
    expected_fields = expected["expected_fields"]
    checks = [
        {"field": field["name"], "expected": expected_fields.get(field["name"]),
         "actual": result["fields"].get(field["name"])}
        for field in config["fields"]
    ]
    decisions = {decision["name"]: decision["status"] for decision in result["decisions"]}
    decision_checks = [
        {"decision": name, "expected": status, "actual": decisions.get(name)}
        for name, status in expected["expected_decisions"].items()
    ]
    return {
        "field_checks": checks,
        "decisions": decision_checks,
        "status": {"expected": expected["expected_status"], "actual": result["status"]},
    }


def wilson_interval(correct: int, total: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for a proportion. It stays sensible at 0/n and n/n."""
    if total == 0:
        return None
    rate = correct / total
    denominator = 1 + z * z / total
    centre = (rate + z * z / (2 * total)) / denominator
    half = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def attribute_errors(transcript_only: dict, confident_reading: dict, end_to_end: dict) -> dict:
    """Say why each end-to-end check was wrong, by rerunning the rules with one cause removed.

    - transcript_only: the rules on the true text, with full confidence.
    - confident_reading: the rules on the engine's actual text, with full confidence.
    - end_to_end: the rules on the engine's actual text and its reported confidence.

    A wrong check is blamed on the first run where it goes wrong:
    - extraction: wrong even on perfect text, so the rules need fixing.
    - ocr_text: right on perfect text, but wrong on the engine's text even when it is
      fully trusted, so a misread changed the outcome.
    - ocr_confidence: right on the engine's text when it is fully trusted, so the
      engine's reported confidence alone changed the outcome (usually to review).
    """
    def checks(report):
        return [*report["field_checks"], *report["decisions"], report["status"]]

    def wrong(check):
        return check["expected"] != check["actual"]

    causes = {"correct": 0, "extraction": 0, "ocr_text": 0, "ocr_confidence": 0}
    for known, trusted, observed in zip(checks(transcript_only), checks(confident_reading), checks(end_to_end)):
        if not wrong(observed):
            causes["correct"] += 1
        elif wrong(known):
            causes["extraction"] += 1
        elif wrong(trusted):
            causes["ocr_text"] += 1
        else:
            causes["ocr_confidence"] += 1
    return causes


def _line_key(text: str) -> str:
    return normalize_text(text)


def confidence_calibration(cases: list[dict], results: list[dict],
                           thresholds=(0.0, 0.3, 0.5, 0.6, 0.65, 0.8, 0.9, 0.95)) -> dict:
    """Compare each recognized line's reported confidence with whether it was read exactly.

    A line counts as correct when it matches one of the reference lines exactly after
    whitespace normalization. Missed reference lines are not counted here: this measures
    whether the confidence of what was read can be trusted, not how much was read.
    """
    observations = []
    for case, result in zip(cases, results):
        reference = {_line_key(line) for line in case["expected_text"].splitlines()}
        for line in result["lines"]:
            if line["confidence"] is None or not line["text"].strip():
                continue
            observations.append((float(line["confidence"]), _line_key(line["text"]) in reference))
    if not observations:
        return {"lines": 0}

    bins = []
    for index in range(10):
        low, high = index / 10, (index + 1) / 10
        members = [(score, ok) for score, ok in observations
                   if low <= score < high or (index == 9 and score == 1.0)]
        if members:
            bins.append({
                "range": [low, high],
                "lines": len(members),
                "mean_confidence": sum(score for score, _ in members) / len(members),
                "accuracy": sum(ok for _, ok in members) / len(members),
            })
    total = len(observations)
    expected_calibration_error = sum(
        item["lines"] / total * abs(item["accuracy"] - item["mean_confidence"]) for item in bins
    )
    risk_coverage = []
    for threshold in thresholds:
        accepted = [ok for score, ok in observations if score >= threshold]
        risk_coverage.append({
            "threshold": threshold,
            "coverage": len(accepted) / total,
            "accepted": len(accepted),
            "errors": len(accepted) - sum(accepted),
        })
    return {
        "lines": total,
        "correct_lines": sum(ok for _, ok in observations),
        "distinct_confidences": len({round(score, 4) for score, _ in observations}),
        "expected_calibration_error": expected_calibration_error,
        "bins": bins,
        "risk_coverage": risk_coverage,
    }


def review_cutoffs(cases: list[dict], results: list[dict], profiles: dict,
                   thresholds=(0.0, 0.3, 0.5, 0.6, 0.8, 0.9, 0.95)) -> list[dict]:
    """Replay the rules on what the engine read, once per review cut-off.

    For each cut-off this counts the photos LocalVision would handle without a person
    (status ok), and how many of those would be wrong: a wrong value or decision, or a
    photo that should have gone to review. That second number is the risk of the cut-off.
    The same stored reading is reused, so only the cut-off changes.
    """
    rows = []
    for threshold in thresholds:
        automatic = automatic_wrong = statuses = decisions = decision_total = 0
        for case, result in zip(cases, results):
            profile = {**profiles[case["profile"]], "minimum_confidence": threshold}
            replay = interpret(result["lines"], Ruleset.from_dict(profile))
            replay["status"] = "failed" if result["status"] == "failed" else (
                "review" if replay["needs_review"] else "ok")
            checks = check_interpretation(case, replay, profile, transcript_only=False)
            statuses += checks["status"]["expected"] == checks["status"]["actual"]
            decisions += sum(check["expected"] == check["actual"] for check in checks["decisions"])
            decision_total += len(checks["decisions"])
            if replay["status"] == "ok":
                automatic += 1
                wrong = any(check["expected"] != check["actual"]
                            for check in [*checks["field_checks"], *checks["decisions"], checks["status"]])
                automatic_wrong += wrong
        rows.append({
            "threshold": threshold,
            "automatic": automatic,
            "automatic_wrong": automatic_wrong,
            "statuses_correct": statuses,
            "decisions_correct": decisions,
            "decisions_total": decision_total,
            "photos": len(cases),
        })
    return rows


def summarize_checks(reports: list[dict]) -> dict:
    def tally(checks):
        correct = sum(check["expected"] == check["actual"] for check in checks)
        return {
            "correct": correct,
            "total": len(checks),
            "interval_95": wilson_interval(correct, len(checks)),
        }

    return {
        "fields": tally([check for report in reports for check in report["field_checks"]]),
        "decisions": tally([decision for report in reports for decision in report["decisions"]]),
        "statuses": tally([report["status"] for report in reports]),
    }


def summarize_ocr(reports: list[dict]) -> dict:
    totals = {
        key: sum(report["ocr"][key] for report in reports)
        for key in ("character_edits", "characters", "word_edits", "words")
    }
    return {
        **totals,
        "character_error_rate": totals["character_edits"] / totals["characters"],
        "word_error_rate": totals["word_edits"] / totals["words"],
        "exact_transcripts": sum(report["ocr"]["character_edits"] == 0 for report in reports),
        "case_count": len(reports),
    }


def run_benchmark(backend: str, languages: tuple[str, ...]) -> dict:
    cases = json.loads((DEMO_DIR / "manifest.json").read_text(encoding="utf-8"))["cases"]
    profiles = {
        file.stem: json.loads(file.read_text(encoding="utf-8"))
        for file in sorted((DEMO_DIR / "profiles").glob("*.json"))
    }

    def scan(app: LocalVision, case: dict) -> tuple[dict, float]:
        start = perf_counter()
        [result] = app.process(DEMO_DIR / case["file"], config=profiles[case["profile"]])
        return result, perf_counter() - start

    with TemporaryDirectory(prefix="localvision-benchmark-") as directory:
        app = LocalVision(directory, backend=backend, languages=languages)
        cold = [scan(app, case) for case in cases]
        reopened = LocalVision(directory, backend=backend, languages=languages)
        warm = [scan(reopened, case) for case in cases]
        failure = app.process_bytes(b"synthetic unreadable file contents", "invalid.jpg")
        damaged = app.process_bytes(b"\xff\xd8\xff\xe0", "truncated.jpg")

    reports = []
    for case, (result, cold_elapsed), (retry, warm_elapsed) in zip(cases, cold, warm):
        profile = profiles[case["profile"]]
        transcription = tuple(OCRLine(line, 1.0) for line in case["expected_text"].splitlines())
        rules_result = interpret(transcription, Ruleset.from_dict(profile))
        rules_result["status"] = "review" if rules_result["needs_review"] else "ok"
        # The same rules on what the engine actually read, but trusting every line fully.
        trusted_lines = tuple(OCRLine(line["text"], 1.0, None) for line in result["lines"])
        trusted_result = interpret(trusted_lines, Ruleset.from_dict(profile))
        trusted_result["status"] = "review" if trusted_result["needs_review"] else "ok"
        if result["status"] == "failed":
            trusted_result["status"] = "failed"
        ocr_scores = recognition_scores(case["expected_text"], result["text"])
        end_to_end = check_interpretation(case, result, profile, transcript_only=False)
        transcript_only = check_interpretation(case, rules_result, profile, transcript_only=True)
        reports.append({
            "case": case["id"],
            "intentionally_unreadable": case.get("intentionally_unreadable", False),
            "ocr": ocr_scores,
            "ocr_text": result["text"],
            "expected_text": case["expected_text"],
            "end_to_end": end_to_end,
            "transcript_only": transcript_only,
            "confirmed_by": result.get("confirmed_by") or {},
            "error_causes": attribute_errors(
                transcript_only,
                check_interpretation(case, trusted_result, profile, transcript_only=False),
                end_to_end,
            ),
            "orientation": result["orientation"],
            "cold_seconds": round(cold_elapsed, 6),
            "warm_seconds": round(warm_elapsed, 6),
            "cold_cached": result["cached"],
            "warm_cached": retry["cached"],
            "cache_preserved_ocr": all(retry[key] == result[key] for key in ("text", "lines", "orientation")),
            "error": result.get("error"),
            "review_reasons": result["review_reasons"],
        })

    return {
        "engine": app.engine_name,
        "default_minimum_confidence": app.minimum_confidence,
        "language_options": list(languages),
        "case_count": len(cases),
        "ocr": summarize_ocr(reports),
        "ocr_readable_cases": summarize_ocr([row for row in reports if not row["intentionally_unreadable"]]),
        "end_to_end": summarize_checks([report["end_to_end"] for report in reports]),
        "transcript_only": summarize_checks([report["transcript_only"] for report in reports]),
        "error_causes": {
            cause: sum(report["error_causes"][cause] for report in reports)
            for cause in ("correct", "extraction", "ocr_text", "ocr_confidence")
        },
        "confidence_calibration": confidence_calibration(cases, [result for result, _ in cold]),
        "review_cutoffs": review_cutoffs(cases, [result for result, _ in cold], profiles),
        "timing": {
            "cold_total_seconds": round(sum(time for _, time in cold), 3),
            "warm_total_seconds": round(sum(time for _, time in warm), 3),
            "cold_median_seconds": round(median(time for _, time in cold), 4),
            "warm_median_seconds": round(median(time for _, time in warm), 4),
        },
        "cache": {
            "cold_hits": sum(report["cold_cached"] for report in reports),
            "warm_hits": sum(report["warm_cached"] for report in reports),
            "preserved_ocr": sum(report["cache_preserved_ocr"] for report in reports),
        },
        "invalid_image": {"status": failure["status"], "error": failure["error"]},
        "truncated_image": {"status": damaged["status"], "error": damaged["error"]},
        "cases": reports,
    }


def _interval_text(interval) -> str:
    if interval is None:
        return ""
    low, high = interval
    return f" (95% CI {low:.0%}–{high:.0%})"


def print_report(report: dict) -> None:
    print(f"{report['engine']} · {report['case_count']} synthetic images · "
          f"review cut-off {report['default_minimum_confidence']:.2f} unless a profile sets its own")
    if report["language_options"]:
        print("Languages " + ", ".join(report["language_options"]))
    for label, key in (("All images", "ocr"), ("Readable images", "ocr_readable_cases")):
        ocr = report[key]
        print(f"{label} · Character error {ocr['character_error_rate']:.1%} "
              f"({ocr['character_edits']}/{ocr['characters']}) · "
              f"Word error {ocr['word_error_rate']:.1%} ({ocr['word_edits']}/{ocr['words']}) · "
              f"Exact transcripts {ocr['exact_transcripts']}/{ocr['case_count']}")
    for title, key in (("Rules on known text", "transcript_only"), ("OCR and rules", "end_to_end")):
        scores = report[key]
        summary = ", ".join(
            f"{score['correct']}/{score['total']} {label}{_interval_text(score['interval_95'])}"
            for label, score in scores.items()
        )
        print(f"{title} · {summary}")
    causes = report["error_causes"]
    wrong = sum(count for cause, count in causes.items() if cause != "correct")
    print(f"Why end-to-end checks were wrong · {wrong} wrong: "
          f"{causes['extraction']} rules (wrong even on perfect text), "
          f"{causes['ocr_text']} misread text, "
          f"{causes['ocr_confidence']} correct text with low reported confidence")
    calibration = report["confidence_calibration"]
    if calibration["lines"]:
        print(f"Line confidence · {calibration['correct_lines']}/{calibration['lines']} recognized lines exact · "
              f"{calibration['distinct_confidences']} distinct confidence values · "
              f"calibration error {calibration['expected_calibration_error']:.3f}")
        for item in calibration["bins"]:
            low, high = item["range"]
            print(f"  confidence {low:.1f}–{high:.1f} · {item['lines']} lines · "
                  f"mean {item['mean_confidence']:.2f} · actually exact {item['accuracy']:.0%}")
        print("  If review required at least this confidence:")
        for item in calibration["risk_coverage"]:
            print(f"    ≥ {item['threshold']:.2f} · keeps {item['coverage']:.0%} of lines "
                  f"({item['accepted']}) · {item['errors']} wrong among them")
    timing = report["timing"]
    print(f"Cold {timing['cold_total_seconds']:.3f}s total · Warm {timing['warm_total_seconds']:.3f}s total")
    print("Review cut-off compared on the same readings (a photo goes to review when a value's "
          "confidence is below the cut-off):")
    for row in report["review_cutoffs"]:
        print(f"  below {row['threshold']:.2f} · {row['automatic']}/{row['photos']} photos handled without a person · "
              f"{row['automatic_wrong']} of those wrong · {row['statuses_correct']}/{row['photos']} statuses and "
              f"{row['decisions_correct']}/{row['decisions_total']} decisions as expected")
    cache = report["cache"]
    print(f"Cache hits {cache['cold_hits']} cold and {cache['warm_hits']} warm · "
          f"{cache['preserved_ocr']}/{report['case_count']} retries preserved OCR data")
    print(f"Invalid image · {report['invalid_image']['status']} · {report['invalid_image']['error']}")
    print(f"Truncated image · {report['truncated_image']['status']} · {report['truncated_image']['error']}")

    for case in report["cases"]:
        score = case["ocr"]
        status = case["end_to_end"]["status"]
        details = f"{score['character_edits']}/{score['characters']} character edits · {status['actual']}"
        if case["orientation"]:
            details += f" · {case['orientation']}° corrective rotation"
        print(f"\n{case['case']} · {details}")
        if case["error"]:
            print("  " + case["error"])
        for field, check in case["confirmed_by"].items():
            print(f"  {field} read with low confidence, confirmed by {check!r}")
        for layer in ("transcript_only", "end_to_end"):
            checks = case[layer]
            for check in [*checks["field_checks"], *checks["decisions"], checks["status"]]:
                if check["actual"] != check["expected"]:
                    label = check.get("field") or check.get("decision") or "status"
                    print(f"  {layer} / {label} · expected {check['expected']!r}, got {check['actual']!r}")
        if score["character_edits"]:
            print(f"  Expected text {case['expected_text']!r}")
            print(f"  Read text     {case['ocr_text']!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("auto", "apple", "tesseract"), default="auto")
    parser.add_argument("--language", action="append", default=[], help="OCR language tag, repeat to add languages")
    parser.add_argument("--json", action="store_true", help="Print all results as JSON")
    args = parser.parse_args()
    report = run_benchmark(args.backend, tuple(args.language))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report)


if __name__ == "__main__":
    main()
