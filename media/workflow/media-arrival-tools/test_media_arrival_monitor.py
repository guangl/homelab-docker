import unittest
from unittest.mock import patch
import media_arrival_monitor as m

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
    @patch.object(m, 'translation_limit', return_value=10)
    def test_daily_budget_reserved_before_remote_call(self, _limit):
        j = {}; saved = []
        for _ in range(10):
            m.reserve_translation(j, '2026-11-03', lambda v: saved.append(v['translation_budget']['2026-11-03']))
        self.assertEqual(saved, list(range(1, 11)))
        with self.assertRaisesRegex(ValueError, 'DAILY_OVERVIEW_TRANSLATION_LIMIT'):
            m.reserve_translation(j, '2026-11-03', lambda v: self.fail('must not save'))
        m.reserve_translation(j, '2026-11-04', lambda v: None)
        self.assertEqual(j['translation_budget']['2026-11-04'], 1)
    def test_empty_never_invents_synopsis(self):
        self.assertEqual(m.overview_action({'Type':'Episode','Overview':None},{})[0],'missing')

    def test_multifile_torrent_resolves_only_matching_episode(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);season=root/'番剧/Test/Season 1';season.mkdir(parents=True)
            (season/'Test S01E02.mkv').write_bytes(b'video')
            (season/'Test S01E01.mkv').write_bytes(b'other')
            torrent={'name':'Test S01E02','save_path':'/entertainments/Media/番剧/Test/Season 1','content_path':'/entertainments/Media/番剧/Test/Season 1/package'}
            self.assertEqual(m.torrent_media_path(torrent,root),'/entertainments/Media/番剧/Test/Season 1/Test S01E02.mkv')
            torrent['name']='Test S01E03'
            self.assertEqual(m.torrent_media_path(torrent,root),torrent['content_path'])
    def test_existing_episode_image_is_preserved(self):
        class NoRequests:
            def api(self,*args):
                raise AssertionError('existing artwork must not be overwritten')
        result=m.repair_missing_episode_images(NoRequests(),[{'Type':'Episode','Path':'/media/番剧/Test.mkv','ImageTags':{'Primary':'existing'}}])
        self.assertEqual(result,{'images_repaired':0,'errors':[]})

    def test_daily_limit_ignores_retired_temporary_policy(self):
        import tempfile,json,datetime,os
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,'STATE',Path(tmp)), patch.dict(os.environ,{'EMBY_TRANSLATION_DAILY_LIMIT':'10000'}):
            p=Path(tmp)/'translation-backfill.json'
            p.write_text(json.dumps({'date':datetime.date.today().isoformat(),'daily_limit':350}))
            self.assertEqual(m.translation_limit(),10000)
            p.write_text(json.dumps({'date':'2000-01-01','daily_limit':350}))
            self.assertEqual(m.translation_limit(),10000)

    def test_metadata_markup_is_one_text_line(self):
        self.assertEqual(m.metadata_translation_text('One<br>two &amp; three\nfour'),'One two & three four')

    def episode(self, **changes):
        item = {'Id': '4710', 'Type': 'Episode', 'SeriesId': '4221', 'ParentIndexNumber': 1,
                'IndexNumber': 25, 'Name': '[Judas] x265 10b',
                'Path': '/media/番剧/咒术回战 [tmdbid=95479]/Season 1/咒术回战 S01E25.mkv'}
        return dict(item, **changes)

    def test_episode_uses_exact_continuous_numbering(self):
        item = self.episode()
        route, expected = m.tmdb_route(item, {'4221': '95479'})
        self.assertEqual(route, 'tv/95479/season/1/episode/25')
        self.assertEqual(dict(expected), {'season_number': 1, 'episode_number': 25})

    @patch.object(m, 'tmdb_metadata')
    def test_mismatch_never_looks_up_or_translates_local_plot(self, fetch):
        for item, series in (
                (self.episode(ParentIndexNumber=2), {'4221': '95479'}),
                (self.episode(IndexNumber=1), {'4221': '95479'}),
                (self.episode(), {'4221': '1'}),
                (self.episode(Path=self.episode()['Path'].replace('Season 1', 'Season 2')), {'4221': '95479'}),
                (self.episode(Path=self.episode()['Path'].replace('S01E25', 'S01E25-E26')), {'4221': '95479'})):
            self.assertEqual(m.tmdb_source(item, series, 'overview'), ('unverified', None))
        fetch.assert_not_called()

    @patch.object(m, 'tmdb_metadata', side_effect=[{'overview': ''}, {'overview': '正しい季節の説明'}])
    def test_uses_verified_synopsis_instead_of_current_plot(self, fetch):
        item = self.episode(Overview='別のシーズン')
        self.assertEqual(m.tmdb_source(item, {'4221': '95479'}, 'overview'),
                         ('translate', '正しい季節の説明'))

    @patch.object(m, 'tmdb_metadata', side_effect=[{'name':'第25集'}, {'name':'第25話'}, {'name':'Episode 25'}])
    def test_numbered_title_retries_without_overwriting(self, fetch):
        item = self.episode(Name='第25集')
        self.assertNotEqual(m.title_action(item)[0], 'keep')
        self.assertEqual(m.tmdb_source(item, {'4221':'95479'}, 'name'), ('missing', None))

    def test_movie_release_tag_is_a_repair_candidate(self):
        item = {'Type': 'Movie', 'Name': 'Encode By H-Enc', 'ProviderIds': {'Tmdb': '810693'},
                'Path': '/media/剧场版/咒术回战0 [tmdbid=810693]/咒术回战0.mkv'}
        self.assertEqual(m.title_action(item)[0], 'translate')
        self.assertEqual(m.tmdb_route(item, {})[0], 'movie/810693')

    @patch.object(m, 'atomic_json')
    def test_locked_field_is_preserved_and_other_lock_is_kept(self, backup):
        emby = object.__new__(m.Emby)
        item = self.episode(ProviderIds={'Tmdb': '999'}, Overview='原简介', LockedFields=['Overview'])
        saved = dict(item, Name='怀玉', LockedFields=['Name', 'Overview', 'SortName'])
        with patch.object(emby, 'metadata_item', side_effect=[dict(item), dict(item), saved]), patch.object(emby, 'api') as post:
            self.assertFalse(emby.update_metadata(item, 'Overview', '新简介'))
            post.assert_not_called()
            self.assertTrue(emby.update_metadata(item, 'Name', '怀玉'))
            self.assertEqual(set(post.call_args.args[1]['LockedFields']), {'Name', 'Overview', 'SortName'})

if __name__=='__main__':unittest.main()
