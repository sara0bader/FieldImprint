---
name: write-a-profile
description: Turn a goal ("pull the lot code and volume off these labels") and a few sample photos into a LocalVision JSON profile, test it on known text first, then on the photos, and explain the result to the owner. Use when someone wants LocalVision to extract new fields or make new pass/fail checks.
---

# Write a LocalVision profile

A profile tells LocalVision which values to pull out of a photo's text and which checks to run on them. The goal is a profile that gets the right answer on clear photos and **sends anything doubtful to review instead of guessing**.

## 1. Understand the job before writing anything

Ask, or work out from the request:

- Which values are needed, and what do they look like on the label? (`LOT: FR-028`, `NET WT 125 g`, `10% wool`.)
- Which checks matter, and what happens when one fails? A failed allergen check is far more serious than a failed color check; say so in the profile's decision names.
- Is there a list of known records to compare against, such as an inventory of serial numbers?

If there are no sample photos, ask for two or three. If the photos are private, keep them out of the repository.

## 2. Read the samples once and keep the text

Scan the samples with text only, so you see exactly what the engine reads:

```bash
PYTHONPATH=src python3 -m localvision scan ./samples
```

Copy each photo's recognized lines into a scratch file. Notice where the engine differs from what is printed: extra spaces inside codes, look-alike letters (`O` and `0`, Latin `X` and Cyrillic `Х`), dropped accents. Your patterns must cope with those, but only in ways that cannot create a wrong value.

## 3. Write the profile

Start from the closest example in `src/localvision/demo/profiles/`. The README section "Make your own profile" lists every option. Some rules of thumb:

- **Anchor every pattern to its label.** `\bLOT\s*:\s*([A-Z0-9-]+)` is safe; `([A-Z]{2}-\d{3})` alone will grab the wrong code sooner or later.
- **Stay on one line.** Use `[^\S\r\n]*` instead of `\s*` inside a value so a pattern cannot join text from two different lines.
- **Use `value_type`** (`integer`, `number`, `date`, `percentage`) so a value that does not parse goes to review rather than through as text.
- **Use `strip_internal_whitespace`** for codes that the engine may split with spaces. The original text is still kept as evidence.
- **Use a `threshold` below 1 only when typos are expected.** Approximate matches always go to review.
- **Mark fields `required`** when a missing value should make a person look.
- **Know what `contains` does.** It ignores case, needs the whole word, and sends "may contain", "no …", "…-free" and longer words like "flaxseed" to review. Its warning and negation word lists only cover common English and French wording, so for safety-relevant checks test the real wording on your labels and tell the owner what it may miss.
- **Add arithmetic when the numbers should add up.** A `sum_of` check (for example subtotal + tax = total) catches misread digits that confidence alone misses.

## 4. Test on perfect text first

Before touching photos, check that the rules work when the text is exactly right. If they fail here, the problem is the profile, not the camera or the engine.

```python
from localvision.rules import interpret
from localvision.ocr import OCRLine
import json

profile = json.load(open("my-profile.json"))
lines = [OCRLine("LOT: FR-028", 1.0), OCRLine("VOLUME: 330 mL", 1.0)]
print(interpret(lines, profile))
```

Also try the awkward cases you noticed in step 2, and a few that should *not* match: a different label, a value on the next line, a misspelling. Each should either give the right value or go to review with a clear reason.

## 5. Test on the photos

```bash
PYTHONPATH=src python3 -m localvision scan --rules my-profile.json ./samples
```

Stored OCR is reused, so this is quick. Open the results in the browser (`PYTHONPATH=src python3 -m localvision serve --open`) and click each field's evidence to see that it highlights the right words.

For every wrong or flagged result, say which kind it is:

- **Rule problem**: it was also wrong on perfect text. Fix the profile.
- **Reading problem**: the engine misread characters. Note it; a clearer photo or another engine may help, but do not loosen the profile until it accepts wrong values.
- **Confidence problem**: the text was right but the engine was unsure, so it went to review. Note it; do not lower `minimum_confidence` just to make one photo pass.

## 6. Hand it over

Tell the owner, in plain words:

- what the profile extracts and checks;
- how it did on the samples, with the counts (for example "5 of 6 correct, 1 sent to review because the lot code was blurred");
- what it cannot handle yet;
- exactly how to try it themselves.

If the profile is meant to ship with LocalVision, add it to `src/localvision/demo/profiles/`, add its photos and expected answers to `src/localvision/demo/manifest.json`, run the tests and benchmark, and record the result in `HANDOFF.md` with the date.
