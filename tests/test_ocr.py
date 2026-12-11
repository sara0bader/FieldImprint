import importlib.resources
import io
import platform
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from localvision.ocr import OCRError, OCRLine, OCRResult, _original_box, _read_tsv, make_backend


class RecognitionResultTests(unittest.TestCase):
    def test_raw_text_is_preserved(self):
        line = OCRLine('10% wool', 0.9)
        result = OCRResult((line,), raw_text='10%  wool\n')
        self.assertEqual(result.text, '10%  wool\n')
        self.assertEqual(OCRResult((line,)).text, '10% wool')

    def test_orientation_boxes_return_to_the_display_coordinates(self):
        rotated = (0.25, 0.20, 0.30, 0.10)
        expected = {
            0: (0.25, 0.20, 0.30, 0.10),
            90: (0.20, 0.45, 0.10, 0.30),
            180: (0.45, 0.70, 0.30, 0.10),
            270: (0.70, 0.25, 0.10, 0.30),
        }
        for angle, box in expected.items():
            with self.subTest(angle=angle):
                for actual, target in zip(_original_box(rotated, angle), box):
                    self.assertAlmostEqual(actual, target)

    def test_tesseract_tsv_combines_line_words_and_retains_geometry(self):
        tsv = io.StringIO(
            'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
            '1\t1\t0\t0\t0\t0\t0\t0\t1000\t500\t-1\t\n'
            '5\t1\t1\t1\t1\t1\t100\t75\t150\t100\t75\t10%\n'
            '5\t1\t1\t1\t1\t2\t300\t50\t150\t100\t97\twool\n'
        )
        line, = _read_tsv(tsv, 0)
        self.assertEqual(line.text, '10% wool')
        self.assertAlmostEqual(line.confidence, (75 * 3 + 97 * 4) / 700)
        for actual, expected in zip(line.box, (0.1, 0.1, 0.35, 0.25)):
            self.assertAlmostEqual(actual, expected)


def _demo_image(name):
    return importlib.resources.files('localvision').joinpath('demo', 'images', name)


class EngineIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if platform.system() == 'Darwin':
            cls.engine = make_backend('apple', ('en-US',))
        else:
            if not shutil.which('tesseract'):
                raise unittest.SkipTest('Local Tesseract is unavailable.')
            try:
                cls.engine = make_backend('tesseract', ('en-US',))
            except OCRError as exc:
                raise unittest.SkipTest(str(exc)) from exc

    def test_native_engine_reads_a_fiber_label(self):
        with importlib.resources.as_file(_demo_image('fiber-label.jpg')) as image:
            result = self.engine.recognize(image)
        self.assertIn('10% WOOL', ' '.join(result.text.upper().split()))
        self.assertIn('90% POLYESTER', ' '.join(result.text.upper().split()))
        self.assertEqual(result.orientation, 0)
        for line in result.lines:
            self.assertGreaterEqual(line.confidence, 0)
            self.assertLessEqual(line.confidence, 1)
            x, y, width, height = line.box
            self.assertGreaterEqual(min(x, y, width, height), 0)
            self.assertLessEqual(max(x + width, y + height), 1.00001)

    def test_native_engine_preserves_the_upright_receipt_orientation(self):
        with importlib.resources.as_file(_demo_image('receipt.jpg')) as image:
            result = self.engine.recognize(image)
        self.assertIn('2025-03-19', ''.join(result.text.split()))
        self.assertIn('17.28', result.text)
        self.assertEqual(result.orientation, 0)
        date = next(line for line in result.lines if '2025-03-19' in ''.join(line.text.split()))
        total = next(line for line in result.lines if '17.28' in line.text)
        self.assertLess(date.box[1], total.box[1])

    def test_native_engine_reads_a_sideways_receipt(self):
        with importlib.resources.as_file(_demo_image('rotated-receipt.jpg')) as image:
            result = self.engine.recognize(image)
        self.assertIn('2025-10-07', result.text)
        self.assertIn('28.62', result.text)
        self.assertEqual(result.orientation, 270)
        date = next(line for line in result.lines if '2025-10-07' in line.text)
        total = next(line for line in result.lines if '28.62' in line.text)
        self.assertGreater(date.box[0], total.box[0])

    def test_invalid_images_raise_a_recognition_error(self):
        with TemporaryDirectory() as folder:
            image = Path(folder) / 'invalid.jpg'
            image.write_bytes(b'Not an image.')
            with self.assertRaises(OCRError) as raised:
                self.engine.recognize(image)
            self.assertNotIn(folder, str(raised.exception))


class AppleHelperCacheTests(unittest.TestCase):
    """Check that the Swift helper is compiled once, using a stand-in compiler on any system."""

    def test_helper_is_compiled_once_and_reused(self):
        import os
        import sys
        from unittest.mock import patch

        from localvision import ocr

        with TemporaryDirectory() as folder:
            root = Path(folder)
            log = root / 'compilations.txt'
            compiler = root / 'swiftc'
            compiler.write_text(
                f'#!{sys.executable}\n'
                'import sys, pathlib\n'
                f'pathlib.Path({str(log)!r}).open("a").write("compiled\\n")\n'
                'out = pathlib.Path(sys.argv[sys.argv.index("-o") + 1])\n'
                'out.write_text("#!/bin/sh\\n")\n'
                'out.chmod(0o755)\n'
            )
            compiler.chmod(0o755)
            with patch.dict(os.environ, {'LOCALVISION_CACHE_DIR': str(root / 'cache')}), \
                    patch.object(ocr.platform, 'system', return_value='Darwin'), \
                    patch.object(ocr.shutil, 'which', return_value=str(compiler)):
                first = ocr.AppleVisionBackend()._binary()
                second = ocr.AppleVisionBackend()._binary()
            self.assertEqual(first, second)
            self.assertEqual(first.parent, root / 'cache')
            self.assertEqual(log.read_text().count('compiled'), 1)
            self.assertEqual([path.name for path in (root / 'cache').iterdir()], [first.name])


class AppleCutoffTests(unittest.TestCase):
    def test_apple_cutoff_sits_between_its_reported_levels(self):
        import struct
        from localvision.ocr import AppleVisionBackend

        lowest, middle = (struct.unpack('f', struct.pack('f', value))[0] for value in (0.3, 0.5))
        self.assertLess(lowest, AppleVisionBackend.default_minimum_confidence)
        self.assertGreaterEqual(middle, AppleVisionBackend.default_minimum_confidence)
