import datetime
import json
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import media_arrival_status
import media_repair_gateway


class StatusTests(unittest.TestCase):
    def test_published_snapshot_and_http_fields(self):
        with TemporaryDirectory() as directory:
            state = Path(directory)
            destination = state / 'published'
            destination.mkdir()
            (state / 'last-run.json').write_text(json.dumps({
                'time': '2026-01-02T03:03:00', 'overview_repaired': 2,
                'errors': [{'stage': 'translate', 'error': 'timeout'}],
            }))
            (state / 'journal.json').write_text(json.dumps({
                'metadata': ['a', 'b'], 'titles': ['c'], 'translation_limit': 45,
                'translation_budget': {'2026-01-02': 8},
            }))
            with patch.object(media_arrival_status, 'datetime', wraps=datetime) as clock:
                clock.datetime.fromisoformat.side_effect = datetime.datetime.fromisoformat
                clock.datetime.now.return_value = datetime.datetime(2026, 1, 2, 3, 4)
                with patch.object(media_repair_gateway, 'COLLECT_STATE', destination):
                    media_repair_gateway.publish_status(state)
                http = media_arrival_status.build_status(state, default_budget_limit=100)

            published = destination / 'status.json'
            expected = {
                'state': 'warn', 'state_label': '有告警', 'time': '2026-01-02T03:03:00',
                'age_seconds': 60, 'age_text': '60 秒前', 'stale_after_seconds': 600,
                'last_repaired': 2, 'last_errors': 1, 'error_text': 'translate timeout',
                'repaired_total': 3, 'overview_repaired_total': 2, 'title_repaired_total': 1,
                'budget_today': 8,
            }
            self.assertEqual(json.loads(published.read_text()), expected)
            self.assertEqual(stat.S_IMODE(published.stat().st_mode), 0o640)
            self.assertEqual(http, dict(expected, budget_limit=45))
