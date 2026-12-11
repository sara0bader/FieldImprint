# FieldImprint

LocalVision turns photos into rows you can search, inspect, and export. It reads the printed text on the computer running it, then applies rules you can inspect and edit. Open any result to see the photo, the recognized text, the evidence for extracted fields, and the outcome of each check.

## Open it on your Mac

1. Unzip the project. LocalVision needs Python 3.9 or later and Apple's Xcode Command Line Tools. If these are missing, install [Python for macOS](https://www.python.org/downloads/macos/) and run `xcode-select --install` once in Terminal. Apple Vision depends on the macOS and Xcode versions installed. macOS 12 or later is the intended baseline.
2. In Finder, double-click **Open LocalVision.command**. Your default browser opens to the workspace. The launcher keeps a small Terminal window open while the app runs. Close that window when you're finished.
3. Use **Open a sample** to try it, or choose a ruleset and drop an image into the workspace. Click a field's evidence to highlight the corresponding text in the photo. **Show least certain text** opens the weakest OCR line when a text-only scan needs review.

If the Finder launcher is blocked or another app is using its port, open Terminal in the unzipped folder and run `PYTHONPATH=src python3 -m localvision serve --open --port 8766`. The local browser app listens only on `127.0.0.1` by default. No account or API key is required.

On Linux, install the `tesseract-ocr` command and Python 3.9 or later, then run `python3 -m pip install '.[tesseract]'` from the project folder. Use a virtual environment if your distribution manages system Python packages. Start the interface with `localvision serve --open`. You can optionally use Tesseract on macOS too by installing its command and selecting `--backend tesseract`. To select OCR languages, repeat `--language`, for example `--language fr --language en`. Tesseract requires a language pack for each selected language.

## Try something concrete

| Profile | What to look for |
| --- | --- |
| Equipment inventory | Two similar serial numbers select different stored records. One has a model mismatch. |
| Receipt totals | A sideways receipt is still readable. The rule checks the grand total against an expense limit. |
| Food ingredients | Find a named ingredient and extract the package weight. |
| French packaging | Extract the lot code and volume from a French label. |
| Fiber content | Read 10% wool and 90% polyester. A label with separated names and numbers goes to review. |
| Maintenance keywords | Find alternate spellings and likely typos. An overly blurry photo goes to review. |

**Text only** is useful when you want to search a collection for a word without defining fields. Each scan keeps the original photo and OCR text in the local workspace. The **Review** filter surfaces uncertain results, and **Failed** shows scans that could not complete. A failed decision means a rule ran and returned false.

## Use it in code

To try the bundled fiber example from the project directory without installing the package, run `PYTHONPATH=src python3 -m localvision demo fibers`. The clear sample returns 10% wool and 90% polyester. The ambiguous sample goes to review.

Run `python3 -m pip install .` on macOS to use the `localvision` command. Replace the sample paths and URL with your own inputs.

```bash
localvision profiles
localvision scan --profile receipts ./receipts ./invoice.jpg
localvision scan --rules my-profile.json 'https://example.org/photo.jpg'
localvision search --query polyester --status review
localvision export --format csv --output results.csv
```

```python
from localvision import LocalVision

vision = LocalVision()
results = vision.process(["./photos", "./new-label.jpg"], config="my-profile.json")
for result in results:
    print(result["filename"], result["fields"], result["review_reasons"])

raw_results = vision.export("json")
```

Pass files, folders or public direct HTTP(S) image URLs. Use URLs you have permission to request. Individual inputs can be up to 25 MB. JPEG and PNG are the most portable choices. The bundled OCR engines differ in support for image formats, scripts, languages, and orientation recovery. HEIC uses Apple's decoder when Apple Vision is selected, and previewing HEIC depends on the browser.

### Make your own profile

Save a JSON file such as the example below. Load it in the browser's custom profile option, pass it with `--rules`, or give its path or dictionary to `process`. Find editable examples under `src/localvision/demo/profiles/`.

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

- `regex` reads a capture as a `string`, `integer`, `number`, `percentage`, or `date`. Dates use ISO by default. Set `formats` to a list such as `["%d/%m/%Y"]` for another input format. Set `decimal_separator` to `","` for comma decimals. For compact identifiers, `strip_internal_whitespace: true` removes spaces from the extracted string while preserving the original evidence. Use `multiple: true` when several values are expected.
- `keyword` accepts spelling variants in `keywords`. A `threshold` below `1` enables approximate matches. A fuzzy match retains its evidence and goes to review. `labeled_percentage` associates an adjacent percentage with its named label and flags uncertain matches.
- Decisions can compare a field with a fixed `value` or a `record` selected by another extracted field. See the equipment inventory profile for a complete keyed-record example.

Developers can use `localvision.ocr.make_backend()` to read text with positions and confidence, or `localvision.rules.interpret()` to apply a `Ruleset` to text from another source. A custom engine can implement `OCRBackend` and be passed to `LocalVision(backend=...)`.

## Local storage and accuracy

Your Mac's default data folder is `~/Library/Application Support/LocalVision`. Linux uses `~/.local/share/localvision` or `$XDG_DATA_HOME`. Choose a different folder with `--data-dir` or `LOCALVISION_DATA_DIR`. SQLite records every scan and stores OCR by image bytes, engine version and language configuration. You can apply another profile without repeating OCR. `scan --force` runs OCR again. CSV uses one column per extracted field. JSON also preserves OCR lines, positions, decisions, and evidence.

OCR reads visible text. The rules interpret that text. Image quality, layouts and fonts can make the wording or an association ambiguous, and high OCR confidence can still accompany mistakes. For consequential decisions, inspect the photo and evidence. Explicit URL input contacts the image host to retrieve the image and keeps the URL in the scan history and exports. Recognition and interpretation run on the computer running the app.

Run the unit and integration suite with `PYTHONPATH=src python3 -m unittest discover -s tests -v`. Run the labeled dataset benchmark with `PYTHONPATH=src python3 tools/benchmark.py --backend apple` on a Mac, or switch the backend to `tesseract`. The benchmark measures transcript errors, rule-only accuracy, end-to-end accuracy, cache behavior and diagnostic failures separately. See [HANDOFF.md](HANDOFF.md) for measured results and research.
