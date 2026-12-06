import io
import os
import sys
from http import HTTPStatus
from urllib.parse import parse_qs, urlencode

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from db import init_db
from wholesale_server import STATIC_DIR, WholesaleHandler


def app(environ, start_response):
    """Standard WSGI entrypoint for Vercel Python Serverless Functions."""
    init_db()

    method = environ.get("REQUEST_METHOD", "GET").upper()
    raw_query = environ.get("QUERY_STRING", "")
    qs = parse_qs(raw_query, keep_blank_values=True)
    if "__path" in qs:
        path = qs.pop("__path")[0]
        query = urlencode(qs, doseq=True)
    else:
        path = environ.get("PATH_INFO", "/")
        query = raw_query
    full_path = f"{path}?{query}" if query else path

    headers = {}
    for key, val in environ.items():
        if key.startswith("HTTP_"):
            hdr_name = key[5:].replace("_", "-").title()
            headers[hdr_name] = val
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    if environ.get("CONTENT_LENGTH"):
        headers["Content-Length"] = environ["CONTENT_LENGTH"]

    try:
        content_len = int(environ.get("CONTENT_LENGTH") or 0)
    except ValueError:
        content_len = 0
    body_bytes = environ["wsgi.input"].read(content_len) if content_len > 0 and "wsgi.input" in environ else b""

    h = WholesaleHandler.__new__(WholesaleHandler)
    h.directory = STATIC_DIR
    h.path = full_path
    h.headers = headers
    h.rfile = io.BytesIO(body_bytes)
    h.wfile = io.BytesIO()

    status_code = [200]
    resp_headers = []

    def send_response(code, message=None):
        status_code[0] = int(code)

    def send_header(k, v):
        resp_headers.append((k, str(v)))

    def end_headers():
        pass

    def send_error(code, message=None):
        status_code[0] = int(code)
        resp_headers.append(("Content-Type", "application/json; charset=utf-8"))
        h.wfile.write(f'{{"error":"{message or "Error"}"}}'.encode("utf-8"))

    h.send_response = send_response
    h.send_header = send_header
    h.end_headers = end_headers
    h.send_error = send_error

    fn = getattr(h, f"do_{method}", None)
    if fn is None:
        start_response("405 Method Not Allowed", [("Content-Type", "application/json")])
        return [b'{"error":"Method not allowed"}']

    fn()

    try:
        phrase = HTTPStatus(status_code[0]).phrase
    except ValueError:
        phrase = "OK"
    start_response(f"{status_code[0]} {phrase}", resp_headers)
    return [h.wfile.getvalue()]
