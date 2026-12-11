---
name: measure-accuracy
description: Run LocalVision's tests and benchmark on each available OCR engine, explain where every mistake came from (rules, misread text, or low confidence) with honest uncertainty, and record the results in HANDOFF.md. Use after any change to recognition, rules, profiles or demo data, or when the owner asks how accurate LocalVision is.
---

# Measure how accurate LocalVision is

The point is not to produce a good-looking number. It is to find out what LocalVision gets wrong, why, and how sure we can be.

## 1. Run the tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Apple Vision tests are skipped off a Mac; say so rather than counting them as passed.

## 2. Run the benchmark on each engine separately

On a Mac:

```bash
PYTHONPATH=src python3 tools/benchmark.py --backend apple --language en-US --language fr-FR
```

With Tesseract (Linux, or a Mac with Tesseract installed):

```bash
PYTHONPATH=src python3 tools/benchmark.py --backend tesseract --language fr --language en
```

Add `--json` to keep the full results. Record the engine version, operating system and language options with every result; they change the numbers.

## 3. Read the report

The benchmark runs the same rules three times: on the true text, on the engine's text with every line fully trusted, and on the engine's text with its own confidence. Each wrong answer is blamed on the first run where it goes wrong:

- **Rules**: wrong even on perfect text. The profile or the rule code needs fixing.
- **Misread text**: right on perfect text, but wrong on the engine's text even when it is fully trusted. The engine, the photo or the language settings are the cause.
- **Correct text with low reported confidence**: right on the engine's text when it is fully trusted, so only the engine's confidence changed the outcome, usually by sending the photo to review. The review cut-off, not the reading, is the cause. A photo can land here even with a harmless misread elsewhere on it.

The **line confidence** section shows, for each confidence level, how often lines were actually read exactly, and how many lines each cut-off would keep. Look for:

- confident lines that were wrong (high confidence is not proof);
- correct lines with low confidence (these are the ones that fill the review queue);
- how many *distinct* confidence values the engine uses. If there are only a handful, one cut-off cannot separate good readings from bad ones.

## 4. Report it honestly

Write for the owner, in plain language:

- Each engine on its own. Never add Apple Vision and Tesseract results together.
- Counts with their sample size and 95% interval, for example "13/13 decisions (95% interval 77–100%) on 11 synthetic photos". Say what the photos are: today they are synthetic, in one font, and the profiles were written while looking at them, so they flatter the system.
- The cause of each mistake, using the three groups above.
- Anything that surprised you, and anything you could not test.

## 5. Record it

Add a dated entry under **Results** in `HANDOFF.md`. Keep earlier results; if a new run disagrees with an old one, say so and say why if you know. Update the **Where things stand** table if the picture has changed, and move anything you learned into **Open questions** if it is still unresolved.
