# FieldImprint

FieldImprint is the home of **LocalVision**, an app that reads the printed text in your photos and turns it into rows you can search, check and export.

- **It runs on your own computer.** Photos are read on the machine running the app. There is no account, no API key and no upload to a service.
- **It shows its work.** Open any result to see the photo, the text that was read, where each value came from, and how every check turned out.
- **It asks when it isn't sure.** Blurry photos, unclear layouts and approximate matches go to a **Review** list instead of being guessed.

## Start on a Mac

1. **Install what it needs, once.** LocalVision needs Python 3.9 or later and Apple's Xcode Command Line Tools. If you don't have them, install [Python for macOS](https://www.python.org/downloads/macos/), then open Terminal and run `xcode-select --install`. macOS 12 or later is recommended; how well Apple's text recognition works depends on your macOS and Xcode versions.
2. **Open it.** Unzip the project and double-click **Open LocalVision.command** in Finder. Your browser opens to the workspace. A small Terminal window stays open while the app runs; close it when you're done.
3. **Try it.** Click **Open a sample**, or pick a ruleset and drop a photo onto the page. Click a value's evidence to highlight where it was read in the photo.

If macOS blocks the launcher, or another app is already using its port, open Terminal in the project folder and run:

```bash
PYTHONPATH=src python3 -m localvision serve --open --port 8766
```

The app only accepts connections from your own computer (`127.0.0.1`).

## Start on Linux

Install the `tesseract-ocr` command and Python 3.9 or later. Then, in the project folder (inside a virtual environment if your system requires one):

```bash
python3 -m pip install '.[tesseract]'
```

```bash
localvision serve --open
```

You can also use Tesseract on a Mac: install it and add `--backend tesseract`. To read several languages, repeat `--language`, for example `--language fr --language en`. Tesseract needs its language pack installed for each one.

## Try the examples

| Example | What to look for |
| --- | --- |
| Equipment inventory | Two similar serial numbers are matched to different saved records. One has the wrong model. |
| Receipt totals | A sideways receipt is still read. The subtotal and tax must add up to the total, and the total is checked against an expense limit. |
| Food ingredients | A named ingredient is found and the package weight is read. |
| French packaging | The lot code and volume are read from a French label. |
| Fiber content | 10% wool and 90% polyester are read correctly. A label where names and numbers are on separate lines goes to review. |
| Maintenance keywords | Alternate spellings and likely typos are found. A photo that is too blurry goes to review. |

Choose **Text only** when you just want to read and search everything without defining fields. In text-only results, **Show least certain text** jumps to the line the app was least sure about.

## Understanding a result

Every photo ends up in one of three places:

- **OK**: everything was read and every check could run.
- **Review**: something needs a person to look. The reasons are listed with the result.
- **Failed**: the photo could not be processed at all, for example because the file is damaged.

Use the **Review** and **Failed** filters in the photo list to find them.

Each check (a "decision") has its own outcome. **Pass** and **fail** mean the check ran and returned yes or no. **Review** means it could not run safely, usually because a value was missing or uncertain. A failed *check* is not the same as a failed *photo*.

## Use it from the command line or Python

To try the fiber example without installing anything:

```bash
PYTHONPATH=src python3 -m localvision demo fibers
```

The clear sample returns 10% wool and 90% polyester; the ambiguous one goes to review.

To use the `localvision` command everywhere, install it with `python3 -m pip install .` (on Linux, use the Tesseract install above). Then replace these example paths and URL with your own:

```bash
localvision profiles
localvision scan --profile receipts ./receipts ./invoice.jpg
localvision scan --rules my-profile.json 'https://example.org/photo.jpg'
localvision search --query polyester --status review
localvision export --format csv --output results.csv
```

From Python:

```python
from localvision import LocalVision

vision = LocalVision()
results = vision.process(["./photos", "./new-label.jpg"], config="my-profile.json")
for result in results:
    print(result["filename"], result["fields"], result["review_reasons"])

raw_results = vision.export("json")
```

You can pass files, folders, or direct links to public images (only links you are allowed to use). Each image can be up to 25 MB. JPEG and PNG work everywhere; support for other formats, scripts, languages and sideways photos differs between the two engines. HEIC photos are read by Apple's decoder when Apple Vision is selected; whether the browser can preview them depends on the browser.

## Make your own profile

A profile is a small JSON file that says which values to pull out and which checks to run. Start from one of the examples in `src/localvision/demo/profiles/`, or from this:

```json
{
  "name": "Label intake",
  "minimum_confidence": 0.65,
  "fields": [
    {"name": "lot", "type": "regex", "pattern": "\\bLOT\\s*:\\s*([A-Z0-9-]+)", "required": true},
    {"name": "wool", "type": "labeled_percentage", "keywords": ["wool", "laine"], "required": true}
  ],
  "decisions": [{"name": "At least 50% wool", "field": "wool", "operator": "gte", "value": 50}]
}
```

`minimum_confidence` is optional. A value read with lower confidence than this goes to review. Leave it out to use the engine's own setting: 0.4 for Apple Vision, which reports confidence in only a few coarse steps, and 0.60 for Tesseract. Each result records the cut-off that was used.

A low-confidence value is accepted without review only when an independent check agrees with it exactly:

- an `eq` check with `sum_of` adds up exactly, which confirms every number in it; or
- an `eq` check against a saved `record` matches, and the key used to look up the record (such as the serial number) was itself read confidently.

The result then says which check confirmed the value. A check against a fixed `value` never confirms anything, because a misread could land exactly on the value the rule expects. Any other doubt, such as an approximate match or two different readings, always goes to review.

Load it with **Custom rules** in the browser, with `--rules` on the command line, or by passing its path or contents to `process` in Python.

There are three kinds of field:

- **`regex`** finds text with a pattern and reads the captured part as a `string`, `integer`, `number`, `percentage` or `date` (set with `value_type`).
  - Dates are expected as `2025-03-19` unless you list other `formats`, such as `["%d/%m/%Y"]`.
  - Set `decimal_separator` to `","` for numbers like `12,50`.
  - `strip_internal_whitespace: true` removes stray spaces inside codes like `FR - 028`, while keeping the original text as evidence.
  - `multiple: true` collects every match instead of expecting one.
- **`keyword`** looks for any of the words in `keywords`, including spelling variants. A `threshold` below `1` also accepts near-misses such as typos; those always go to review.
- **`labeled_percentage`** finds a percentage next to its label, such as `10% wool`, and sends unclear pairings to review.

Checks (`decisions`) compare a field with one of three things:

- a fixed **`value`**, for example `"value": 25`;
- a saved **`record`** looked up by another field (see the equipment inventory example);
- the **`sum_of`** other number fields, for example `"sum_of": ["subtotal", "tax"]` on the `total` field. If the numbers don't add up, one of them was probably misread, so the check fails, the photo goes to review, and no other check trusts those values. See the receipt totals example.

The operators are `eq`, `ne`, `lt`, `lte`, `gt`, `gte` and `contains`. A few of them are deliberately cautious:

- **`contains`** ignores upper and lower case and looks for the whole word. If the word only appears in a warning ("may contain flax", "traces of flax"), after a negation ("no flax", "flax-free", "free from: flax") or inside a longer word ("flaxseed"), the check goes to review instead of passing. The lists of warning and negation words are in English and French and are a starting point, not a guarantee.
- **`eq` and `ne`** go to review when a text value is exactly one character away from the expected one (for example `NX-402877` against `NX-402817`), because that is usually a misread rather than a real difference.

Before matching, Cyrillic or Greek letters that look like Latin ones are read as Latin when they sit inside an otherwise Latin word, such as a Cyrillic `Х` in `TAX`. The evidence keeps the text exactly as it was read and is marked "look-alike letters read as Latin".

Developers can also call `localvision.ocr.make_backend()` to read text with positions and confidence, `localvision.rules.interpret()` to apply a profile to text from anywhere, or plug in their own engine by implementing `OCRBackend` and passing it to `LocalVision(backend=...)`.

## Where your data is kept

- Mac: `~/Library/Application Support/LocalVision`
- Linux: `~/.local/share/localvision`, or under `$XDG_DATA_HOME` if set
- Anywhere else you like: `--data-dir` or the `LOCALVISION_DATA_DIR` environment variable

Every scan is recorded in a local SQLite database, together with a copy of the photo. Text that has been read once is reused when you apply a different profile to the same photo, so it isn't read again; use `scan --force` to read it again anyway. CSV exports have one column per field. JSON exports also include every line of text, its position, the checks and the evidence.

When you give a URL, the app contacts that website to download the image, and the URL is kept in the history and exports. Reading and interpreting still happen on your computer.

## How accurate is it?

So far LocalVision has only been measured on 11 synthetic test photos. On those it reads clean printed text almost perfectly with both engines, and its rules pick the right values. With Apple Vision it still sends some correct photos to review (3 of 11 test photos, down from 6), because it reports low confidence on text it actually read correctly. It has not yet been tested on real-world photos, handwriting, strong perspective or non-Latin scripts. See [HANDOFF.md](HANDOFF.md) for the measured results.

The text can be read correctly and still be misunderstood, and the app can be confident and still wrong. For anything that matters, look at the photo and the highlighted evidence before acting on a result.

## For contributors

Run the tests:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Run the benchmark on a Mac (or use `--backend tesseract`):

```bash
PYTHONPATH=src python3 tools/benchmark.py --backend apple
```

The benchmark reports reading errors, rule accuracy on perfect text, end-to-end accuracy with 95% intervals, the cause of each mistake, how trustworthy the engine's confidence is, and caching. [AGENTS.md](AGENTS.md) explains how to work on the project.
