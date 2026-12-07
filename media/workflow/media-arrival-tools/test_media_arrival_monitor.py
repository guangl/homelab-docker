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
    def test_daily_usage_is_persisted_before_translation(self):
        journal = {}
        saved = []
        for _ in range(11):
            m.reserve_translation(journal, '2026-11-03', lambda j: saved.append(j['translation_budget']['2026-11-03']))
        self.assertEqual(saved, list(range(1, 12)))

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
    @patch.object(m, 'tmdb_json', return_value={})
    def test_numbered_title_retries_without_overwriting(self, translations, fetch):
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
        with patch.object(emby, 'metadata_item', return_value=item), patch.object(m, 'write_metadata', return_value=True) as post:
            self.assertFalse(emby.update_metadata(item, 'Overview', '新简介'))
            post.assert_not_called()
            self.assertTrue(emby.update_metadata(item, 'Name', '怀玉'))
            post.assert_called_once_with(item, 'Name', '怀玉')

    def test_extras_are_derived_from_path_only(self):
        for stem, expected in [
            ('[Moozzi2] OAD [SP00] Menu (BD 1920x1080 x.264 Flac)', 'OAD 光盘菜单'),
            ('[SP00] Menu - 05', '光盘菜单 05'),
            ('[SP03] 2nd PV - 01 [ Short Ver. ]', '第2弹宣传片 01（短版）'),
            ('[SP04] TV-CM - 01 (Aniplex Official 1080p)', '电视广告 01'),
            ('[SP05] BD & DVD Selling Notice CM', '蓝光与 DVD 发售广告'),
            ('NCOP 02', '无字幕片头曲 02'), ('试播剧 - 秘密档案', '秘密档案')]:
            item = self.episode(Path='/media/番剧/试播剧/Extras/' + stem + '.mkv',
                                ParentIndexNumber=0, SeriesName='试播剧', Name=stem)
            self.assertEqual(m.tmdb_source(item, {}, 'name'), ('direct', expected))
            self.assertIn(expected, m.tmdb_source(item, {}, 'overview')[1])
            self.assertNotEqual(m.title_action(item)[0], 'keep')
            self.assertIsNone(m.disc_extra(dict(item, ParentIndexNumber=1)))
            self.assertIsNone(m.disc_extra(dict(item, Path='/media/番剧/试播剧/Season 1/Menu.mkv')))
        self.assertIsNone(m.disc_extra(dict(item, Path='/media/番剧/试播剧/Extras/Unknown.mkv')))

    def test_publisher_numbering_requires_consistent_file_identity(self):
        item = self.episode(Path='/media/番剧/婚戒物语 [tmdbid=218493]/Season 2/婚戒物语 S02E01.mkv',
                            ParentIndexNumber=2, IndexNumber=1)
        self.assertEqual(m.tmdb_source(item, {'4221':'218493'}, 'name'), ('verified', '第13话'))
        self.assertEqual(m.tmdb_source(dict(item, IndexNumber=2), {'4221':'218493'}, 'name'), ('unverified', None))

    @patch.object(m, 'tmdb_metadata')
    @patch.object(m, 'tmdb_json')
    def test_explicit_numbered_translation(self, translations, fetch):
        fetch.side_effect = [{'name':'第25集'}, {'name':'第25話'}, {'name':'Episode 25'}]
        translations.return_value = {'translations':[{'iso_639_1':'ja','data':{'name':'第25話'}}]}
        self.assertEqual(m.tmdb_source(self.episode(), {'4221':'95479'}, 'name'), ('verified', '第25话'))

    @patch.object(m, 'tmdb_metadata', return_value={'name':'GGO'})
    @patch.object(m, 'translate', side_effect=AssertionError('unexpected translation'))
    def test_verified_acronym_consumes_no_budget_or_repeat_attempt(self, translate, fetch):
        item = self.episode(Name='GGO')
        series = {'Id':'4221','Type':'Series','ProviderIds':{'Tmdb':'95479'}}
        class Emby:
            def metadata_item(self, item_id):
                return item
        journal = {}
        errors = []
        for _ in range(2):
            repairs = m.MetadataRepair(Emby(), journal, lambda j: None, errors, [item,series], [])
            repairs.repair_field('Name','titles','title',3)
        self.assertEqual(errors, [])
        fetch.assert_called_once()
        self.assertNotIn('translation_budget', journal)
        key = journal['verified_titles'][item['Id']]
        self.assertEqual(m.title_action(dict(item, Name='DVD'), key)[0], 'translate')

if __name__=='__main__':unittest.main()
