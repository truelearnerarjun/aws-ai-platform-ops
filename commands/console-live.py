"""Run the AI Ops console on this computer with live data from AWS.

The console normally sits behind CloudFront, which signs every /api/* call to the
private Ops API (a Lambda Function URL with AWS_IAM auth). This does the same job
locally: it serves dashboard/ and signs each /api/* call with your own AWS login.

    python commands/console-live.py                 # profile "sandbox", port 8080
    python commands/console-live.py --profile sandbox --port 8080

Then open http://127.0.0.1:8080. It listens on this computer only.
Needs: Python 3.10+ and boto3 (pip install boto3).
"""
from __future__ import annotations

import argparse
import http.server
import socketserver
import urllib.error
import urllib.request
from pathlib import Path

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

ROOT = Path(__file__).resolve().parent.parent / "dashboard"
# Headers that the signer or the connection manages; never copy them from the browser.
SKIP = {"host", "connection", "content-length", "accept-encoding", "authorization", "cookie", "origin", "referer"}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", default="sandbox")
    ap.add_argument("--region", default="ap-southeast-2")
    ap.add_argument("--function", default="aiops-api")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    api_url = session.client("lambda").get_function_url_config(FunctionName=args.function)["FunctionUrl"].rstrip("/")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(ROOT), **kw)

        def log_message(self, fmt, *a):  # one short line per API call only
            if self.path.startswith("/api"):
                print(f"{self.command} {self.path.split('?')[0]} -> {a[1] if len(a) > 1 else ''}")

        def _proxy(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(length) if length else b""
            headers = {k: v for k, v in self.headers.items() if k.lower() not in SKIP}
            req = AWSRequest(method=self.command, url=api_url + self.path, data=body, headers=headers)
            # Fresh credentials each call, so expiring session tokens keep working.
            SigV4Auth(session.get_credentials().get_frozen_credentials(), "lambda", args.region).add_auth(req)
            out = urllib.request.Request(req.url, data=body or None, method=self.command, headers=dict(req.headers))
            try:
                with urllib.request.urlopen(out, timeout=70) as r:
                    status, rh, data = r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                status, rh, data = e.code, e.headers, e.read()
            self.send_response(status)
            self.send_header("Content-Type", rh.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/api/"):
                return self._proxy()
            return super().do_GET()

        def do_POST(self):
            if self.path.startswith("/api/"):
                return self._proxy()
            self.send_error(405)

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer(("127.0.0.1", args.port), Handler) as srv:
        print(f"AI Ops console, live data: http://127.0.0.1:{args.port}   (Ctrl+C to stop)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
