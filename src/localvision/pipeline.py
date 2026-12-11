"""Local OCR, reusable interpretation, and a searchable SQLite history."""

import csv
import hashlib
import io
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from .images import ImageError, file_bytes, image_suffix, input_sources, url_bytes, url_filename
from .ocr import OCRError, OCRLine, OCRResult, make_backend
from .rules import DEFAULT_MINIMUM_CONFIDENCE, Ruleset, interpret


def default_data_dir():
    configured = os.environ.get('LOCALVISION_DATA_DIR')
    if configured:
        return Path(configured).expanduser()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'LocalVision'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'localvision'


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _csv_cell(value):
    if isinstance(value, (dict, list, tuple)):
        value = _json(value)
    if isinstance(value, str) and value.lstrip(' \r\n\t').startswith(('=', '+', '-', '@')):
        return "'" + value
    return value


def _config(config):
    if isinstance(config, Ruleset) or config is None:
        return config
    if isinstance(config, dict):
        return Ruleset.from_dict(config)
    return Ruleset.from_json(config)


class LocalVision:
    """Process images using a local engine and store each scan in one workspace."""

    def __init__(self, data_dir=None, backend='auto', languages=()):
        self.data_dir = Path(data_dir or default_data_dir()).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.image_dir = self.data_dir / 'images'
        self.image_dir.mkdir(exist_ok=True, mode=0o700)
        self.database_path = self.data_dir / 'history.sqlite3'
        self.backend = make_backend(backend, languages) if isinstance(backend, str) else backend
        self.engine_name = self.backend.name
        # Each engine reports confidence on its own scale, so each has its own review cut-off.
        self.minimum_confidence = getattr(self.backend, 'default_minimum_confidence', DEFAULT_MINIMUM_CONFIDENCE)
        self._locks = [Lock() for _ in range(32)]
        os.close(os.open(self.database_path, os.O_CREAT | os.O_RDWR, 0o600))
        with self._database() as connection:
            connection.execute('PRAGMA journal_mode = WAL')
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS ocr_cache (
                    digest TEXT NOT NULL,
                    engine_key TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (digest, engine_key)
                );
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY,
                    image TEXT,
                    status TEXT NOT NULL,
                    search_text TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS scans_status ON scans(status, id);
            ''')

    @contextmanager
    def _database(self):
        connection = sqlite3.connect(self.database_path, timeout=15)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def process(self, sources, config=None, force=False):
        """Scan local paths, folders and/or explicitly supplied HTTP(S) image URLs."""
        if isinstance(sources, (str, os.PathLike)):
            sources = [sources]
        ruleset = _config(config)
        return [self._process_source(source, ruleset, force) for source in input_sources(sources)]

    def _process_source(self, source, ruleset, force):
        remote = source.lower().startswith(('http://', 'https://'))
        filename = url_filename(source) if remote else Path(source).name or source
        try:
            if not remote and not Path(source).is_file():
                if Path(source).is_dir():
                    raise ImageError('The folder contains no supported images.')
                raise ImageError('Image file was not found or is not a regular file.')
            data = url_bytes(source) if remote else file_bytes(source)
        except (OSError, ImageError) as error:
            return self._record_failure(filename, source, ruleset, str(error))
        return self._process_bytes(data, filename, source, ruleset, force)

    def process_bytes(self, data, name, config=None, force=False):
        """Scan an in-memory raster image, for example from an upload."""
        name = Path(str(name).replace('\\', '/')).name or 'image'
        return self._process_bytes(data, name, name, _config(config), force)

    def _process_bytes(self, data, filename, source, ruleset, force):
        image = None
        try:
            suffix = image_suffix(data)
            digest = hashlib.sha256(data).hexdigest()
            with self._locks[int(digest[:2], 16) % len(self._locks)]:
                image = self._save_image(data, digest + suffix)
                ocr, cached = self._recognize(image, digest, force)
        except (OSError, ImageError, OCRError) as error:
            return self._record_failure(filename, source, ruleset, str(error), image)

        result = self._base_result(filename, source, ruleset)
        result.update(text=ocr.text, lines=[asdict(line) for line in ocr.lines],
                      orientation=ocr.orientation, cached=cached, minimum_confidence=self.minimum_confidence)
        if ruleset is not None:
            result.update(interpret(ocr.lines, ruleset, self.minimum_confidence))
        elif any(line.confidence is not None and line.confidence < self.minimum_confidence
                 for line in ocr.lines):
            result['needs_review'] = True
            result['review_reasons'].append('Some text was recognized with low confidence.')
        if ruleset is None and not ocr.text.strip():
            result['needs_review'] = True
            result['review_reasons'].insert(0, 'No readable text was detected.')
        result['status'] = 'review' if result['needs_review'] else 'ok'
        return self._save_result(result, image)

    def _save_image(self, data, name):
        image = self.image_dir / name
        if image.is_file():
            return image
        with NamedTemporaryFile(dir=self.image_dir, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(data)
                temporary.close()
                path.replace(image)
            finally:
                path.unlink(missing_ok=True)
        return image

    def _recognize(self, image, digest, force):
        key = self.backend.cache_key
        with self._database() as connection:
            row = connection.execute('SELECT payload FROM ocr_cache WHERE digest=? AND engine_key=?',
                                     (digest, key)).fetchone()
        if row and not force:
            cached = json.loads(row[0])
            lines = tuple(OCRLine(line['text'], line['confidence'], tuple(line['box']) if line['box'] else None)
                          for line in cached['lines'])
            return OCRResult(lines=lines, orientation=cached['orientation'], raw_text=cached['raw_text']), True

        result = self.backend.recognize(image)
        with self._database() as connection:
            connection.execute('''
                INSERT INTO ocr_cache VALUES (?, ?, ?)
                ON CONFLICT(digest, engine_key) DO UPDATE SET payload=excluded.payload
            ''', (digest, key, _json(asdict(result))))
        return result, False

    def _base_result(self, filename, source, ruleset):
        return {
            'filename': filename, 'source': source, 'profile': ruleset.name if ruleset else 'Text only',
            'engine': self.engine_name, 'created_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'cached': False, 'orientation': 0, 'text': '', 'lines': [], 'fields': {}, 'evidence': {},
            'decisions': [], 'needs_review': False, 'review_reasons': [], 'error': None,
            'minimum_confidence': None, 'confirmed_by': {},
        }

    def _private_paths_removed(self, message):
        """Keep the workspace location out of messages that are stored and exported."""
        for folder, label in ((self.image_dir, ''), (self.data_dir, 'the LocalVision data folder')):
            message = message.replace(str(folder) + os.sep, label and label + os.sep).replace(str(folder), label)
        return message

    def _record_failure(self, filename, source, ruleset, error, image=None):
        error = self._private_paths_removed(error)
        result = self._base_result(filename, source, ruleset)
        result.update(status='failed', error=error, needs_review=True, review_reasons=[error])
        return self._save_result(result, image)

    def _save_result(self, result, image):
        searchable = ('filename', 'source', 'profile', 'engine', 'status', 'text', 'fields',
                      'decisions', 'review_reasons', 'error')
        search_text = '\n'.join(str(result[key]) for key in searchable if result[key] is not None).casefold()
        with self._database() as connection:
            cursor = connection.execute('INSERT INTO scans (image, status, search_text, payload) VALUES (?, ?, ?, ?)',
                                        (image.name if image else None, result['status'], search_text, _json(result)))
            # Use the same JSON-compatible representation as subsequent history and exports.
            return json.loads(_json({'id': cursor.lastrowid, **result}))

    def list_results(self, query='', status=None, limit=200):
        """Search filenames, OCR, fields and decisions, newest first."""
        if status and status not in {'ok', 'review', 'failed'}:
            raise ValueError(f'Unknown scan status: {status}')
        conditions = []
        parameters = []
        if status:
            conditions.append('status = ?')
            parameters.append(status)
        if query and query.strip():
            conditions.append('instr(search_text, ?) > 0')
            parameters.append(query.strip().casefold())
        statement = 'SELECT id, payload FROM scans'
        if conditions:
            statement += ' WHERE ' + ' AND '.join(conditions)
        statement += ' ORDER BY id DESC'
        if limit is not None:
            statement += ' LIMIT ?'
            parameters.append(max(0, int(limit)))
        with self._database() as connection:
            rows = connection.execute(statement, parameters).fetchall()
        return [{'id': row[0], **json.loads(row[1])} for row in rows]

    def get_result(self, scan_id):
        with self._database() as connection:
            row = connection.execute('SELECT payload FROM scans WHERE id = ?', (scan_id,)).fetchone()
        return {'id': int(scan_id), **json.loads(row[0])} if row else None

    def get_image(self, scan_id):
        with self._database() as connection:
            row = connection.execute('SELECT image FROM scans WHERE id = ?', (scan_id,)).fetchone()
        image = self.image_dir / row[0] if row and row[0] else None
        return image if image and image.is_file() else None

    def export(self, format, query='', status=None):
        """Export the entire matching result set, with field columns in CSV."""
        if format not in {'json', 'csv'}:
            raise ValueError('Export format must be json or csv.')
        rows = self.list_results(query=query, status=status, limit=None)
        if format == 'json':
            return json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        columns = ('id', 'filename', 'status', 'profile', 'engine', 'cached', 'created_at', 'source',
                   'orientation', 'text', 'lines', 'evidence', 'decisions', 'review_reasons', 'error')
        fields = sorted({field for row in rows for field in row['fields']})
        with io.StringIO(newline='') as buffer:
            writer = csv.writer(buffer)
            writer.writerow([*columns, *('field_' + field for field in fields)])
            for row in rows:
                writer.writerow([*(_csv_cell(row[column]) for column in columns),
                                 *(_csv_cell(row['fields'].get(field)) for field in fields)])
            return buffer.getvalue()
