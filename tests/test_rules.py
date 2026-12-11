import unittest

from localvision.demo_data import load_profile
from localvision.rules import RulesError, Ruleset, interpret


def recognized(*lines, confidence=0.98):
    return [{"text": line, "confidence": confidence} for line in lines]


def composition():
    return Ruleset.from_dict({
        "name": "Composition",
        "fields": [
            {
                "name": "wool",
                "type": "labeled_percentage",
                "keywords": ["wool", "laine"],
                "required": True,
            },
            {
                "name": "polyester",
                "type": "labeled_percentage",
                "keywords": ["polyester"],
            },
        ],
        "decisions": [
            {"name": "At least half wool", "field": "wool", "operator": "gte", "value": 50},
        ],
    })


class InterpretationTests(unittest.TestCase):
    def test_adjacent_percentages_follow_clause_order(self):
        for label in (
            "10% wool 90% polyester",
            "90% polyester 10% wool",
            "wool 10% polyester 90%",
            "polyester 90% wool 10%",
            "wool 10%, 90% polyester",
            "wool 10% 90% polyester",
            "10% wool  |  polyester 90%",
            "10% wool\n90% polyester",
            "10 % LAINE 90 % POLYESTER",
        ):
            with self.subTest(label=label):
                result = interpret(recognized(*label.splitlines()), composition())
                self.assertEqual(result["fields"], {"wool": 10, "polyester": 90})
                self.assertEqual(result["decisions"][0]["status"], "fail")
                self.assertFalse(result["needs_review"])

    def test_percentages_accept_decimal_commas(self):
        result = interpret(recognized("10,5 % laine, 89,5 % polyester"), composition())
        self.assertEqual(result["fields"], {"wool": 10.5, "polyester": 89.5})
        self.assertEqual(result["evidence"]["wool"][0]["text"], "10,5 % laine")

    def test_unpaired_or_competing_percentages_require_review(self):
        for lines in (
            ("10% wool 90%",),
            ("wool 10% polyester",),
            ("WOOL / POLYESTER", "10% / 90%"),
            ("10% wool", "90% wool"),
        ):
            with self.subTest(lines=lines):
                result = interpret(recognized(*lines), composition())
                self.assertIsNone(result["fields"]["wool"])
                self.assertEqual(result["decisions"][0]["status"], "review")
                self.assertTrue(result["needs_review"])
                self.assertTrue(result["evidence"]["wool"])

    def test_group_order_prevents_borrowing_a_later_labels_percentage(self):
        result = interpret(recognized("10% cotton wool 90% polyester"), composition())
        self.assertIsNone(result["fields"]["wool"])
        self.assertEqual(result["fields"]["polyester"], 90)
        self.assertTrue(result["needs_review"])

    def test_fuzzy_alias_uses_canonical_value_and_routes_to_review(self):
        rules = {
            "name": "Find a sticker",
            "fields": [{
                "name": "label",
                "type": "keyword",
                "keywords": ["calibration", "calibrating"],
                "threshold": 0.88,
            }],
            "decisions": [
                {"name": "Sticker is present", "field": "label", "operator": "eq", "value": "calibration"},
            ],
        }
        fuzzy = interpret(recognized("Calibraton log"), rules)
        exact = interpret(recognized("CALIBRATING log"), rules)
        self.assertEqual(fuzzy["fields"]["label"], "calibration")
        self.assertLess(fuzzy["evidence"]["label"][0]["similarity"], 1)
        self.assertEqual(fuzzy["decisions"][0]["status"], "review")
        self.assertEqual(exact["fields"]["label"], "calibration")
        self.assertEqual(exact["decisions"][0]["status"], "pass")

    def test_regex_values_and_cross_line_evidence(self):
        rules = {
            "name": "Receipt",
            "fields": [
                {
                    "name": "total",
                    "type": "regex",
                    "pattern": r"total:\s*€\s*(?P<value>[\d.]+,\d{2})",
                    "group": "value",
                    "value_type": "number",
                    "decimal_separator": ",",
                    "required": True,
                },
                {
                    "name": "date",
                    "type": "regex",
                    "pattern": r"date: (\d{2}/\d{2}/\d{4})",
                    "value_type": "date",
                    "formats": ["%d/%m/%Y"],
                },
            ],
        }
        result = interpret(recognized("Date: 25/11/2026", "Total:", "€ 1.234,56"), rules)
        self.assertEqual(result["fields"], {"date": "2026-11-25", "total": 1234.56})
        self.assertEqual(result["evidence"]["total"][0]["line_indices"], [1, 2])
        self.assertEqual(result["evidence"]["total"][0]["text"], "Total:\n€ 1.234,56")
        self.assertFalse(result["needs_review"])

    def test_bundled_profiles_preserve_apple_vision_spacing_as_evidence(self):
        examples = (
            ("receipts", "date", "DATE: 2025 -03- 19",
             ("SUBTOTAL: $16.00", "TAX: $1.28", "TOTAL: $17.28"), "2025-03-19"),
            ("packaging", "lot", "LOT: FR- 028", ("VOLUME: 330 mL",), "FR-028"),
        )
        for profile, field, spaced_line, other_lines, expected in examples:
            with self.subTest(profile=profile):
                result = interpret(recognized(spaced_line, *other_lines), load_profile(profile))
                self.assertEqual(result["fields"][field], expected)
                self.assertEqual(result["evidence"][field][0]["text"], spaced_line)
                self.assertEqual(result["evidence"][field][0]["line_indices"], [0])
                self.assertFalse(result["needs_review"])

    def test_bundled_profiles_do_not_join_dates_or_identifiers_across_lines(self):
        examples = (
            ("receipts", "date", "DATE: 2025 -03-", "19", "TOTAL: $17.28"),
            ("packaging", "lot", "LOT: FR-", "028", "VOLUME: 330 mL"),
        )
        for profile, field, first_line, second_line, other_line in examples:
            with self.subTest(profile=profile):
                result = interpret(recognized(first_line, second_line, other_line), load_profile(profile))
                self.assertIsNone(result["fields"][field])
                self.assertTrue(result["needs_review"])

    def test_string_spacing_normalization_is_opt_in(self):
        rule = {"type": "regex", "pattern": r"LOT: ([A-Z]{2}-[ \t]*[0-9]{3})"}
        rules = {
            "name": "Lot",
            "fields": [
                {"name": "spaced", **rule},
                {"name": "identifier", **rule, "strip_internal_whitespace": True},
            ],
        }
        result = interpret(recognized("LOT: FR- 028"), rules)
        self.assertEqual(result["fields"], {"spaced": "FR- 028", "identifier": "FR-028"})

    def test_spacing_normalization_keeps_conflicting_identifiers_separate(self):
        lines = recognized("LOT: FR- 028 LOT: DE- 332", "VOLUME: 330 mL")
        result = interpret(lines, load_profile("packaging"))
        self.assertIsNone(result["fields"]["lot"])
        self.assertEqual([match["value"] for match in result["evidence"]["lot"]], ["FR-028", "DE-332"])
        self.assertTrue(result["needs_review"])

    def test_record_lookup_distinguishes_match_mismatch_and_absent_record(self):
        rules = {
            "name": "Inventory",
            "fields": [
                {"name": "serial", "type": "regex", "pattern": r"serial: (\w+)"},
                {"name": "model", "type": "regex", "pattern": r"model: (\w+)"},
            ],
            "records": {"GN22": {"model": "TP5"}},
            "decisions": [{
                "name": "Model agrees with inventory",
                "field": "model",
                "operator": "eq",
                "record": {"key_field": "serial", "value_field": "model"},
            }],
        }
        for serial, model, expected in (("GN22", "TP5", "pass"), ("GN22", "TP6", "fail"), ("GN23", "TP5", "review")):
            with self.subTest(serial=serial, model=model):
                result = interpret(recognized(f"Serial: {serial}", f"Model: {model}"), rules)
                self.assertEqual(result["decisions"][0]["record_key"], serial)
                self.assertEqual(result["decisions"][0]["status"], expected)

    def test_blank_low_confidence_and_invalid_date_go_to_review(self):
        rules = {
            "name": "Receipt",
            "fields": [{
                "name": "date",
                "type": "regex",
                "pattern": r"\d{4}-\d{2}-\d{2}",
                "value_type": "date",
                "required": True,
            }],
        }
        cases = [
            ([], None),
            (recognized("2026-02-24", confidence=0.3), "2026-02-24"),
            (recognized("2026-02-30"), None),
        ]
        for lines, expected in cases:
            with self.subTest(lines=lines):
                result = interpret(lines, rules)
                self.assertEqual(result["fields"]["date"], expected)
                self.assertTrue(result["needs_review"])

    def test_unknown_profile_options_and_capture_groups_are_rejected(self):
        for field in (
            {"name": "bad", "type": "regex", "pattern": "(a)", "group": 2},
            {"name": "bad", "type": "keyword", "keywords": ["wool"], "requred": True},
        ):
            with self.subTest(field=field), self.assertRaises(RulesError):
                Ruleset.from_dict({"name": "Example", "fields": [field]})

    def test_contains_reads_an_ingredient_list_like_a_person(self):
        profile = load_profile("ingredients")
        cases = (
            ("oats, flax, sea salt", "pass"),
            ("OATS, FLAX, SEA SALT", "pass"),
            ("oats, sea salt", "fail"),
            ("oats, sea salt, no flax", "review"),
            ("oats, flax-free", "review"),
            ("oats, sea salt. Free from: sesame, flax", "review"),
            ("oats, flaxseed oil", "review"),
            ("oats. May contain flax", "review"),
            ("oats. Peut contenir des traces de flax", "review"),
            ("flax, oats. May contain flax", "pass"),
        )
        for ingredients, expected in cases:
            with self.subTest(ingredients=ingredients):
                result = interpret(recognized(f"INGREDIENTS: {ingredients}", "NET WT: 125 g"), profile)
                decision = result["decisions"][0]
                self.assertEqual(decision["status"], expected)
                self.assertEqual(result["needs_review"], expected == "review")
                if expected == "review":
                    self.assertIn(decision["reason"], " ".join(result["review_reasons"]))

    def test_one_character_from_the_expected_value_goes_to_review(self):
        profile = load_profile("inventory")
        misread = interpret(recognized("SERIAL: NX-402877", "MODEL: AX-24"), profile)
        self.assertEqual(misread["decisions"][0]["status"], "review")
        self.assertIn("one character away", misread["decisions"][0]["reason"])
        # Two characters apart is treated as a genuinely different serial number.
        different = interpret(recognized("SERIAL: NX-402873", "MODEL: AX-24"), profile)
        self.assertEqual([item["status"] for item in different["decisions"]], ["fail", "fail"])

    def test_receipt_amounts_must_add_up(self):
        profile = load_profile("receipts")

        def receipt(total, tax_line="TAX: $1.28"):
            return interpret(
                recognized("DATE: 2025-03-19", "SUBTOTAL: $16.00", tax_line, f"TOTAL: ${total}"), profile,
            )

        consistent = receipt("17.28")
        self.assertEqual([item["status"] for item in consistent["decisions"]], ["pass", "pass"])
        self.assertEqual(consistent["decisions"][0]["sum_of"], {"subtotal": 16, "tax": 1.28})
        self.assertFalse(consistent["needs_review"])

        inconsistent = receipt("19.28")
        self.assertEqual([item["status"] for item in inconsistent["decisions"]], ["fail", "review"])
        self.assertIn("16 + 1.28 = 17.28", inconsistent["review_reasons"][0])
        self.assertTrue(inconsistent["needs_review"])

        missing_tax = receipt("17.28", tax_line="")
        self.assertEqual(missing_tax["decisions"][0]["status"], "review")

    def test_sum_of_needs_numeric_single_value_fields(self):
        base = {"name": "Sums", "fields": [
            {"name": "a", "type": "regex", "pattern": r"a=(\d+)", "value_type": "integer"},
            {"name": "b", "type": "regex", "pattern": r"b=(\d+)", "value_type": "integer"},
            {"name": "label", "type": "regex", "pattern": r"l=(\w+)"},
        ]}
        Ruleset.from_dict({**base, "decisions": [
            {"name": "ok", "field": "a", "operator": "eq", "sum_of": ["b"]},
        ]})
        for decision in (
            {"name": "text", "field": "a", "operator": "eq", "sum_of": ["label"]},
            {"name": "both", "field": "a", "operator": "eq", "sum_of": ["b"], "value": 3},
            {"name": "empty", "field": "a", "operator": "eq", "sum_of": []},
            {"name": "contains", "field": "a", "operator": "contains", "sum_of": ["b"]},
        ):
            with self.subTest(decision=decision["name"]), self.assertRaises(RulesError):
                Ruleset.from_dict({**base, "decisions": [decision]})

    def test_lookalike_letters_in_latin_words_still_match(self):
        rules = {"name": "Tax", "fields": [
            {"name": "tax", "type": "regex", "pattern": r"^TAX: (\S+)", "value_type": "string"},
            {"name": "city", "type": "keyword", "keywords": ["Москва"]},
        ]}
        # The X in TAX is Cyrillic; the evidence keeps the text as the engine read it.
        result = interpret(recognized("TA\u0425: 1.28", "Москва"), rules)
        self.assertEqual(result["fields"]["tax"], "1.28")
        self.assertEqual(result["evidence"]["tax"][0]["text"], "TA\u0425: 1.28")
        self.assertTrue(result["evidence"]["tax"][0]["lookalikes_replaced"])
        # Words written entirely in Cyrillic are left alone.
        self.assertEqual(result["fields"]["city"], "Москва")
        self.assertNotIn("lookalikes_replaced", result["evidence"]["city"][0])

    def test_saved_record_confirms_a_low_confidence_value_only_when_they_agree(self):
        profile = load_profile("inventory")
        sure, unsure = 1.0, 0.30000001192092896  # Apple Vision's highest and lowest levels

        def scan(serial, model, serial_confidence=sure, model_confidence=unsure):
            return interpret([
                {"text": "MOTOR CONTROLLER", "confidence": sure},
                {"text": f"SERIAL: {serial}", "confidence": serial_confidence},
                {"text": f"MODEL: {model}", "confidence": model_confidence},
            ], profile, default_minimum_confidence=0.4)

        agrees = scan("NX-402817", "AX-24")
        self.assertEqual(agrees["confirmed_by"], {"model": "Model matches the saved record for this serial"})
        self.assertEqual([item["status"] for item in agrees["decisions"]], ["pass", "pass"])
        self.assertFalse(agrees["needs_review"])

        # The record says AX-48. An unsure reading that disagrees may simply be misread.
        disagrees = scan("NX-402873", "AX-24")
        self.assertEqual(disagrees["confirmed_by"], {})
        self.assertEqual(disagrees["decisions"][1]["status"], "review")
        self.assertTrue(disagrees["needs_review"])

        # An unsure serial cannot vouch for anything, and a fixed expected value does not
        # confirm the serial itself: a misread could land exactly on it.
        unsure_key = scan("NX-402817", "AX-24", serial_confidence=unsure, model_confidence=sure)
        self.assertEqual(unsure_key["confirmed_by"], {})
        self.assertEqual(unsure_key["decisions"][0]["status"], "review")

    def test_receipt_arithmetic_confirms_low_confidence_amounts(self):
        profile = load_profile("receipts")
        unsure = 0.30000001192092896

        def scan(total, date_confidence=1.0):
            return interpret([
                {"text": "DATE: 2025-03-19", "confidence": date_confidence},
                {"text": "SUBTOTAL: $16.00", "confidence": unsure},
                {"text": "TAX: $1.28", "confidence": unsure},
                {"text": f"TOTAL: ${total}", "confidence": unsure},
            ], profile, default_minimum_confidence=0.4)

        adds_up = scan("17.28")
        self.assertEqual(set(adds_up["confirmed_by"]), {"subtotal", "tax", "total"})
        self.assertEqual([item["status"] for item in adds_up["decisions"]], ["pass", "pass"])
        self.assertFalse(adds_up["needs_review"])

        does_not_add_up = scan("19.28")
        self.assertEqual(does_not_add_up["confirmed_by"], {})
        self.assertTrue(does_not_add_up["needs_review"])

        # The date has no independent check, so an unsure date still needs a person.
        unsure_date = scan("17.28", date_confidence=unsure)
        self.assertNotIn("date", unsure_date["confirmed_by"])
        self.assertIn("date: OCR confidence was low or unavailable.", unsure_date["review_reasons"])

    def test_other_doubts_are_never_confirmed(self):
        rules = {
            "name": "Inventory",
            "fields": [
                {"name": "serial", "type": "regex", "pattern": r"serial: (\w+)"},
                {"name": "model", "type": "keyword", "keywords": ["TP5"], "threshold": 0.6},
            ],
            "records": {"GN22": {"model": "TP5"}},
            "decisions": [{"name": "Model agrees", "field": "model", "operator": "eq",
                           "record": {"key_field": "serial", "value_field": "model"}}],
        }
        # "TP6" matches the keyword TP5 only approximately; agreement with the record must not hide that.
        result = interpret([{"text": "Serial: GN22", "confidence": 1.0},
                            {"text": "Model TP6", "confidence": 0.3}], rules)
        self.assertEqual(result["confirmed_by"], {})
        self.assertIn("model: matched approximately.", result["review_reasons"])


if __name__ == "__main__":
    unittest.main()
