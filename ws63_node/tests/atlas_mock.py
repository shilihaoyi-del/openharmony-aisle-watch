#!/usr/bin/env python3
"""Small local Atlas contract server used by Jetson integration tests."""

import argparse
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from socketserver import ThreadingMixIn
import time


# 1x1 RGB PNG; a real Atlas deployment returns its own JPEG/PNG keyframe.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class MockServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def _reply(self, status, payload, content_type="application/json"):
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        if self.path != "/api/vision/jobs":
            return self._reply(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        jobs = self.server.jobs
        job_id = payload["job_id"]
        if job_id in jobs:
            return self._reply(200, jobs[job_id])
        zone = payload["zone"]
        session = payload["session"]
        event_id = payload["event_id"]
        if self.server.mode == "mismatch":
            zone = "wrong-zone"
        result = {
            "captured_at": time.time(),
            "conclusion": "物品持续占用",
            "image_width": 1,
            "image_height": 1,
            "detections": [{"label": "物品", "confidence": 0.96, "box": [0, 0, 1, 1]}],
            "keyframe_url": "/api/vision/jobs/%s/keyframe" % job_id
        }
        response = {"job_id": job_id, "zone": zone, "session": session, "event_id": event_id,
                    "status": "completed", "result": result}
        jobs[job_id] = response
        self.server.created[job_id] = time.monotonic()
        if self.server.mode == "delayed":
            return self._reply(200, dict(response, status="queued", result=None))
        return self._reply(200, response)

    def do_GET(self):
        prefix = "/api/vision/jobs/"
        if not self.path.startswith(prefix):
            return self._reply(404, {"error": "not found"})
        suffix = self.path[len(prefix):]
        if suffix.endswith("/keyframe"):
            if self.server.mode == "image-fail":
                return self._reply(503, {"error": "image unavailable"})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            self.wfile.write(PNG)
            return
        job = self.server.jobs.get(suffix)
        if job is None:
            return self._reply(404, {"error": "unknown job"})
        if self.server.mode == "invalid-json":
            return self._reply(200, b"not-json", "text/plain")
        if self.server.mode == "delayed" and time.monotonic() - self.server.created[suffix] < 2.0:
            return self._reply(200, dict(job, status="running", result=None))
        return self._reply(200, job)

    def log_message(self, _format, *_args):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--mode", choices=("success", "mismatch", "image-fail", "invalid-json"), default="success")
    args = parser.parse_args()
    with MockServer((args.host, args.port), Handler) as server:
        server.jobs = {}
        server.created = {}
        server.mode = args.mode
        print("http://%s:%d" % (args.host, server.server_port), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()

