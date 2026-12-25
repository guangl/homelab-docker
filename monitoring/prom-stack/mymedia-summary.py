"""Expose only aggregate MyMedia counters to the private Prometheus network."""
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from urllib.request import urlopen

FIELDS = """works files episodes seasons seconds bytes recent offline unavailable
problems duplicates unmatched gaps hdr no_chinese""".split()
BUCKETS = {"pixels": {"4k", "1080p", "720p", "sd", "8k"},
           "codecs": {"h264", "hevc", "av1", "vp9", "mpeg4", "mpeg2video"}}


def metrics(summary):
    lines = []

    def emit(name, value):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(name)
        lines.append(f"mymedia_summary_{name} {value}\n")

    libs = summary["libraries"]
    emit("libraries", len(libs))
    for field in FIELDS:
        emit(field, sum(lib[field] for lib in libs))
    for movie, name in [(True, "movies"), (False, "series")]:
        emit(name, sum(lib["works"] for lib in libs if (lib["kind"] == "movie") == movie))
    for field, allowed in BUCKETS.items():
        counts = Counter()
        for lib in libs:
            for key, value in lib[field].items():
                counts[key if key in allowed else "other"] += value
        for key in sorted(allowed | {"other"}):
            emit(f'{field}{{format="{key}"}}', counts[key])
    for field in ("running", "waiting", "failed"):
        emit("jobs_" + field, summary["background"][field])
    emit("scan_waiting", summary["waiting"])
    emit("scan_failed", summary["failedScans"])
    emit("database_bytes", summary["databaseBytes"])
    for field in ("free", "total"):
        emit("disk_" + field + "_bytes", summary["runtime"]["disk"][field])
    emit("uptime_seconds", summary["runtime"]["uptime"])
    emit("schema", summary["runtime"]["schema"])
    return "".join(lines).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            return self.send_error(404)
        try:
            with urlopen("http://192.168.10.5:8787/manage/summary", timeout=12) as response:
                body = metrics(json.load(response))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return self.send_error(502, "MyMedia summary unavailable")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 9137), Handler).serve_forever()
