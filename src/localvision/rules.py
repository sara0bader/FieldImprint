"""Declarative extraction and review rules over already recognized text."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from difflib import SequenceMatcher
import json
import math
import operator
from pathlib import Path
import re
import unicodedata


_WORD = re.compile(r"[^\W_]+(?:[’'-][^\W_]+)*")
_PERCENT = re.compile(r"(?<![\w.,])[+\-−]?\d+(?:[.,]\d+)?[^\S\n]*[%％]")
_CLAUSE_SEPARATOR = re.compile(r",(?!\d)|(?<!\d),|[;|•\n\r\t]")
_GAP = re.compile(r"[\s:＝=()\[\]–—-]*")
_VALUE_CONNECTOR = re.compile(r"[:=＝]")
_HORIZONTAL_SPACE = r"[^\S\r\n\v\f\x85\u2028\u2029]"
_DATE_SEPARATOR = re.compile(rf"(?<=\d){_HORIZONTAL_SPACE}*([-./]){_HORIZONTAL_SPACE}*(?=\d)")
_OPERATORS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "lte": operator.le,
    "gt": operator.gt,
    "gte": operator.ge,
    "contains": operator.contains,
}
_NUMERIC_TYPES = {"integer", "number", "percentage"}

# The confidence below which a reading counts as uncertain, unless the OCR engine or the
# profile sets its own. Chosen by hand for Tesseract; Apple Vision uses its own default
# (see AppleVisionBackend and HANDOFF.md).
DEFAULT_MINIMUM_CONFIDENCE = 0.60

# Cyrillic and Greek letters that look like Latin ones, from the Unicode confusables list
# (UTS #39). OCR engines sometimes return one inside an otherwise Latin word, such as a
# Cyrillic "Х" in "TAX". Only words that already mix them with Latin letters are changed.
_LOOKALIKES = {
    # Cyrillic
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P",
    "С": "C", "Т": "T", "У": "Y", "Х": "X", "І": "I", "Ј": "J", "Ѕ": "S",
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x",
    "і": "i", "ј": "j", "ѕ": "s",
    # Greek
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X", "ο": "o",
}
_LATIN_LETTER = re.compile(r"[A-Za-z]")

# Wording that changes the meaning of an ingredient-style mention. These are starting
# lists in English and French; extend them for other languages and products.
_NEGATIONS = {"no", "not", "without", "excluding", "except", "sans", "aucun", "aucune"}
_FREE_FROM = re.compile(r"\bfree\s+(?:from|of)\b|\bexempt\s+de\b")
_FREE_AFTER = re.compile(r"[^\S\n]*-?[^\S\n]*(?:free|libre)\b")
_PRECAUTIONS = re.compile(
    r"\bmay\s+(?:also\s+)?contain\b|\btraces?\s+of\b|\bmay\s+include\b|\bshared\s+equipment\b"
    r"|\bsame\s+(?:facility|factory)\b|\bpeut\s+contenir\b|\btraces?\s+(?:de|d['’]|éventuelles)"
)
_CLAUSE_START = re.compile(r"[,;.()\n]")
_SENTENCE_START = re.compile(r"[.;!?\n]")


class RulesError(ValueError):
    """A rule profile is malformed or cannot be evaluated."""


@dataclass(frozen=True)
class _Field:
    name: str
    kind: str
    required: bool
    multiple: bool
    pattern: re.Pattern | None = None
    group: int | str = 0
    value_type: str = "string"
    formats: tuple = ()
    decimal_separator: str = "."
    keywords: tuple = ()
    threshold: float = 1.0
    strip_internal_whitespace: bool = False


@dataclass(frozen=True)
class _Decision:
    name: str
    field: str
    operation: str
    value: object = None
    key_field: str | None = None
    record_field: str | None = None
    sum_fields: tuple = ()


def _check_keys(config, allowed, location):
    extra = config.keys() - allowed
    if extra:
        raise RulesError(f"{location} has unknown options: {', '.join(sorted(extra))}.")


def _mapping(value, location):
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise RulesError(f"{location} must be an object with string keys.")
    return value


def _string(value, location):
    if not isinstance(value, str) or not value.strip():
        raise RulesError(f"{location} must be a nonempty string.")
    return value


def _array(value, location):
    if not isinstance(value, (list, tuple)):
        raise RulesError(f"{location} must be an array.")
    return value


def _flag(config, key, location, default=False):
    value = config.get(key, default)
    if not isinstance(value, bool):
        raise RulesError(f"{location}.{key} must be true or false.")
    return value


def _probability(value, location):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise RulesError(f"{location} must be a number from 0 to 1.")
    return value


def _json_value(value, location):
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (ValueError, TypeError) as error:
        raise RulesError(f"{location} must be a finite JSON value.") from error


def _field(config):
    config = _mapping(config, "Each field")
    name = _string(config.get("name"), "Field name")
    location = f"Field {name!r}"
    kind = _string(config.get("type"), f"{location}.type")
    required = _flag(config, "required", location)
    multiple = _flag(config, "multiple", location)
    common_keys = {"name", "type", "required", "multiple"}

    if kind in {"keyword", "labeled_percentage"}:
        _check_keys(config, common_keys | {"keywords", "threshold"}, location)
        keywords = tuple(
            _string(keyword, f"{location} keyword")
            for keyword in _array(config.get("keywords"), f"{location}.keywords")
        )
        if not keywords or any(not _WORD.search(keyword) for keyword in keywords):
            raise RulesError(f"{location}.keywords must contain searchable words.")
        threshold = _probability(config.get("threshold", 1.0), f"{location}.threshold")
        return _Field(name, kind, required, multiple, keywords=keywords, threshold=threshold)

    if kind != "regex":
        raise RulesError(f"{location}.type must be regex, keyword, or labeled_percentage.")
    _check_keys(
        config,
        common_keys | {
            "pattern", "group", "value_type", "formats", "case_sensitive",
            "decimal_separator", "strip_internal_whitespace",
        },
        location,
    )
    flags = re.MULTILINE
    if not _flag(config, "case_sensitive", location):
        flags |= re.IGNORECASE
    try:
        pattern = re.compile(_string(config.get("pattern"), f"{location}.pattern"), flags)
    except re.error as error:
        raise RulesError(f"{location} has an invalid regular expression: {error}.") from error

    group = config.get("group", 1 if pattern.groups else 0)
    if type(group) is int:
        valid_group = 0 <= group <= pattern.groups
    else:
        valid_group = isinstance(group, str) and group in pattern.groupindex
    if not valid_group:
        raise RulesError(f"{location}.group does not identify a regular expression capture.")
    value_type = _string(config.get("value_type", "string"), f"{location}.value_type")
    if value_type not in {"string", "integer", "number", "percentage", "date"}:
        raise RulesError(f"{location} has an unknown value type {value_type!r}.")

    formats = tuple(
        _string(date_format, f"{location} date format")
        for date_format in _array(config.get("formats", ["%Y-%m-%d"]), f"{location}.formats")
    )
    if not formats:
        raise RulesError(f"{location}.formats must have at least one date format.")
    decimal_separator = config.get("decimal_separator", ".")
    if decimal_separator not in (".", ","):
        raise RulesError(f"{location}.decimal_separator must be '.' or ','.")
    strip_internal_whitespace = _flag(config, "strip_internal_whitespace", location)
    if strip_internal_whitespace and value_type != "string":
        raise RulesError(f"{location}.strip_internal_whitespace requires a string field.")
    return _Field(
        name, kind, required, multiple, pattern, group, value_type, formats, decimal_separator,
        strip_internal_whitespace=strip_internal_whitespace,
    )


def _decision(config, fields):
    config = _mapping(config, "Each decision")
    name = _string(config.get("name"), "Decision name")
    location = f"Decision {name!r}"
    _check_keys(config, {"name", "field", "operator", "value", "record", "sum_of"}, location)
    field = _string(config.get("field"), f"{location}.field")
    if field not in fields:
        raise RulesError(f"{location} refers to unknown field {field!r}.")
    operation = _string(config.get("operator"), f"{location}.operator")
    if operation not in _OPERATORS:
        raise RulesError(f"{location} has an unknown operator {operation!r}.")
    if sum(key in config for key in ("value", "record", "sum_of")) != 1:
        raise RulesError(f"{location} needs exactly one of value, record or sum_of.")
    if "value" in config:
        return _Decision(name, field, operation, value=_json_value(config["value"], f"{location}.value"))
    if "sum_of" in config:
        names = tuple(
            _string(item, f"{location}.sum_of")
            for item in _array(config["sum_of"], f"{location}.sum_of")
        )
        if not names:
            raise RulesError(f"{location}.sum_of must list at least one field.")
        if operation == "contains":
            raise RulesError(f"{location} cannot use contains with sum_of.")
        for item in (field, *names):
            known = fields.get(item)
            if known is None or known.multiple or known.kind != "regex" or known.value_type not in _NUMERIC_TYPES:
                raise RulesError(
                    f"{location}.sum_of must use single-value regex fields with a numeric value_type; "
                    f"{item!r} is not one."
                )
        return _Decision(name, field, operation, sum_fields=names)

    record = _mapping(config["record"], f"{location}.record")
    _check_keys(record, {"key_field", "value_field"}, f"{location}.record")
    key_field = _string(record.get("key_field"), f"{location}.record.key_field")
    record_field = _string(record.get("value_field"), f"{location}.record.value_field")
    if key_field not in fields or fields[key_field].multiple:
        raise RulesError(f"{location} must look up records using a known single-value field.")
    return _Decision(name, field, operation, key_field=key_field, record_field=record_field)


@dataclass(frozen=True)
class Ruleset:
    """A validated rule profile, normally loaded from a JSON object or file."""

    name: str
    fields: tuple = ()
    decisions: tuple = ()
    # None means "use the OCR engine's default"; a profile can set its own.
    minimum_confidence: float | None = None
    records: Mapping | None = None

    @classmethod
    def from_dict(cls, config):
        config = _mapping(config, "Rule profile")
        _check_keys(config, {"name", "minimum_confidence", "fields", "decisions", "records"}, "Rule profile")
        name = _string(config.get("name"), "Profile name")
        minimum = config.get("minimum_confidence")
        if minimum is not None:
            minimum = _probability(minimum, "minimum_confidence")
        fields = tuple(_field(item) for item in _array(config.get("fields", []), "fields"))
        field_by_name = {field.name: field for field in fields}
        if len(field_by_name) != len(fields):
            raise RulesError("Field names must be unique.")
        decisions = tuple(
            _decision(item, field_by_name)
            for item in _array(config.get("decisions", []), "decisions")
        )
        if len({decision.name for decision in decisions}) != len(decisions):
            raise RulesError("Decision names must be unique.")
        records = {
            key: _json_value(dict(_mapping(value, f"Record {key!r}")), f"Record {key!r}")
            for key, value in _mapping(config.get("records", {}), "records").items()
        }
        return cls(name, fields, decisions, minimum, records)

    @classmethod
    def from_json(cls, path):
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8-sig")))


@dataclass(frozen=True)
class _Match:
    value: object
    start: int
    end: int
    similarity: float | None = None
    issue: str | None = None


def _line_value(line, key):
    if isinstance(line, Mapping):
        return line.get(key)
    return getattr(line, key, None)


class _Document:
    def __init__(self, lines):
        text = []
        self.starts = []
        self.confidences = []
        offset = 0
        for line in lines:
            value = _line_value(line, "text") or ""
            score = _line_value(line, "confidence")
            self.starts.append(offset)
            text.append(value)
            self.confidences.append(score if type(score) in (float, int) and 0 <= score <= 1 else None)
            offset += len(value) + 1
        self.text = "\n".join(text)
        # The same text with look-alike letters in mixed-script words made Latin. It has the
        # same length, so match positions point at the original text, which stays the evidence.
        self.match_text = _latin_lookalikes(self.text)

    def evidence(self, match):
        first_line = bisect_right(self.starts, match.start) - 1
        last_line = bisect_right(self.starts, match.end - 1) - 1
        indices = list(range(first_line, last_line + 1))
        confidences = [self.confidences[index] for index in indices]
        confidence = min(confidences) if confidences and None not in confidences else None
        result = {
            "value": match.value,
            "text": self.text[match.start:match.end],
            "line_indices": indices,
            "confidence": confidence,
        }
        if self.match_text[match.start:match.end] != result["text"]:
            result["lookalikes_replaced"] = True
        if match.similarity is not None:
            result["similarity"] = match.similarity
        if match.issue is not None:
            result["issue"] = match.issue
        return result


def _latin_lookalikes(text):
    """Replace Cyrillic and Greek look-alikes inside words that also contain Latin letters."""
    if not any(character in _LOOKALIKES for character in text):
        return text

    def replace(word):
        value = word.group()
        if not _LATIN_LETTER.search(value) or not any(character in _LOOKALIKES for character in value):
            return value
        return "".join(_LOOKALIKES.get(character, character) for character in value)

    return _WORD.sub(replace, text)


def _normalize_word(word):
    return unicodedata.normalize("NFKC", word).casefold().replace("’", "'")


def _word_matches(text, field):
    words = list(_WORD.finditer(text))
    normalized = [_normalize_word(word.group()) for word in words]
    aliases = {}
    for keyword in field.keywords:
        tokens = _WORD.findall(keyword)
        aliases.setdefault(len(tokens), []).append(" ".join(map(_normalize_word, tokens)))

    matches = []
    for length, values in aliases.items():
        for index in range(len(words) - length + 1):
            observed = " ".join(normalized[index:index + length])
            if observed in values:
                similarity = 1.0
            elif field.threshold < 1:
                similarity = max(SequenceMatcher(None, value, observed, autojunk=False).ratio() for value in values)
            else:
                continue
            if similarity >= field.threshold:
                hit = _Match(field.keywords[0], words[index].start(), words[index + length - 1].end(), similarity)
                matches.append((hit, range(index, index + length)))

    matches.sort(key=lambda candidate: (-candidate[0].similarity, -len(candidate[1]), candidate[0].start))
    occupied = set()
    chosen = []
    for hit, indices in matches:
        if occupied.isdisjoint(indices):
            chosen.append(hit)
            occupied.update(indices)
    return sorted(chosen, key=lambda hit: hit.start)


def _number(raw, decimal_separator):
    cleaned = raw.strip().replace("−", "-")
    if len(cleaned) > 128:
        raise ValueError("the number is outside the supported range")
    grouping = "," if decimal_separator == "." else "."
    if grouping in cleaned or re.search(r"\s", cleaned):
        groups = rf"(?:\d{{1,3}}(?:[{re.escape(grouping)}\s]\d{{3}})+)"
    else:
        groups = r"\d+"
    fraction = rf"(?:{re.escape(decimal_separator)}\d+)?"
    if not re.fullmatch(rf"[-+]?{groups}{fraction}", cleaned):
        raise ValueError("the number format is unclear")
    cleaned = re.sub(r"\s", "", cleaned.replace(grouping, ""))
    return Decimal(cleaned.replace(decimal_separator, "."))


def _json_number(number):
    if number == number.to_integral_value():
        return int(number)
    result = float(number)
    if not math.isfinite(result):
        raise ValueError("the number is outside the supported range")
    return result


def _calendar_dates(raw, formats):
    dates = set()
    for date_format in formats:
        try:
            dates.add(datetime.strptime(raw, date_format).date().isoformat())
        except ValueError:
            continue
    return dates


def _convert(raw, field):
    raw = raw.strip()
    if field.value_type == "string":
        return re.sub(_HORIZONTAL_SPACE, "", raw) if field.strip_internal_whitespace else raw
    if field.value_type == "date":
        dates = _calendar_dates(raw, field.formats)
        if not dates:
            dates = _calendar_dates(_DATE_SEPARATOR.sub(r"\1", raw), field.formats)
        if len(dates) != 1:
            raise ValueError("the date does not resolve to one valid calendar date")
        return dates.pop()
    if field.value_type == "percentage":
        raw = raw.rstrip("%％")
    number = _number(raw, field.decimal_separator)
    if field.value_type == "integer" and number != number.to_integral_value():
        raise ValueError("the value is not a whole number")
    return _json_number(number)


def _regex_matches(text, field):
    for match in field.pattern.finditer(text):
        raw = match.group(field.group)
        if raw is None or not raw.strip() or match.start() == match.end():
            continue
        try:
            yield _Match(_convert(raw, field), match.start(), match.end())
        except (ValueError, OverflowError) as error:
            yield _Match(None, match.start(), match.end(), issue=str(error))


def _adjacent_percentage(clause, label, percentages, direction):
    before_index = next(
        (index for index in range(len(percentages) - 1, -1, -1) if percentages[index].end() <= label.start),
        None,
    )
    after_index = next(
        (index for index, percent in enumerate(percentages) if percent.start() >= label.end),
        None,
    )
    before = percentages[before_index] if before_index is not None else None
    after = percentages[after_index] if after_index is not None else None
    before_gap = clause[before.end():label.start] if before else ""
    after_gap = clause[label.end:after.start()] if after else ""
    before = before if before and _GAP.fullmatch(before_gap) else None
    after = after if after and _GAP.fullmatch(after_gap) else None
    if before is None and after is None:
        return None, "no percentage appears next to the label"

    before_explicit = before is not None and _VALUE_CONNECTOR.search(before_gap)
    after_explicit = after is not None and _VALUE_CONNECTOR.search(after_gap)
    ambiguous = "the nearby percentage could refer to a different label"
    if direction == "number_first" and before and not after_explicit:
        return before, None
    if direction == "label_first" and after and not before_explicit:
        return after, None
    if direction:
        return None, ambiguous

    if before and after:
        if bool(before_explicit) != bool(after_explicit):
            return (before if before_explicit else after), None
        return None, "more than one nearby percentage is plausible"

    # Without a clear clause order, an unmarked percentage between two
    # plausible labels could belong to either. Keep it for human review.
    if before:
        boundary = percentages[before_index - 1].end() if before_index else 0
        opposing_text = clause[boundary:before.start()]
        opposing_words = list(_WORD.finditer(opposing_text))
        if not before_explicit and opposing_words and _GAP.fullmatch(opposing_text[opposing_words[-1].end():]):
            return None, ambiguous
        return before, None

    boundary = percentages[after_index + 1].start() if after_index + 1 < len(percentages) else len(clause)
    opposing_text = clause[after.end():boundary]
    opposing_word = _WORD.search(opposing_text)
    if not after_explicit and opposing_word and _GAP.fullmatch(opposing_text[:opposing_word.start()]):
        return None, ambiguous
    return after, None


def _percentage_matches(text, field):
    offset = 0
    parts = re.split(f"({_CLAUSE_SEPARATOR.pattern})", text)
    for index, clause in enumerate(parts):
        if index % 2:
            offset += len(clause)
            continue
        percentages = list(_PERCENT.finditer(clause))
        direction = None
        if percentages:
            leading_words = bool(_WORD.search(clause[:percentages[0].start()]))
            trailing_words = bool(_WORD.search(clause[percentages[-1].end():]))
            if leading_words != trailing_words:
                direction = "label_first" if leading_words else "number_first"

        for label in _word_matches(clause, field):
            percentage, issue = _adjacent_percentage(clause, label, percentages, direction)
            if percentage is None:
                yield _Match(None, offset + label.start, offset + label.end, label.similarity, issue)
                continue
            raw = percentage.group().rstrip("%％")
            try:
                value = _json_number(_number(raw, "," if "," in raw else "."))
            except (ValueError, OverflowError) as error:
                issue = str(error)
                value = None
            yield _Match(
                value,
                offset + min(label.start, percentage.start()),
                offset + max(label.end, percentage.end()),
                label.similarity,
                issue,
            )
        offset += len(clause)


def _selected_field(field, evidence, minimum):
    """Choose a field's value. Returns the value, reasons for doubt, and whether OCR
    confidence was low. Low confidence is kept apart because an independent check
    can confirm the value; the other reasons always need a person."""
    reasons = []
    low_confidence = False
    if not field.multiple and any(hit.get("similarity") == 1 for hit in evidence):
        competitive = [hit for hit in evidence if hit.get("similarity") == 1]
    else:
        competitive = evidence

    issues = dict.fromkeys(hit["issue"] for hit in competitive if "issue" in hit)
    reasons.extend(f"{field.name}: {issue}." for issue in issues)
    by_value = {}
    for hit in competitive:
        if hit["value"] is not None:
            by_value.setdefault(hit["value"], []).append(hit)
    values = list(by_value)
    if not values and field.required and not reasons:
        reasons.append(f"{field.name}: required field was not found.")
    if len(values) > 1 and not field.multiple:
        reasons.append(f"{field.name}: different values were found.")
    for hits in by_value.values():
        if all(hit.get("similarity", 1) < 1 for hit in hits):
            reasons.append(f"{field.name}: matched approximately.")
        if minimum and all(hit["confidence"] is None or hit["confidence"] < minimum for hit in hits):
            low_confidence = True

    if field.multiple:
        value = values
    else:
        value = values[0] if len(values) == 1 else None
    return value, list(dict.fromkeys(reasons)), low_confidence


def _confirmations(decisions, fields, doubtful, low_confidence, records):
    """Find low-confidence values that an independent check confirms exactly.

    Only two kinds of check count, and only when they agree exactly:
    - an "eq" sum_of check: the parts add up to the total, so every number in it is
      confirmed. A misread digit would have to be cancelled by another misread to pass.
    - an "eq" record check: the value equals the saved record for a key that was itself
      read reliably, so two separate readings agree with the saved data.
    A fixed "value" is deliberately not enough: one misread could land on exactly the value
    the rule expects, with nothing independent to catch it. Values with any other doubt
    (approximate match, conflicting readings, unparseable text) are never confirmed.
    """
    confirmed = {}

    def unsure(name):
        return name in low_confidence and name not in confirmed

    changed = True
    while changed:
        changed = False
        for decision in decisions:
            if decision.operation != "eq":
                continue
            if decision.sum_fields:
                names = (decision.field, *decision.sum_fields)
                if any(fields[name] is None or name in doubtful for name in names):
                    continue
                if not any(unsure(name) for name in names):
                    continue
                total = sum((Decimal(str(fields[name])) for name in decision.sum_fields), Decimal(0))
                if Decimal(str(fields[decision.field])) != total:
                    continue
                for name in names:
                    if unsure(name):
                        confirmed[name] = decision.name
                        changed = True
            elif decision.key_field is not None:
                key, value = fields[decision.key_field], fields[decision.field]
                if (key is None or value is None or not unsure(decision.field)
                        or decision.key_field in doubtful or decision.field in doubtful
                        or unsure(decision.key_field)):
                    continue
                record = records.get(str(key), {})
                expected = record.get(decision.record_field)
                if decision.record_field in record and type(expected) is type(value) and expected == value:
                    confirmed[decision.field] = decision.name
                    changed = True
    return confirmed


def _fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _edit_distance(first, second):
    previous = list(range(len(second) + 1))
    for row, left in enumerate(first, start=1):
        current = [row]
        for column, right in enumerate(second, start=1):
            current.append(min(current[-1] + 1, previous[column] + 1, previous[column - 1] + (left != right)))
        previous = current
    return previous[-1]


def _last_boundary(pattern, text, end):
    boundary = 0
    for match in pattern.finditer(text, 0, end):
        boundary = match.end()
    return boundary


def _text_contains(actual, expected):
    """Find a term in text the way a person reads an ingredient list.

    Case is ignored. A mention counts only as a whole word that is not negated ("no flax",
    "flax-free") or part of a warning ("may contain flax"). Mentions of the other kinds go
    to review instead of passing or failing.
    """
    haystack = _fold(actual)
    needle = _fold(expected).strip()
    if not needle:
        return "pass", None
    qualified = None
    for match in re.finditer(re.escape(needle), haystack):
        start, end = match.span()
        if (start and haystack[start - 1].isalnum()) or (end < len(haystack) and haystack[end].isalnum()):
            word_start, word_end = start, end
            while word_start and haystack[word_start - 1].isalnum():
                word_start -= 1
            while word_end < len(haystack) and haystack[word_end].isalnum():
                word_end += 1
            reason = f"{expected!r} appears only inside the longer word {haystack[word_start:word_end]!r}"
        else:
            clause = haystack[_last_boundary(_CLAUSE_START, haystack, start):start]
            sentence = haystack[_last_boundary(_SENTENCE_START, haystack, start):start]
            if _PRECAUTIONS.search(sentence):
                reason = f"{expected!r} appears only in a 'may contain' or similar warning"
            elif (_NEGATIONS.intersection(_WORD.findall(clause)) or _FREE_FROM.search(sentence)
                  or _FREE_AFTER.match(haystack, end)):
                reason = f"{expected!r} appears only with wording such as 'no', 'free from' or '-free'"
            else:
                return "pass", None
        qualified = qualified or reason
    if qualified:
        return "review", qualified
    return "fail", None


def _compare(operation, actual, expected):
    """Return a status and, when useful, the reason for it."""
    if operation == "contains":
        if isinstance(actual, str) and isinstance(expected, str):
            return _text_contains(actual, expected)
        if isinstance(actual, list) and isinstance(expected, str):
            found = any(isinstance(item, str) and _fold(item) == _fold(expected) for item in actual)
            return ("pass" if found else "fail"), None
    passed = _OPERATORS[operation](actual, expected)
    if (operation in {"eq", "ne"} and isinstance(actual, str) and isinstance(expected, str)
            and min(len(actual), len(expected)) >= 4
            and _edit_distance(_fold(actual), _fold(expected)) == 1):
        # A single different character is the most common OCR mistake. Don't report a
        # confident mismatch (or a confident difference) when the photo may simply be misread.
        return "review", f"{actual!r} is one character away from {expected!r}, so it may be misread"
    return ("pass" if passed else "fail"), None


def _number_text(value):
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def _decision_result(decision, fields, uncertain, records):
    status = "review"
    reason = None
    actual = fields[decision.field]
    expected = decision.value
    key_field = decision.key_field
    ready = decision.field not in uncertain and actual is not None and actual != []
    if key_field is not None:
        key = fields[key_field]
        record = records.get(str(key), {})
        expected = record.get(decision.record_field)
        ready = ready and key_field not in uncertain and decision.record_field in record
    if decision.sum_fields:
        parts = [fields[name] for name in decision.sum_fields]
        ready = ready and all(
            value is not None and name not in uncertain for name, value in zip(decision.sum_fields, parts)
        )
        if ready:
            total = sum((Decimal(str(value)) for value in parts), Decimal(0))
            expected = _json_number(total)
            passed = _OPERATORS[decision.operation](Decimal(str(actual)), total)
            status = "pass" if passed else "fail"
            if not passed:
                reason = (
                    f"{' + '.join(_number_text(value) for value in parts)} = {_number_text(total)}, "
                    f"but {decision.field} was read as {_number_text(actual)}, so one of these values may be misread"
                )
    elif ready:
        try:
            status, reason = _compare(decision.operation, actual, expected)
        except TypeError:
            status = "review"
    result = {
        "name": decision.name,
        "field": decision.field,
        "status": status,
        "expected": expected,
        "actual": actual,
    }
    if key_field is not None:
        result["record_key"] = fields[key_field]
    if decision.sum_fields:
        result["sum_of"] = {name: fields[name] for name in decision.sum_fields}
    if reason:
        result["reason"] = reason
    return result


def interpret(ocr_lines, ruleset, default_minimum_confidence=DEFAULT_MINIMUM_CONFIDENCE):
    """Extract values, preserve match evidence, and evaluate configured decisions.

    default_minimum_confidence is the OCR engine's review cut-off. It applies unless the
    profile sets its own minimum_confidence.
    """
    if isinstance(ruleset, Mapping):
        ruleset = Ruleset.from_dict(ruleset)
    minimum = ruleset.minimum_confidence
    if minimum is None:
        minimum = default_minimum_confidence
    document = _Document(ocr_lines)
    strategies = {
        "regex": _regex_matches,
        "keyword": _word_matches,
        "labeled_percentage": _percentage_matches,
    }
    fields = {}
    evidence = {}
    uncertain = set()
    review_reasons = []
    if not document.text.strip():
        review_reasons.append("No text was recognized.")
    elif minimum and not any(
        confidence is not None and confidence >= minimum
        for confidence in document.confidences
    ):
        review_reasons.append("OCR confidence was low or unavailable throughout the image.")

    doubtful = {}
    low_confidence = set()
    for field in ruleset.fields:
        matches = strategies[field.kind](document.match_text, field)
        evidence[field.name] = [document.evidence(match) for match in matches]
        value, reasons, low = _selected_field(field, evidence[field.name], minimum)
        fields[field.name] = value
        if reasons:
            doubtful[field.name] = reasons
        if low:
            low_confidence.add(field.name)

    # A low-confidence value can be confirmed by an independent check that agrees exactly.
    records = ruleset.records or {}
    confirmed_by = _confirmations(ruleset.decisions, fields, doubtful, low_confidence, records)
    for field in ruleset.fields:
        reasons = list(doubtful.get(field.name, []))
        if field.name in low_confidence and field.name not in confirmed_by:
            reasons.append(f"{field.name}: OCR confidence was low or unavailable.")
        if reasons:
            uncertain.add(field.name)
            review_reasons.extend(reasons)

    # Arithmetic checks run first. If the numbers don't add up, at least one of them was
    # probably misread, so no other decision should rely on those values.
    results = {}
    for decision in ruleset.decisions:
        if decision.sum_fields:
            result = _decision_result(decision, fields, uncertain, records)
            results[decision.name] = result
            if result["status"] == "fail":
                uncertain.update((decision.field, *decision.sum_fields))
                review_reasons.append(f"{decision.name}: {result['reason']}.")
    for decision in ruleset.decisions:
        if decision.name not in results:
            results[decision.name] = _decision_result(decision, fields, uncertain, records)
    decisions = [results[decision.name] for decision in ruleset.decisions]
    review_reasons.extend(
        f"{decision['name']}: {decision.get('reason') or 'decision needs a reliable value and reference'}."
        for decision in decisions
        if decision["status"] == "review"
    )
    return {
        "fields": fields,
        "evidence": evidence,
        "decisions": decisions,
        "needs_review": bool(review_reasons),
        "review_reasons": review_reasons,
        "minimum_confidence": minimum,
        # Fields read with low confidence that an independent check confirmed, and which check.
        "confirmed_by": confirmed_by,
    }
