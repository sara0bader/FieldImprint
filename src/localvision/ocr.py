"""Local text recognition engines and the common recognition result."""

from __future__ import annotations

import csv
import hashlib
import importlib.resources
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol

Box = tuple[float, float, float, float]
_TESSERACT_CACHE_REVISION = 1


class OCRError(RuntimeError):
    """The selected recognition engine could not process the image."""


@dataclass(frozen=True)
class OCRLine:
    text: str
    confidence: float | None = None
    # Normalized x, y, width, height in the original image as displayed with EXIF applied.
    box: Box | None = None


@dataclass(frozen=True)
class OCRResult:
    lines: tuple[OCRLine, ...]
    # The clockwise rotation needed to read the image upright, after applying EXIF.
    orientation: int = 0
    raw_text: str | None = None

    @property
    def text(self) -> str:
        if self.raw_text is not None:
            return self.raw_text
        return "\n".join(line.text for line in self.lines)


class OCRBackend(Protocol):
    name: str
    cache_key: str

    def recognize(self, image: Path) -> OCRResult: ...


def make_backend(name: str = "auto", languages: Iterable[str] = ()) -> OCRBackend:
    """Choose an offline engine. Use IETF language tags or engine-native codes."""
    if isinstance(languages, str):
        languages = languages.split(",")
    tags = tuple(dict.fromkeys(tag.strip() for tag in languages if tag.strip()))
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", tag) for tag in tags):
        raise OCRError("Pass languages as individual tags, for example en-US or fr-FR.")
    if name == "auto":
        name = "apple" if platform.system() == "Darwin" else "tesseract"
    if name == "apple":
        return AppleVisionBackend(tags)
    if name == "tesseract":
        return TesseractBackend(tags)
    raise OCRError(f"Unknown OCR engine {name!r}. Choose auto, apple, or tesseract.")


