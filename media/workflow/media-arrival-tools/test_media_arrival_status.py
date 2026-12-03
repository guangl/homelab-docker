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
                'errors': [{'stage': 'translate', 'id': 'e1', 'error': 'timeout'}],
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
                'state': 'warn', 'state_label': '运行中，有异常', 'time': '2026-01-02T03:03:00',
                'age_seconds': 60, 'age_text': '60 秒前', 'stale_after_seconds': 600,
                'last_repaired': 2, 'last_errors': 1, 'error_text': 'translate / e1：timeout',
                'pending_fields': 0, 'pending_items': 0, 'missing_source_fields': 0,
                'review_fields': 0, 'pending_text': '',
                'repaired_total': 3, 'overview_repaired_total': 2, 'title_repaired_total': 1,
                'budget_today': 8,
            }
            self.assertEqual(json.loads(published.read_text()), expected)
            self.assertEqual(stat.S_IMODE(published.stat().st_mode), 0o640)
            self.assertEqual(http, dict(expected, pending_details=[], budget_limit=45))

    def test_data_gaps_are_pending_and_journal_entries_take_precedence(self):
        waiting = {'stage': 'overview', 'id': 'e1', 'error': 'NO_TMDB_METADATA',
                   'name': '第 1 集', 'series': '剧名'}
        review = {'stage': 'title', 'id': 'e1', 'error': 'UNVERIFIED_MATCH'}
        duplicate = dict(waiting, name='旧名')
        with TemporaryDirectory() as directory:
            state = Path(directory)
            last = {'time': datetime.datetime.now().isoformat(), 'errors': []}
            (state / 'last-run.json').write_text(json.dumps(last))
            http = media_arrival_status.build_status(state, default_budget_limit=100)
            self.assertEqual((http['state'], http['state_label']), ('ok', '正常'))
            self.assertEqual(http['budget_limit'], 100)
            (state / 'journal.json').write_text(json.dumps({'metadata_pending': {'overview:e1': waiting}}))
            last['errors'] = [duplicate, review]
            (state / 'last-run.json').write_text(json.dumps(last))
            http = media_arrival_status.build_status(state, default_budget_limit=100)
            self.assertEqual((http['state'], http['state_label']), ('ok', '运行正常，有待办'))
            self.assertEqual((http['last_errors'], http['error_text']), (0, ''))
            self.assertEqual(http['pending_details'], [waiting, review])
            self.assertEqual((http['pending_fields'], http['pending_items']), (2, 1))
            self.assertEqual((http['missing_source_fields'], http['review_fields']), (1, 1))
            self.assertEqual(http['pending_text'], '剧名 · 第 1 集（简介：上游资料待补）; 条目 e1（标题：需确认匹配）')

            last['errors'].append({'stage': 'notify', 'id': 'n2', 'error': 'TimeoutError'})
            (state / 'last-run.json').write_text(json.dumps(last))
            destination = state / 'published'
            destination.mkdir()
            with patch.object(media_repair_gateway, 'COLLECT_STATE', destination):
                media_repair_gateway.publish_status(state)
            public = json.loads((destination / 'status.json').read_text())
            self.assertEqual((public['state'], public['state_label']), ('warn', '运行中，有异常'))
            self.assertEqual((public['last_errors'], public['error_text']), (1, 'notify / n2：TimeoutError'))
            self.assertEqual(public['pending_text'], http['pending_text'])
            self.assertNotIn('pending_details', public)
            self.assertNotIn('budget_limit', public)
