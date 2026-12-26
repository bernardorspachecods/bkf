import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

OUT = Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
count = 0


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        global count
        n = int(self.headers.get("content-length", 0))
        body = self.rfile.read(n)
        count += 1
        (OUT / f"{count:02d}{self.path.replace('/', '_')}.json").write_bytes(body)
        self.send_response(400)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"captured"}}')

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
