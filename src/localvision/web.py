"""Serve the local image workbench using Python's standard library."""

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import AF_INET6
from urllib.parse import parse_qs, urlsplit
import json
import mimetypes
import os
import shutil
import sys
import threading
import webbrowser

from . import demo_data
from .images import MAX_IMAGE_BYTES
from .rules import Ruleset


STATIC = Path(__file__).with_name("static")
STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_JSON = 128 * 1024
IMAGE_SUFFIXES = {
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}


class RequestError(ValueError):
    def __init__(self, message, status=HTTPStatus.BAD_REQUEST):
        super().__init__(message)
        self.status = status


def _filename(value):
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(character for character in name if character.isprintable())
    if name in {"", ".", ".."}:
        raise RequestError("The uploaded photo needs a filename.")
    if len(name.encode("utf-8")) > 240:
        raise RequestError("The photo filename is too long.")
    return name


def _image_type(path):
    suffix = path.suffix.casefold()
    return IMAGE_SUFFIXES.get(suffix, "application/octet-stream")


def create_server(app, host, port):
    """Build a server around a LocalVision instance."""
    download_value = os.environ.get("LOCALVISION_DOWNLOAD")
    download_path = Path(download_value).expanduser() if download_value else None
    if download_path is not None and download_path.suffix.casefold() != ".zip":
        raise ValueError("LOCALVISION_DOWNLOAD must name a zip file.")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            pass

        def do_GET(self):
            self.dispatch("GET")

        def do_HEAD(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def dispatch(self, method):
            try:
                self._validate_host()
                route = urlsplit(self.path)
                params = parse_qs(route.query, max_num_fields=12)
                if method == "GET":
                    self._get(route.path, params)
                else:
                    self._validate_write_origin()
                    self._post(route.path, params)
            except RequestError as error:
                self._json({"error": str(error)}, error.status)
            except ValueError as error:
                self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except OSError as error:
                print(f"LocalVision web request failed: {error}", file=sys.stderr)
                self._json({"error": "The workspace could not complete this request."}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def _validate_host(self):
            request_host = self.headers.get("Host", "")
            try:
                parsed = urlsplit(f"//{request_host}")
                if not parsed.hostname or parsed.username or parsed.path:
                    raise ValueError
            except ValueError as error:
                raise RequestError("Invalid request host.", HTTPStatus.FORBIDDEN) from error
            if host in LOOPBACK and parsed.hostname.casefold() not in LOOPBACK:
                raise RequestError("This workspace accepts requests from its own computer.", HTTPStatus.FORBIDDEN)

        def _validate_write_origin(self):
            origin = self.headers.get("Origin", "")
            allowed_hosts = {self.headers.get("Host", "").casefold()}
            if host not in LOOPBACK and self.headers.get("X-Forwarded-Host"):
                allowed_hosts.add(self.headers["X-Forwarded-Host"].casefold())
            parsed = urlsplit(origin)
            if (
                self.headers.get("X-LocalVision-Request") != "1"
                or parsed.scheme not in {"http", "https"}
                or parsed.netloc.casefold() not in allowed_hosts
            ):
                raise RequestError("Open this workspace directly to add photos.", HTTPStatus.FORBIDDEN)

        def _headers(self, status, content_type, length, attachment=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
            )
            if attachment:
                self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
            self.end_headers()

        def _bytes(self, body, content_type, status=HTTPStatus.OK, attachment=None):
            self._headers(status, content_type, len(body), attachment)
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, value, status=HTTPStatus.OK):
            return self._bytes(
                json.dumps(value, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
                status,
            )

        def _file(self, file, content_type, attachment=None):
            if file is None:
                raise RequestError("File was not found.", HTTPStatus.NOT_FOUND)
            try:
                handle = file.open("rb")
            except (FileNotFoundError, IsADirectoryError) as error:
                raise RequestError("File was not found.", HTTPStatus.NOT_FOUND) from error
            with handle:
                self._headers(HTTPStatus.OK, content_type, os.fstat(handle.fileno()).st_size, attachment)
                if self.command != "HEAD":
                    shutil.copyfileobj(handle, self.wfile)

        def _body(self, limit):
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError as error:
                raise RequestError("The request has no valid content length.", HTTPStatus.LENGTH_REQUIRED) from error
            if size < 0 or self.headers.get("Transfer-Encoding"):
                raise RequestError("The request has no valid content length.")
            if size > limit:
                raise RequestError("The upload exceeds the size limit.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            self.connection.settimeout(30)
            try:
                body = self.rfile.read(size)
            except TimeoutError as error:
                raise RequestError("The upload timed out.", HTTPStatus.REQUEST_TIMEOUT) from error
            if len(body) != size:
                raise RequestError("The upload ended before the entire file arrived.")
            return body

        def _json_body(self):
            try:
                value = json.loads(self._body(MAX_JSON))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise RequestError("The request is not valid JSON.") from error
            if not isinstance(value, dict):
                raise RequestError("The request must be a JSON object.")
            return value

        @staticmethod
        def _first(params, name, default=None):
            return params.get(name, [default])[0]

        def _filters(self, params):
            status = self._first(params, "status")
            if status not in {None, "ok", "review", "failed"}:
                raise RequestError("Unknown result status.")
            return self._first(params, "q", "").strip()[:500], status

        def _get(self, path, params):
            if path in STATIC_ROUTES:
                filename, content_type = STATIC_ROUTES[path]
                return self._file(STATIC / filename, content_type)
            if path == "/api/config":
                return self._json({
                    "engine": app.engine_name,
                    "profiles": demo_data.list_profiles(),
                    "demos": demo_data.demo_batches(),
                    "upload_limit": MAX_IMAGE_BYTES,
                    "cloud_preview": download_path is not None,
                    "download_url": "/download/localvision.zip" if download_path and download_path.is_file() else None,
                })
            if path == "/download/localvision.zip":
                return self._file(download_path, "application/zip", "localvision.zip")
            if path.startswith("/api/profiles/"):
                try:
                    return self._json({"config": demo_data.load_profile(path.split("/")[-1])})
                except (KeyError, ValueError, FileNotFoundError) as error:
                    raise RequestError("Ruleset was not found.", HTTPStatus.NOT_FOUND) from error
            if path == "/api/jobs":
                query, status = self._filters(params)
                results = app.list_results(query=query, status=status)
                return self._json({"results": [
                    {key: result[key] for key in ("id", "filename", "status")}
                    for result in results
                ]})
            if path.startswith("/api/jobs/"):
                parts = path.split("/")
                if len(parts) not in {4, 5} or not parts[3].isascii() or not parts[3].isdigit() or len(parts[3]) > 18:
                    raise RequestError("Photo result was not found.", HTTPStatus.NOT_FOUND)
                result_id = int(parts[3])
                if len(parts) == 5 and parts[4] == "image":
                    image = app.get_image(result_id)
                    return self._file(image, _image_type(image) if image else "application/octet-stream")
                if len(parts) != 4:
                    raise RequestError("Photo result was not found.", HTTPStatus.NOT_FOUND)
                result = app.get_result(result_id)
                if result is None:
                    raise RequestError("Photo result was not found.", HTTPStatus.NOT_FOUND)
                return self._json(result)
            if path.startswith("/api/demo-images/"):
                batch = path.split("/")[-1]
                try:
                    image, _config = next(iter(demo_data.demo_inputs(batch)))
                except (KeyError, ValueError, StopIteration) as error:
                    raise RequestError("Example photo was not found.", HTTPStatus.NOT_FOUND) from error
                return self._file(image, _image_type(image))
            if path == "/api/export":
                form = self._first(params, "format")
                if form not in {"csv", "json"}:
                    raise RequestError("Choose CSV or JSON for export.")
                query, status = self._filters(params)
                content_type = f"{mimetypes.types_map.get(f'.{form}', 'application/json')}; charset=utf-8"
                return self._bytes(
                    app.export(form, query=query, status=status).encode("utf-8"),
                    content_type,
                    attachment=f"localvision.{form}",
                )
            raise RequestError("This page was not found.", HTTPStatus.NOT_FOUND)

        def _post(self, path, params):
            if path == "/api/rules/validate":
                config = self._json_body()
                Ruleset.from_dict(config)
                return self._json({"name": config.get("name", "Custom rules")})
            if path == "/api/upload":
                if self.headers.get("Content-Type") != "application/octet-stream":
                    raise RequestError("Select an image file to upload.", HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                name = _filename(self._first(params, "name", ""))
                profile = self._first(params, "profile")
                try:
                    rules_length = int(self.headers.get("X-LocalVision-Rules-Length", "0"))
                except ValueError as error:
                    raise RequestError("The custom rules length is invalid.") from error
                if not 0 <= rules_length <= MAX_JSON:
                    raise RequestError("The custom rules exceed the size limit.")
                body = self._body(MAX_IMAGE_BYTES + rules_length)
                if rules_length:
                    try:
                        config = json.loads(body[:rules_length])
                    except (UnicodeDecodeError, json.JSONDecodeError) as error:
                        raise RequestError("The custom rules are not valid JSON.") from error
                    Ruleset.from_dict(config)
                else:
                    config = self._load_profile(profile)
                return self._json(app.process_bytes(body[rules_length:], name, config=config))
            if path == "/api/url":
                body = self._json_body()
                url = body.get("url")
                if not isinstance(url, str) or urlsplit(url).scheme not in {"http", "https"}:
                    raise RequestError("Enter an HTTP or HTTPS image URL.")
                config = body.get("config")
                if config is not None:
                    Ruleset.from_dict(config)
                else:
                    config = self._load_profile(body.get("profile"))
                return self._json(app.process([url], config=config)[0])
            if path == "/api/demo":
                batch = self._json_body().get("batch", "all")
                if not isinstance(batch, str) or batch not in {"all", *(entry["id"] for entry in demo_data.demo_batches())}:
                    raise RequestError("Example batch was not found.", HTTPStatus.NOT_FOUND)
                results = [
                    app.process_bytes(image.read_bytes(), image.name, config=config)
                    for image, config in demo_data.demo_inputs(batch)
                ]
                return self._json({"results": results})
            raise RequestError("This action was not found.", HTTPStatus.NOT_FOUND)

        @staticmethod
        def _load_profile(profile):
            if profile in (None, "", "ocr"):
                return None
            if not isinstance(profile, str):
                raise RequestError("Choose a ruleset.")
            try:
                return demo_data.load_profile(profile)
            except (KeyError, ValueError, FileNotFoundError) as error:
                raise RequestError("Ruleset was not found.", HTTPStatus.NOT_FOUND) from error

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    if ":" in host:
        Server.address_family = AF_INET6
    return Server((host, port), Handler)


def serve(app, host="127.0.0.1", port=3000, *, open_browser=False):
    """Start the workbench, optionally opening the local browser."""
    with create_server(app, host, port) as server:
        display_host = "127.0.0.1" if host in {"", "0.0.0.0", "::"} else host
        if ":" in display_host:
            display_host = f"[{display_host}]"
        url = f"http://{display_host}:{server.server_port}"
        print(f"LocalVision workbench at {url}", flush=True)
        if open_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
