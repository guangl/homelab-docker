import json
import re
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "monitoring/prom-stack"
exporter = runpy.run_path(str(ROOT / "mymedia-summary.py"))
metrics = exporter["metrics"]


class Monitoring(unittest.TestCase):
    def setUp(self):
        self.summary = dict(
            libraries=[], waiting=0, failedScans=0, databaseBytes=1,
            runtime=dict(disk=dict(free=20, total=30), uptime=9, schema=1),
            background=dict(running=0, failed=3, waiting=4),
            latest=[{"title": "private-title"}],
        )

    def test_empty_and_invalid(self):
        self.assertIn(b"mymedia_summary_movies 0\n", metrics(self.summary))
        self.summary["databaseBytes"] = float("nan")
        with self.assertRaises(ValueError):
            metrics(self.summary)
        del self.summary["libraries"]
        with self.assertRaises(KeyError):
            metrics(self.summary)

    def test_aggregate_and_redact(self):
        for kind in ("movie", "movie", "anime"):
            lib = dict.fromkeys(exporter["FIELDS"], 0)
            lib.update(kind=kind, works=4, name="private-library",
                       pixels={"1080p": 2}, codecs={"private-codec": 2})
            self.summary["libraries"].append(lib)
        body = metrics(self.summary).decode()
        self.assertNotIn("private", body)
        self.assertIn("mymedia_summary_movies 8\n", body)
        self.assertIn("mymedia_summary_series 4\n", body)
        self.assertIn('mymedia_summary_codecs{format="other"} 6\n', body)

    def test_dashboard(self):
        dashboard = json.loads((ROOT / "grafana/dashboards/mymedia.json").read_text())
        queries = [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]
        names = set(re.findall(r'\bmymedia_\w+(?=\{)', ' '.join(queries)))
        summary = {s.split()[0].split("{")[0] for s in metrics(self.summary).decode().splitlines()}
        self.assertEqual(summary, {s for s in names if s.startswith("mymedia_summary_")})
        self.assertEqual(23, len(names - summary))
        self.assertEqual("home-mymedia", dashboard["uid"])


if __name__ == "__main__":
    unittest.main()