def _run(
    command: list[str], description: str, *, timeout: float,
    input_bytes: bytes | None = None, env: dict[str, str] | None = None,
) -> bytes:
    try:
        completed = subprocess.run(
            command, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, env=env, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OCRError(f"{description} timed out after {timeout:g} seconds.") from exc
    except OSError as exc:
        raise OCRError(f"Could not start {description}: {exc}") from exc
    if completed.returncode:
        reason = completed.stderr.decode("utf-8", errors="replace").strip()
        if not reason:
            reason = completed.stdout.decode("utf-8", errors="replace").strip()
        raise OCRError(f"{description} failed: {reason[-2000:] or completed.returncode}")
    return completed.stdout


_APPLE_TAGS = {
    "ar": "ar-SA", "de": "de-DE", "en": "en-US", "es": "es-ES", "fr": "fr-FR",
    "it": "it-IT", "ja": "ja-JP", "ko": "ko-KR", "nl": "nl-NL", "pt": "pt-BR",
    "ru": "ru-RU", "sv": "sv-SE", "uk": "uk-UA", "zh": "zh-Hans",
    "zh-cn": "zh-Hans", "zh-tw": "zh-Hant",
}


def _apple_language(tag: str) -> str:
    normalized = tag.replace("_", "-").casefold()
    if normalized in _APPLE_TAGS:
        return _APPLE_TAGS[normalized]
    language, *parts = normalized.split("-")
    canonical_parts = [part.title() if len(part) == 4 else part.upper() if len(part) == 2 else part
                       for part in parts]
    return "-".join([language, *canonical_parts])


def _helper_cache_dir() -> Path:
    """Where the compiled Apple Vision helper is kept between launches."""
    configured = os.environ.get("LOCALVISION_CACHE_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "Library" / "Caches" / "LocalVision"


class AppleVisionBackend:
    """Use a bundled Swift helper to run VNRecognizeTextRequest locally."""

    name = "apple"
    # Apple Vision reports only about three confidence levels: 0.3, 0.5 and 1.0. Measured on
    # the owner's Mac (HANDOFF.md, 2026-12-11), reviewing only the lowest level halved needless
    # reviews without accepting a wrong value. 0.4 sits between levels, so float rounding of
    # Apple's 0.3 (stored as 0.30000001) cannot change the outcome.
    default_minimum_confidence = 0.4

    def __init__(self, languages: tuple[str, ...] = ()) -> None:
        if platform.system() != "Darwin":
            raise OCRError("Apple Vision OCR requires macOS. Tesseract is available on other systems.")
        self.languages = tuple(dict.fromkeys(_apple_language(tag) for tag in languages))
        self.source = importlib.resources.files(__package__).joinpath("apple_ocr.swift")
        source_digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.cache_key = json.dumps([self.name, platform.mac_ver()[0], source_digest, self.languages])
        helper = json.dumps([source_digest, platform.mac_ver()[0], platform.machine()])
        self._helper_key = hashlib.sha256(helper.encode("utf-8")).hexdigest()[:20]
        self._lock = threading.Lock()
        self._compiled: Path | None = None

    def _binary(self) -> Path:
        """Compile the Swift helper once and reuse it until the helper or macOS changes."""
        with self._lock:
            if self._compiled is not None:
                return self._compiled
            cached = _helper_cache_dir() / f"apple-ocr-{self._helper_key}"
            if cached.is_file() and os.access(cached, os.X_OK):
                self._compiled = cached
                return cached
            compiler = shutil.which("swiftc")
            if compiler is None:
                raise OCRError("Swift is required for Apple Vision OCR. Install Apple's Xcode Command Line Tools.")
            try:
                cached.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                build_dir = tempfile.TemporaryDirectory(prefix="localvision-apple-", dir=cached.parent)
            except OSError:
                cached = None
                build_dir = tempfile.TemporaryDirectory(prefix="localvision-apple-")
            binary = Path(build_dir.name) / "recognize"
            try:
                with importlib.resources.as_file(self.source) as source_path:
                    _run([compiler, "-O", str(source_path), "-o", str(binary)],
                         "Swift compilation (requires the Xcode Command Line Tools)", timeout=120)
                if cached is not None:
                    # An atomic rename, so a second copy of the app never runs a half-written file.
                    os.replace(binary, cached)
                    build_dir.cleanup()
                    binary = cached
            except BaseException:
                build_dir.cleanup()
                raise
            if cached is None:
                weakref.finalize(self, build_dir.cleanup)
            self._compiled = binary
            return binary

    def recognize(self, image: Path) -> OCRResult:
        output = _run([str(self._binary()), str(image.resolve()), *self.languages],
                      "Apple Vision OCR", timeout=90)
        try:
            result = json.loads(output)
            orientation = result["orientation"]
            coordinates = result["coordinateOrientation"]
            lines = tuple(
                OCRLine(row["text"], row["confidence"], _original_box(tuple(row["box"]), coordinates))
                for row in result["lines"]
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise OCRError("Apple Vision returned unreadable recognition data.") from exc
        return OCRResult(lines, orientation)


_TESSERACT_TAGS = {
    "ar": "ara", "bg": "bul", "cs": "ces", "da": "dan", "de": "deu", "el": "ell",
    "en": "eng", "es": "spa", "fi": "fin", "fr": "fra", "he": "heb", "hi": "hin",
    "hr": "hrv", "hu": "hun", "id": "ind", "it": "ita", "ja": "jpn", "ko": "kor",
    "nl": "nld", "no": "nor", "pl": "pol", "pt": "por", "ro": "ron", "ru": "rus",
    "sk": "slk", "sr": "srp", "sv": "swe", "th": "tha", "tr": "tur", "uk": "ukr",
    "vi": "vie", "zh": "chi_sim", "zh-hans": "chi_sim", "zh-hant": "chi_tra",
    "zh-cn": "chi_sim", "zh-tw": "chi_tra",
}


class TesseractBackend:
    """Call locally installed Tesseract after decoding the photograph with Pillow."""

    name = "tesseract"

    def __init__(self, languages: tuple[str, ...] = ()) -> None:
        command = shutil.which("tesseract")
        if command is None:
            raise OCRError("Tesseract OCR requires the local tesseract executable on your PATH.")
        self.command = command
        try:
            from PIL import Image, ImageOps
        except ImportError as exc:
            raise OCRError("Tesseract OCR also requires Pillow. Install LocalVision with the tesseract extra.") from exc
        self._pillow = (Image, ImageOps)
        self.languages = tuple(dict.fromkeys(_tesseract_language(tag) for tag in languages)) or ("eng",)
        version = _run([self.command, "--version"], "Tesseract version check", timeout=5)
        version_line = version.decode("utf-8", errors="replace").splitlines()[0]
        installed = _run([self.command, "--list-langs"], "Tesseract language check", timeout=5)
        listing = installed.decode("utf-8", errors="replace").splitlines()
        missing = [tag for tag in self.languages if tag not in listing[1:]]
        if missing:
            raise OCRError(f"Install Tesseract language data for {', '.join(missing)}. "
                           f"Installed languages: {', '.join(listing[1:]) or 'none'}.")
        data_directory = re.search(r'"([^"]+)"', listing[0]) if listing else None
        models = []
        if data_directory:
            for tag in self.languages:
                try:
                    stat = (Path(data_directory[1]) / f"{tag}.traineddata").stat()
                except OSError:
                    continue
                models.append((tag, stat.st_size, stat.st_mtime_ns))
        self.cache_key = json.dumps(
            [self.name, _TESSERACT_CACHE_REVISION, version_line, self.languages, models, Image.__version__],
        )
        self._env = os.environ.copy()
        self._env.setdefault("OMP_THREAD_LIMIT", "1")

    def recognize(self, image: Path) -> OCRResult:
        Image, ImageOps = self._pillow
        try:
            with Image.open(image) as source:
                if source.width * source.height > 64_000_000:
                    raise OCRError("The image exceeds the 64 megapixel limit for Tesseract.")
                upright = ImageOps.exif_transpose(source)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            # Pillow names the full file path; keep only the file name.
            reason = str(exc).replace(str(image.resolve()), image.name).replace(str(image), image.name)
            raise OCRError(f"Could not decode image: {reason}") from exc
        if "A" in upright.getbands() or "transparency" in upright.info:
            rgba = upright.convert("RGBA")
            upright = Image.new("RGB", rgba.size, "white")
            upright.paste(rgba, mask=rgba.getchannel("A"))
        elif upright.mode not in ("RGB", "L"):
            upright = upright.convert("RGB")
        upright.info.clear()
        best = self._read(upright)
        if not _upright_is_confident(best):
            turns = {
                90: Image.Transpose.ROTATE_270,
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_90,
            }
            for angle, turn in turns.items():
                candidate = self._read(upright.transpose(turn), angle)
                if _orientation_score(candidate) > _orientation_score(best) + 1.0:
                    best = candidate
        return best

    def _read(self, image, orientation: int = 0) -> OCRResult:
        with tempfile.TemporaryDirectory(prefix="localvision-tesseract-") as temp_dir:
            output = Path(temp_dir) / "text"
            with io.BytesIO() as buffer:
                image.save(buffer, format="PNG")
                input_bytes = buffer.getvalue()
            # Tesseract also accepts filename lists, so only pass a newly encoded raster.
            _run([self.command, "stdin", str(output), "-l", "+".join(self.languages),
                  "--psm", "6", "-c", "tessedit_create_txt=1", "-c", "tessedit_create_tsv=1"],
                 "Tesseract OCR", timeout=45,
                 input_bytes=input_bytes, env=self._env)
            try:
                raw_text = output.with_suffix(".txt").read_bytes().decode("utf-8")
                with output.with_suffix(".tsv").open(encoding="utf-8", newline="") as handle:
                    lines = _read_tsv(handle, orientation)
            except (OSError, ValueError, KeyError) as exc:
                raise OCRError("Tesseract returned unreadable recognition data.") from exc
        return OCRResult(lines, orientation, raw_text)


def _tesseract_language(tag: str) -> str:
    normalized = tag.replace("_", "-").casefold()
    return _TESSERACT_TAGS.get(normalized, _TESSERACT_TAGS.get(normalized.split("-")[0], tag))


def _original_box(box: Box, orientation: int) -> Box:
    """Undo the recognition rotation, retaining the original display's coordinate space."""
    x, y, width, height = box
    if orientation == 90:
        x, y, width, height = y, 1 - x - width, height, width
    elif orientation == 180:
        x, y = 1 - x - width, 1 - y - height
    elif orientation == 270:
        x, y, width, height = 1 - y - height, x, height, width
    left = min(1.0, max(0.0, x))
    top = min(1.0, max(0.0, y))
    right = min(1.0, max(left, x + width))
    bottom = min(1.0, max(top, y + height))
    return left, top, right - left, bottom - top


def _read_tsv(handle, orientation: int) -> tuple[OCRLine, ...]:
    pages = {}
    groups = {}
    reader = csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        page = row["page_num"]
        width, height = int(row["width"]), int(row["height"])
        if row["level"] == "1":
            pages[page] = (width, height)
        if row["level"] == "5" and row["text"].strip():
            group = (page, row["block_num"], row["par_num"], row["line_num"])
            left, top = int(row["left"]), int(row["top"])
            confidence = float(row["conf"])
            word = (row["text"], confidence, left, top, left + width, top + height)
            groups.setdefault(group, []).append(word)
    lines = []
    for group, words in groups.items():
        width, height = pages[group[0]]
        left = min(word[2] for word in words)
        top = min(word[3] for word in words)
        right = max(word[4] for word in words)
        bottom = max(word[5] for word in words)
        box = _original_box((left / width, top / height,
                             (right - left) / width, (bottom - top) / height), orientation)
        known = [(value, len(text)) for text, value, *_ in words if value >= 0]
        confidence = None
        if known:
            confidence = sum(value * count for value, count in known) / sum(count for _, count in known) / 100
        lines.append(OCRLine(" ".join(word[0] for word in words), confidence, box))
    return tuple(lines)


def _orientation_score(result: OCRResult) -> float:
    return sum(len(line.text) * max(0.0, (line.confidence or 0.0) - 0.40) for line in result.lines)


def _upright_is_confident(result: OCRResult) -> bool:
    char_count = sum(len(line.text) for line in result.lines)
    return char_count >= 8 and _orientation_score(result) / char_count >= 0.46
