"""Read bounded image inputs without sending them to an OCR service."""

import base64
import http.client
import ipaddress
import socket
import ssl
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass

MAX_IMAGE_BYTES = 25 * 1024 * 1024
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.gif', '.tif', '.tiff', '.bmp', '.webp', '.heic', '.heif'}


class ImageError(ValueError):
    """An image could not be retrieved or has an unsupported format."""


def image_suffix(data):
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageError('Image must contain data and be at most 25 MB.')
    signatures = {
        b'\x89PNG\r\n\x1a\n': '.png',
        b'\xff\xd8\xff': '.jpg',
        b'GIF87a': '.gif',
        b'GIF89a': '.gif',
        b'II*\x00': '.tif',
        b'MM\x00*': '.tif',
        b'BM': '.bmp',
    }
    for signature, suffix in signatures.items():
        if data.startswith(signature):
            return suffix
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return '.webp'
    if data[4:8] == b'ftyp' and data[8:12] in {b'heic', b'heix', b'mif1', b'msf1', b'hevc'}:
        return '.heic'
    raise ImageError('Use a supported raster image such as PNG, JPEG, TIFF, or HEIC.')


def file_bytes(path):
    with Path(path).open('rb') as image:
        return image.read(MAX_IMAGE_BYTES + 1)


def input_sources(sources):
    for source in sources:
        source = str(source)
        if source.lower().startswith(('http://', 'https://')):
            yield source
            continue
        path = Path(source).expanduser()
        if not path.is_dir():
            yield str(path)
            continue
        children = sorted(p for p in path.rglob('*') if p.suffix.lower() in IMAGE_SUFFIXES and p.is_file())
        if not children:
            yield str(path)
        for child in children:
            yield str(child)


def url_filename(url):
    try:
        return Path(unquote(urlsplit(url).path)).name or 'remote-image'
    except ValueError:
        return 'remote-image'


def _public_destination(url):
    parts = urlsplit(url)
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None:
        raise ImageError('Use a public HTTP(S) image URL without credentials.')
    host = parts.hostname.encode('idna').decode('ascii')
    port = parts.port if parts.port is not None else (443 if parts.scheme == 'https' else 80)
    if not port:
        raise ImageError('Image URLs must use a valid TCP port.')
    addresses = list(dict.fromkeys(entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    if not addresses or any(
        not ipaddress.ip_address(address).is_global or ipaddress.ip_address(address).is_multicast
        for address in addresses
    ):
        raise ImageError('Image URLs must resolve to a public network address.')
    # Keep existing escapes and URL delimiters while encoding pasted Unicode text.
    path = quote(parts.path or '/', safe="/:@!$&'()*+,;=%")
    if parts.query:
        path += '?' + quote(parts.query, safe="/:@!$&'()*+,;=%?[]")
    return parts.scheme, host, port, addresses, path


def _authority(host, port):
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


def _configured_proxy(scheme, host, port):
    if proxy_bypass(_authority(host, port)):
        return None
    proxies = getproxies()
    url = proxies.get(scheme) or proxies.get('all')
    if not url:
        return None
    parts = urlsplit(url if '://' in url else f'http://{url}')
    if parts.scheme != 'http' or not parts.hostname:
        raise ImageError('Image downloads support an HTTP CONNECT proxy.')
    return parts


def _proxy_tunnel(proxy, address, port):
    """Use the configured proxy to reach the already validated address."""
    authority = _authority(address, port)
    headers = [f'CONNECT {authority} HTTP/1.1', f'Host: {authority}']
    if proxy.username is not None:
        credentials = f'{unquote(proxy.username)}:{unquote(proxy.password or "")}'
        token = base64.b64encode(credentials.encode('utf-8')).decode('ascii')
        headers.append(f'Proxy-Authorization: Basic {token}')
    connection = socket.create_connection((proxy.hostname, proxy.port or 80), timeout=10)
    try:
        connection.sendall(('\r\n'.join(headers) + '\r\n\r\n').encode('ascii'))
        with http.client.HTTPResponse(connection, method='CONNECT') as response:
            response.begin()
            if response.status != 200:
                raise OSError(f'Proxy refused the image connection (HTTP {response.status}).')
        return connection
    except BaseException:
        connection.close()
        raise


def _connect(addresses, port, host, context, proxy):
    last_error = None
    for address in addresses[:4]:
        try:
            raw = _proxy_tunnel(proxy, address, port) if proxy else socket.create_connection((address, port), timeout=10)
        except (OSError, http.client.HTTPException) as error:
            last_error = error
            continue
        if context is None:
            return raw
        try:
            return context.wrap_socket(raw, server_hostname=host)
        except OSError as error:
            raw.close()
            last_error = error
    via = ' through the configured proxy' if proxy else ''
    raise ImageError(f'Could not connect to image host {host}{via}.') from last_error


def url_bytes(url):
    """Fetch an explicitly supplied direct URL, checking every redirect address."""
    try:
        for _ in range(5):
            scheme, host, port, addresses, path = _public_destination(url)
            context = ssl.create_default_context() if scheme == 'https' else None
            proxy = _configured_proxy(scheme, host, port)
            connection = http.client.HTTPConnection(host, port, timeout=10)
            try:
                # Connect to the checked IP and keep the original hostname for Host and TLS.
                connection.sock = _connect(addresses, port, host, context, proxy)
                connection.request('GET', path, headers={
                    'Accept': 'image/*', 'User-Agent': 'LocalVision/0.1', 'Connection': 'close',
                })
                with connection.getresponse() as response:
                    if response.status in {301, 302, 303, 307, 308} and response.getheader('Location'):
                        url = urljoin(url, response.getheader('Location'))
                        continue
                    if response.status != 200:
                        raise ImageError(f'Image host returned HTTP {response.status}.')
                    content_length = response.getheader('Content-Length')
                    if content_length and int(content_length) > MAX_IMAGE_BYTES:
                        raise ImageError('Image exceeds the 25 MB limit.')
                    return response.read(MAX_IMAGE_BYTES + 1)
            finally:
                connection.close()
    except ImageError:
        raise
    except (OSError, ValueError, UnicodeError, http.client.HTTPException) as error:
        raise ImageError(f'Could not download image: {error}') from error
    raise ImageError('The image URL redirected too many times.')
