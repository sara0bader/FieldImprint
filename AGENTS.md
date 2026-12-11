# Working on LocalVision

This file is for anyone, human or AI assistant, who changes this project. Read it before you start.

LocalVision reads the printed text in photos on the owner's own computer, pulls out the values a profile asks for, and checks them against simple rules. Every answer points back to the exact words in the photo it came from. The GitHub repository is called FieldImprint; the app, Python package and command are called LocalVision.

## Who you are working with

The owner is learning by using the product. They decide best after they have tried something, not after reading about it. So:

- Explain every change in plain language: what changed, why, and what they will notice.
- Finish with something they can try: a command to run, a sample to open, or a before-and-after to compare. Write down the exact steps.
- Say what you are unsure about. A result that comes with its doubts is more useful than one that sounds certain.

## What you can decide alone, and what needs a yes first

Go ahead with ordinary, reversible work: fixing bugs, adding tests, tidying code, improving measurements and documentation.

Ask the owner first before you:

- take the product in a new direction, such as adding cloud AI, accounts, or a new kind of input;
- remove or noticeably change a feature people already use;
- spend money, or sign up for any service;
- publish anything, including making the repository public, releasing a package, or sharing a link. The project and repository names also need the owner's approval before any public release.

## What must stay out of the project

- Look at the private reference implementation and other repositories if you need to, but never change them or copy their code, assets or data here.
- Never add personal photos, private datasets, credentials, API keys, or paths from someone's computer (like `/Users/name/...`). Check error messages and test output too: they can leak paths into stored results.
- Only add public datasets after checking their license, and record the license in `HANDOFF.md`.

## How the code is laid out, and the lines not to blur

The work happens in stages. Each stage hands the next one plain data, so any stage can be swapped or rerun on its own.

| Stage | File | Its job |
| --- | --- | --- |
| Image input | `src/localvision/images.py` | Reads files, folders and URLs safely and checks they are real images. |
| Recognition (OCR) | `src/localvision/ocr.py`, `apple_ocr.swift` | Turns pixels into lines of text with a confidence and a position. Apple Vision on Mac, Tesseract elsewhere. |
| Interpretation | `src/localvision/rules.py` | Turns recognized lines into fields and pass/fail/review decisions. Knows nothing about images. |
| Storage | `src/localvision/pipeline.py` | Saves photos, caches OCR by image content and engine settings, keeps a searchable history. |
| Browser | `src/localvision/web.py`, `static/` | A local web page. It only talks to the stages above; it does no OCR or rule logic itself. |

Keep these promises when you change anything:

- **Every extracted value can be traced back to the photo.** Keep the line indices and boxes that connect a value to where it was read.
- **Reading and interpreting stay separate.** Applying a new profile to an old photo must reuse the stored OCR, not run recognition again.
- **The default stays on the device.** Nothing leaves the computer unless the user explicitly gives a URL or opts in to something new.
- **Doubt goes to review, never to a guess.** When the evidence is ambiguous, mark the result for review and say why.

## How to check your work

Run the tests from the project folder:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Run the benchmark with each engine you have. On a Mac:

```bash
PYTHONPATH=src python3 tools/benchmark.py --backend apple --language en-US --language fr-FR
```

On Linux, or on a Mac with Tesseract installed:

```bash
PYTHONPATH=src python3 tools/benchmark.py --backend tesseract --language fr --language en
```

Try the change the way a user would, through the browser (`PYTHONPATH=src python3 -m localvision serve --open`) or the `localvision` command, not only through tests.

When you report results:

- **Report each engine on its own.** Apple Vision and Tesseract behave differently; never merge their numbers.
- **Say where each mistake came from.** The benchmark sorts wrong answers into three causes: the rules were wrong even on perfect text, the engine misread characters, or the engine read everything correctly but its low confidence sent the photo to review. Use those words.
- **Give the sample size and the uncertainty.** "11/11 on 11 synthetic photos" means the true rate is probably above about 74%, not that it is 100%. The benchmark prints 95% intervals; quote them.
- **Write down failures as carefully as successes,** including what you tried that did not work.

## The three documents

Keep these up to date as part of every change, not afterwards:

- `README.md` is for people using LocalVision. Keep it short, practical, and free of internal detail.
- `AGENTS.md` (this file) explains how to work on the project.
- `HANDOFF.md` is the project's lab notebook: decisions and why they were made, measured results with dates, research, and open questions. Add new results with a date; do not silently overwrite old ones.

Step-by-step guides for common jobs live in `.claude/skills/`. Each one is a plain Markdown file any assistant or person can follow:

- `write-a-profile` — turn a goal and a few sample photos into a tested profile.
- `measure-accuracy` — run the benchmark, explain the results, and record them in `HANDOFF.md`.
