import csv
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from localvision import LocalVision
from localvision.demo_data import DEMO_DIR
from localvision.images import ImageError, _connect, _public_destination, url_bytes
from localvision.ocr import OCRError, OCRLine, OCRResult


class ExampleBackend:
    name = 'example'
    cache_key = 'example/1/en'

    def __init__(self):
        self.calls = 0
        self.failure = None
        self.output = OCRResult(
            (OCRLine('Serial: NX-402817', 0.96, (0.1, 0.2, 0.3, 0.4)),),
            orientation=270,
            raw_text='Serial: NX-402817\nUnit "Straße"\n',
        )

    def recognize(self, image):
        self.calls += 1
        if self.failure:
            raise self.failure
        return self.output


def profile(field, pattern):
    return {'name': field, 'fields': [{'name': field, 'type': 'regex', 'pattern': pattern, 'required': True}]}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.working_dir = self.root / 'localvision'
        self.image = (DEMO_DIR / 'images' / 'serial-match.jpg').read_bytes()
        self.other_image = (DEMO_DIR / 'images' / 'serial-mismatch.jpg').read_bytes()
        self.backend = ExampleBackend()
        self.app = LocalVision(self.working_dir, self.backend)

    def test_same_bytes_reuse_engine_output_with_new_rules_and_filenames(self):
        first = self.app.process_bytes(self.image, 'first.jpg', profile('serial', r'Serial: (\S+)'))
        fresh_app = LocalVision(self.working_dir, self.backend)
        second = fresh_app.process_bytes(self.image, 'renamed.jpg', profile('prefix', r'Serial: ([A-Z]+)'))
        self.assertEqual(self.backend.calls, 1)
        self.assertFalse(first['cached'])
        self.assertTrue(second['cached'])
        self.assertEqual(first['fields'], {'serial': 'NX-402817'})
        self.assertEqual(second['fields'], {'prefix': 'NX'})
        self.assertEqual(first['text'], self.backend.output.raw_text)
        self.assertEqual(second['lines'], first['lines'])
        self.assertEqual(second['lines'][0]['box'], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(second['lines'][0]['confidence'], 0.96)
        self.assertEqual(second['orientation'], 270)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(fresh_app.get_image(first['id']), fresh_app.get_image(second['id']))
        self.assertEqual(fresh_app.get_image(second['id']).read_bytes(), self.image)
        self.assertEqual(fresh_app.get_result(second['id']), second)

    def test_image_changes_engine_changes_and_force_skip_cache(self):
        first = self.app.process_bytes(self.image, 'name.jpg')
        altered = self.app.process_bytes(self.other_image, 'name.jpg')
        forced = self.app.process_bytes(self.image, 'name.jpg', force=True)
        self.backend.cache_key = 'example/1/fr'
        new_language = self.app.process_bytes(self.image, 'name.jpg')
        self.assertEqual(self.backend.calls, 4)
        self.assertFalse(any(result['cached'] for result in (first, altered, forced, new_language)))
        self.assertNotEqual(self.app.get_image(first['id']), self.app.get_image(altered['id']))

    def test_folder_reads_supported_images_and_records_failed_paths(self):
        folder = self.root / 'batch'
        (folder / 'nested').mkdir(parents=True)
        (folder / 'good.JPG').write_bytes(self.image)
        (folder / 'nested' / 'another.jpg').write_bytes(self.other_image)
        (folder / 'nested' / 'not-an-image.jpg').write_text('plain text', encoding='utf-8')
        (folder / 'ignore.txt').write_text('plain text', encoding='utf-8')
        missing = self.root / 'missing.jpg'
        results = {result['filename']: result for result in self.app.process([folder, missing])}
        self.assertEqual(set(results), {'good.JPG', 'another.jpg', 'not-an-image.jpg', 'missing.jpg'})
        self.assertEqual(self.backend.calls, 2)
        self.assertEqual(results['another.jpg']['status'], 'ok')
        self.assertEqual(results['not-an-image.jpg']['status'], 'failed')
        self.assertEqual(results['missing.jpg']['status'], 'failed')
        self.assertIsNone(self.app.get_image(results['missing.jpg']['id']))

    def test_processing_failure_is_visible_and_retryable_but_empty_ocr_is_cached(self):
        self.backend.failure = OCRError('Temporary reader failure.')
        broken = self.app.process_bytes(self.image, 'first.jpg')
        self.backend.failure = None
        self.backend.output = OCRResult(())
        empty = self.app.process_bytes(self.image, 'first.jpg')
        cached = self.app.process_bytes(self.image, 'first.jpg')

        self.assertEqual(broken['status'], 'failed')
        self.assertEqual(broken['error'], 'Temporary reader failure.')
        self.assertEqual(self.app.get_image(broken['id']).read_bytes(), self.image)
        self.assertEqual(empty['status'], 'review')
        self.assertIn('No readable text was detected.', empty['review_reasons'])
        self.assertIsNone(empty['error'])
        self.assertTrue(cached['cached'])
        self.assertEqual(self.backend.calls, 2)


    def test_failure_messages_do_not_reveal_the_workspace_location(self):
        stored = self.app.image_dir / 'abc123.jpg'
        self.backend.failure = OCRError(f"cannot identify image file '{stored}' in {self.app.data_dir}")
        result = self.app.process_bytes(self.image, 'photo.jpg')
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn(str(self.root), result['error'])
        self.assertIn("'abc123.jpg'", result['error'])
        self.assertIn('the LocalVision data folder', result['error'])

    def test_each_engine_has_its_own_review_cutoff_unless_the_profile_sets_one(self):
        rules = {'name': 'Serial', 'fields': [
            {'name': 'serial', 'type': 'regex', 'pattern': r'Serial: (\S+)', 'required': True}]}
        cases = (
            # (engine default, profile setting, line confidence, expected status)
            (None, None, 0.5, 'review'),   # an engine without its own default uses 0.60
            (0.4, None, 0.5, 'ok'),        # Apple Vision's middle level is accepted
            (0.4, None, 0.30000001192092896, 'review'),  # its lowest level is not
            (0.4, 0.6, 0.5, 'review'),     # a profile's own setting wins
        )
        for engine_default, profile_minimum, confidence, expected in cases:
            with self.subTest(engine=engine_default, profile=profile_minimum, confidence=confidence):
                backend = ExampleBackend()
                backend.cache_key = f'example/{engine_default}/{confidence}'
                if engine_default is not None:
                    backend.default_minimum_confidence = engine_default
                backend.output = OCRResult((OCRLine('Serial: NX-402817', confidence),))
                app = LocalVision(self.working_dir, backend)
                config = dict(rules, **({'minimum_confidence': profile_minimum} if profile_minimum else {}))
                result = app.process_bytes(self.image, 'photo.jpg', config)
                self.assertEqual(result['status'], expected)
                self.assertEqual(result['minimum_confidence'], profile_minimum or engine_default or 0.6)
                text_only = app.process_bytes(self.image, 'photo.jpg')
                self.assertEqual(text_only['minimum_confidence'], engine_default or 0.6)
                self.assertEqual(text_only['status'] == 'review', confidence < (engine_default or 0.6))

    def test_parallel_duplicate_uploads_share_one_ocr_result(self):
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = list(threads.map(lambda index: self.app.process_bytes(self.image, f'{index}.jpg'), range(8)))
        self.assertEqual(self.backend.calls, 1)
        self.assertEqual(len({result['id'] for result in results}), 8)
        self.assertEqual(sum(not result['cached'] for result in results), 1)
        self.assertEqual(len(list(self.app.image_dir.iterdir())), 1)

    def test_search_and_export_preserve_raw_ocr_and_protect_csv_cells(self):
        record = self.app.process_bytes(self.image, '=name.jpg', profile('serial', r'Serial: (\S+)'))
        self.app.process_bytes(b'broken', 'broken.jpg')
        query = '"STRASSE"'
        self.assertEqual(self.app.list_results(query=query), [record])
        self.assertEqual(self.app.list_results(query=query, status='failed'), [])
        self.assertEqual(json.loads(self.app.export('json', query=query)), [record])
        rows = list(csv.DictReader(io.StringIO(self.app.export('csv', query=query))))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['filename'], "'=name.jpg")
        self.assertEqual(rows[0]['field_serial'], 'NX-402817')
        self.assertEqual(rows[0]['text'], self.backend.output.raw_text)
        self.assertEqual(json.loads(rows[0]['evidence']), record['evidence'])

    def test_explicit_web_url_goes_through_the_image_loader(self):
        url = 'https://example.com/photo%20one.jpg?size=large'
        with patch('localvision.pipeline.url_bytes', return_value=self.image) as download:
            result = self.app.process(url)[0]
        download.assert_called_once_with(url)
        self.assertEqual(result['filename'], 'photo one.jpg')
        self.assertEqual(result['source'], url)
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(self.app.get_image(result['id']).read_bytes(), self.image)


