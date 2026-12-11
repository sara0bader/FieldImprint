import http.client
import json
import tempfile
import threading
import unittest

from localvision import LocalVision
from localvision.ocr import OCRLine, OCRResult
from localvision.web import create_server


class QuietBackend:
    name = 'example'
    cache_key = 'example/web'

    def recognize(self, image):
        return OCRResult((OCRLine('10% wool', 0.99, (0.1, 0.1, 0.2, 0.1)),))


class WebSecurityTests(unittest.TestCase):
    """The workbench must only act on requests made by its own page on this computer."""

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        app = LocalVision(workspace.name, QuietBackend())
        self.server = create_server(app, '127.0.0.1', 0)
        self.port = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            connection.putrequest(method, path, skip_host=True)
            for name, value in {'Host': f'127.0.0.1:{self.port}', **(headers or {})}.items():
                connection.putheader(name, value)
            if body is not None:
                connection.putheader('Content-Length', str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def page_headers(self, origin=None):
        return {
            'Origin': origin or f'http://127.0.0.1:{self.port}',
            'X-LocalVision-Request': '1',
            'Content-Type': 'application/json',
        }

    def test_own_page_can_read_and_write(self):
        status, body = self.request('GET', '/api/config')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['engine'], 'example')
        rules = json.dumps({'name': 'Wool', 'fields': []}).encode()
        status, _ = self.request('POST', '/api/rules/validate', self.page_headers(), rules)
        self.assertEqual(status, 200)

    def test_other_host_names_are_refused(self):
        # A web page could point its own domain at 127.0.0.1 ("DNS rebinding").
        status, _ = self.request('GET', '/api/jobs', {'Host': f'attacker.example:{self.port}'})
        self.assertEqual(status, 403)
        status, _ = self.request('GET', '/', {'Host': ''})
        self.assertEqual(status, 403)

    def test_writes_from_other_pages_are_refused(self):
        body = json.dumps({'batch': 'fibers'}).encode()
        cases = {
            'another website': self.page_headers('https://attacker.example'),
            'missing marker header': {**self.page_headers(), 'X-LocalVision-Request': '0'},
            'no origin': {key: value for key, value in self.page_headers().items() if key != 'Origin'},
        }
        for label, headers in cases.items():
            with self.subTest(label):
                status, _ = self.request('POST', '/api/demo', headers, body)
                self.assertEqual(status, 403)

    def test_upload_size_is_checked_before_reading(self):
        headers = {**self.page_headers(), 'Content-Type': 'application/octet-stream',
                   'Content-Length': str(10 ** 9)}
        status, _ = self.request('POST', '/api/upload?name=big.jpg', headers)
        self.assertEqual(status, 413)


if __name__ == '__main__':
    unittest.main()
