"""Bounded HTTP transport for managed local runtimes and their gateway."""

import contextlib
import http.client
import ipaddress
import json
import time
from urllib.parse import urlsplit

from kizuna.runtime.backend import Failure

MAX_REPLY = 16 * 1024 * 1024
UPSTREAM_SECONDS = 600


def normalize_origin(endpoint):
    if not isinstance(endpoint, str) or not endpoint or endpoint != endpoint.strip():
        raise ValueError('invalid runtime endpoint')
    url = urlsplit(endpoint)
    host = '127.0.0.1' if url.hostname == 'localhost' else url.hostname
    port = url.port
    if (url.scheme != 'http' or not host or not local_address(host)
            or url.username is not None or url.password is not None or url.path not in ('', '/')
            or url.query or url.fragment or port == 0):
        raise ValueError('runtime requires a loopback HTTP origin')
    authority = f'[{host}]' if ':' in host else host
    return f'http://{authority}' if port is None else f'http://{authority}:{port}'


def origin_address(endpoint):
    url = urlsplit(normalize_origin(endpoint))
    return url.hostname, url.port or 80


def local_address(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def unique_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    return json.loads(data, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON number')))


def read_bounded(stream, sock, length, limit, seconds):
    if length < 0 or length > limit:
        raise ValueError('body size exceeds limit')
    deadline = time.monotonic() + seconds
    result = bytearray()
    while len(result) < length:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('body deadline exceeded')
        sock.settimeout(remaining)
        chunk = stream.read1(min(65536, length - len(result)))
        if not chunk:
            raise ValueError('truncated body')
        result.extend(chunk)
    return bytes(result)


def content_length(headers, limit):
    values = headers.get_all('Content-Length', [])
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit():
        raise ValueError('one Content-Length is required')
    if headers.get_all('Transfer-Encoding', []):
        raise ValueError('transfer encoding is not supported')
    length = int(values[0])
    if length > limit:
        raise ValueError('body size exceeds limit')
    return length


def remaining_time(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError('upstream deadline exceeded')
    return remaining


@contextlib.contextmanager
def request(endpoint, path, payload=None, *, headers=None, timeout=UPSTREAM_SECONDS):
    host, port = origin_address(endpoint)
    body = None if payload is None else json.dumps(payload, allow_nan=False).encode('utf-8')
    fields = {'Connection': 'close', 'Accept': 'application/json', **(headers or {})}
    if body is not None:
        fields['Content-Type'] = 'application/json'
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    deadline = time.monotonic() + timeout
    try:
        conn.request('GET' if body is None else 'POST', path, body, fields)
        sock = conn.sock
        sock.settimeout(remaining_time(deadline))
        response = conn.getresponse()
        if response.status != 200:
            raise Failure(f'upstream HTTP {response.status} at {path}')
        with response:
            yield response, sock, deadline
    finally:
        conn.close()


def request_json(endpoint, path, payload=None, *, headers=None, timeout=UPSTREAM_SECONDS):
    try:
        with request(endpoint, path, payload, headers=headers, timeout=timeout) as (response, sock, deadline):
            encodings = response.headers.get_all('Transfer-Encoding', [])
            if encodings == ['chunked'] and not response.headers.get_all('Content-Length', []):
                raw = bytearray()
                while True:
                    sock.settimeout(remaining_time(deadline))
                    chunk = response.read1(min(65536, MAX_REPLY + 1 - len(raw)))
                    if not chunk:
                        break
                    raw.extend(chunk)
                    if len(raw) > MAX_REPLY:
                        raise Failure('upstream body too large')
            else:
                length = content_length(response.headers, MAX_REPLY)
                raw = read_bounded(response.fp, sock, length, MAX_REPLY, remaining_time(deadline))
        result = unique_json(raw)
        if not isinstance(result, dict) or 'error' in result:
            raise Failure(f'invalid upstream JSON at {path}')
        return result
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Failure(f'invalid or unavailable upstream at {path}') from exc