class ImageRetrievalTests(unittest.TestCase):
    def test_pasted_unicode_url_keeps_existing_url_escapes(self):
        resolved = (None, None, None, None, ('1.1.1.1', 443))
        with patch('localvision.images.socket.getaddrinfo', return_value=[resolved]):
            *_, path = _public_destination('https://images.test/caf%C3%A9-é.jpg?name=miroir é&size=2')
        self.assertEqual(path, '/caf%C3%A9-%C3%A9.jpg?name=miroir%20%C3%A9&size=2')

    def test_proxy_tunnels_to_checked_address_and_tls_verifies_hostname(self):
        connection = Mock()
        connection.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 Connection established\r\n\r\n')
        context = Mock()
        proxy = urlsplit('http://proxy.test:8080')
        with patch('localvision.images.socket.create_connection', return_value=connection) as connect:
            wrapped = _connect(['2606:4700:4700::1111'], 443, 'images.test', context, proxy)
        connect.assert_called_once_with(('proxy.test', 8080), timeout=10)
        connection.sendall.assert_called_once_with(
            b'CONNECT [2606:4700:4700::1111]:443 HTTP/1.1\r\nHost: [2606:4700:4700::1111]:443\r\n\r\n',
        )
        context.wrap_socket.assert_called_once_with(connection, server_hostname='images.test')
        self.assertIs(wrapped, context.wrap_socket.return_value)

    def test_private_image_host_rejected_before_connection(self):
        with patch('localvision.images.socket.create_connection') as connect:
            with self.assertRaisesRegex(ImageError, 'public network address'):
                url_bytes('http://127.0.0.1/image.jpg')
        connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
