"""Measure recognition, rules, and caching against the synthetic demo corpus."""

from __future__ import annotations

import argparse
import json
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


def summarize_checks(reports: list[dict]) -> dict:
    def tally(checks):
        return {
            "correct": sum(check["expected"] == check["actual"] for check in checks),
            "total": len(checks),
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
        reports.append({
            "case": case["id"],
            "intentionally_unreadable": case.get("intentionally_unreadable", False),
            "ocr": recognition_scores(case["expected_text"], result["text"]),
            "ocr_text": result["text"],
            "expected_text": case["expected_text"],
            "end_to_end": check_interpretation(case, result, profile, transcript_only=False),
            "transcript_only": check_interpretation(case, rules_result, profile, transcript_only=True),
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
        "language_options": list(languages),
        "case_count": len(cases),
        "ocr": summarize_ocr(reports),
        "ocr_readable_cases": summarize_ocr([row for row in reports if not row["intentionally_unreadable"]]),
        "end_to_end": summarize_checks([report["end_to_end"] for report in reports]),
        "transcript_only": summarize_checks([report["transcript_only"] for report in reports]),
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


def print_report(report: dict) -> None:
    print(f"{report['engine']} · {report['case_count']} synthetic images")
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
        summary = ", ".join(f"{score['correct']}/{score['total']} {label}" for label, score in scores.items())
        print(f"{title} · {summary}")
    timing = report["timing"]
    print(f"Cold {timing['cold_total_seconds']:.3f}s total · Warm {timing['warm_total_seconds']:.3f}s total")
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
