import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
import media_arrival_monitor as m
import tmdb_credentials

class MonitorTests(unittest.TestCase):
    def probe(self, codec='h264', size=325984037, duration=1419.99):
        return {'streams':[{'codec_type':'video','codec_name':codec}, {'codec_type':'video','codec_name':'mjpeg','disposition':{'attached_pic':1}}], 'format':{'size':str(size),'duration':str(duration)}}
    def test_chinese_existing(self):
        p=self.probe();p['streams'].append({'codec_type':'subtitle','tags':{'language':'chi'}})
        self.assertEqual(m.subtitle_status(p,[])[0],'skipped')
    def test_unknown_subtitle_not_completed(self):
        self.assertEqual(m.subtitle_status(self.probe(),[])[0],'waiting')
    def test_sidecar_chinese(self):
        self.assertEqual(m.subtitle_status(self.probe(),['zh'])[0],'skipped')
    def test_chinese_overview_preserved(self):
        self.assertEqual(m.overview_action({'Overview':'中文简介'}, {})[0],'keep')
    def test_english_overview_translates(self):
        self.assertEqual(m.overview_action({'Overview':'English synopsis'}, {})[0],'translate')
    def test_cached_requires_matching_provider(self):
        self.assertEqual(m.overview_action({'Type':'Series','ProviderIds':{'Tmdb':'313346'}},{'313346':'中文'})[0],'cached')
        self.assertEqual(m.overview_action({'Type':'Series','ProviderIds':{'Tmdb':'other'}},{'313346':'中文'})[0],'missing')
    def test_japanese_kanji_not_treated_as_chinese(self):
        self.assertEqual(m.overview_action({'Overview':'魔法の世界を守ります'}, {})[0], 'translate')
    def test_daily_usage_is_saved_without_a_limit(self):
        j = {}; saved = []
        for _ in range(105):
            m.reserve_translation(j, '2026-11-03', lambda v: saved.append(v['translation_budget']['2026-11-03']))
        self.assertEqual(saved, list(range(1, 106)))
        m.reserve_translation(j, '2026-11-04', lambda v: None)
        self.assertEqual(j['translation_budget']['2026-11-04'], 1)
    def test_empty_never_invents_synopsis(self):
        self.assertEqual(m.overview_action({'Type':'Episode','Overview':None},{})[0],'missing')

    def test_tmdb_uses_private_v3_key(self):
        with TemporaryDirectory() as directory:
            secret = Path(directory) / 'tmdb'
            secret.write_text('a' * 32 + '\n')
            def requester(url, headers):
                self.assertEqual(parse_qs(urlsplit(url).query), {'language': ['ja'], 'api_key': ['a' * 32]})
                self.assertNotIn('Authorization', headers)
                return {'name': 'test'}

            with patch.object(tmdb_credentials, 'SECRET_FILE', secret):
                self.assertEqual(tmdb_credentials.tmdb_request('tv/1399', 'ja', requester), {'name': 'test'})

    def test_tmdb_read_token_stays_out_of_query(self):
        url, headers = tmdb_credentials.request_parts('tv/1399', 'ja', 'test.payload.signature')
        self.assertEqual(parse_qs(urlsplit(url).query), {'language': ['ja']})
        self.assertEqual(headers['Authorization'], 'Bearer test.payload.signature')

class MetadataRepairTests(unittest.TestCase):
    def test_retry_reuses_journal_after_emby_write_failure(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / 'state'
            state.mkdir()
            journal_path = state / 'journal.json'
            config = {'notificationConfigList': [{'notificationType': 'WEB_HOOK', 'enable': True, 'webHookHeader': ''}]}
            (root / 'config.v2.json').write_text(json.dumps(config))
            (root / 'ani.v2.json').write_text('[]')
            item = {'Id': 'episode', 'Type': 'Episode', 'Name': 'An episode', 'Path': '/media/番剧/a', 'Overview': 'Synopsis'}
            title_key = hashlib.sha256(b'title:An episode').hexdigest()
            journal_path.write_text(json.dumps({'torrents': {}, 'metadata': {}, 'titles': {title_key: '原有标题'}}))
            emby = Mock()
            emby.items.return_value = [item]
            attempts = []
            def translate(text):
                journal = json.loads(journal_path.read_text())
                self.assertEqual(sum(journal['translation_budget'].values()), 1)
                return '中文简介'
            def write(_item, field, text):
                self.assertIn(text, json.loads(journal_path.read_text())['metadata' if field == 'Overview' else 'titles'].values())
                attempts.append((field, text))
                if len(attempts) == 1:
                    raise OSError('offline')
                return True
            emby.update_metadata.side_effect = write
            with patch.object(m, 'STATE', state), patch.object(m, 'ANI', root), \
                    patch.object(m, 'Emby', return_value=emby), patch.object(m, 'torrents', return_value=[]), \
                    patch.object(m, 'translate', side_effect=translate) as translator, patch.object(m, 'publish_status'), \
                    patch('builtins.print'), patch.object(m.time, 'time', return_value=1000) as clock:
                m.run()
                self.assertEqual(json.loads((state / 'last-run.json').read_text())['errors'],
                                 [{'stage': 'metadata', 'id': 'episode', 'error': 'OSError'}])
                clock.return_value = 4599
                m.run()
                self.assertEqual(attempts, [('Overview', '中文简介')])
                clock.return_value = 4600
                m.run()
                self.assertEqual(attempts, [('Overview', '中文简介'), ('Overview', '中文简介'), ('Name', '原有标题')])
                translator.assert_called_once_with('Synopsis')
            summary = json.loads((state / 'last-run.json').read_text())
            self.assertEqual((summary['overview_repaired'], summary['title_repaired'], summary['errors']), (1, 1, []))

    def test_per_pass_limits(self):
        items = [{'Id': str(i), 'Path': '/media/番剧/test', 'Type': 'Episode', 'Name': f'Title {i}', 'Overview': f'Intro {i}'}
                 for i in range(5)]
        emby = Mock()
        repairs = m.MetadataRepair(emby, {'metadata': {}}, Mock(), [])
        with patch.object(m, 'translate', return_value='中文'):
            self.assertEqual(repairs.overviews(items, []), 2)
            self.assertEqual(repairs.titles(items), 3)


if __name__=='__main__':unittest.main()
