"""NAS post-arrival observer + Emby metadata repair. Never modifies media.
Runs every two minutes under cron. Subtitle, overview and episode-title processing only.
Subtitle waiting means missing acquisition automation, not successful translation.
"""
import datetime
import base64
from functools import lru_cache
import html
import fcntl
import hashlib
import http.cookiejar
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from media_notifications import Outbox, atomic_json, http_sender
from media_repair_gateway import publish_status, translate as translate_with_gateway, write_metadata
from tmdb_credentials import tmdb_request

RUNTIME = Path('/volume1/docker/homelab/media/workflow')
STATE = RUNTIME / 'media-arrival-state'
ANI = Path('/volume1/docker/homelab/media/ani-rss')
EMBY_CONFIG = Path('/volume1/docker/homelab/media/emby/config')
ENV_FILE = Path('/volume1/docker/homelab/.env')
DOCKER = '/usr/local/bin/docker'
FIELDS = 'Path,Overview,ProviderIds,Genres,People,Studios,Tags,ProductionLocations,OriginalTitle,SortName,PremiereDate,DateCreated,Taglines,IndexNumber,ParentIndexNumber,SeriesId'
PLACEHOLDER = re.compile(r'^(?:第\s*\d+\s*[集话話]|Episode\s+\d+)$', re.I)
FILENAME_TITLE = re.compile(r'\bS\d+E\d+\b|\b(?:Encode By|x26[45]|HEVC|BDRip|WEB-DL)\b|\[Judas\]', re.I)
EPISODE_FILE = re.compile(r'(?:^|[ ._-])S(\d+)E(\d+)(?![\dEe]|[- ]E\d|[- ]\d)', re.I)
TMDB_TAG = re.compile(r'\[tmdbid[=-](\d+)\]', re.I)
METADATA_REVISION = 7
EMBY_TIMEZONE = datetime.timezone(datetime.timedelta(hours=8))
# TMDB alternate orders verified against Emby seasons. TMDB's primary order
# places the regular episodes of these shows in one continuous season.
TMDB_EPISODE_GROUPS = {
    ('65942', 3): ('641eb9d6b234b9007ac67063', '66dd35d453c9df90e93ab57a'),  # Re:Zero
    ('65931', 2): ('678555f92256023dfd4e7562', '678556344bfd7ef55dbb38ff'),  # Bungo Stray Dogs
    ('237150', 3): ('670695e6dc54f29d0eab765e', '6abb63520b566fe2f2f0399d'),  # Appraisal Skill
    ('229443', 2): ('69c1e53f131231c72b4ffc4c', '69c36ba8ec3eb1b685665564'),  # 'Tis Time for "Torture," Princess
    ('203737', 3): ('6685b6f6feec89abe3026faa', '695a8c44e0c17acb4ed79131'),  # Oshi no Ko
}


def anime_path(item):
    return (item.get('Path') or '').startswith(('/media/番剧/', '/media/剧场版/'))



def chinese(text):
    # Kanji alone is not proof of Chinese; Japanese kana requires translation.
    return bool(text) and any('一' <= char <= '鿿' for char in text) and not any(
        '぀' <= char <= 'ヿ' for char in text)


def placeholder(title):
    return bool(title) and PLACEHOLDER.match(title.strip()) is not None


def reserve_translation(journal, day, save):
    """Record first so a failed request is included in today's usage."""
    budget = journal.setdefault('translation_budget', {})
    used = int(budget.get(day, 0))
    budget[day] = used + 1
    save(journal)


def overview_action(item, cached):
    text = item.get('Overview')
    if chinese(text):
        return 'keep', text
    if text:
        return 'translate', text
    tmdb = item.get('ProviderIds', {}).get('Tmdb')
    if item.get('Type') == 'Series' and tmdb and cached.get(tmdb):
        return 'cached', cached[tmdb]
    return 'missing', None


# Only classify a narrowly identified bonus asset in a dedicated extras directory.
DISC_LABEL = re.compile(
    r'(?:^|\]\s*|\s+-\s+)(?P<oad>OAD\s+(?:\[SP\d+\]\s*)?)?'
    r'(?P<kind>Menu|(?:\d+(?:st|nd|rd|th)\s+)?PV|TV[- ]CM|'
    r'BD\s*&\s*DVD Selling Notice CM|NCOP|NCED)'
    r'(?:\s*[- ]\s*(?P<number>\d+))?(?:\s*\[\s*(?P<short>Short Ver\.?)\s*\])?$',
    re.I)
DISC_NAMES = {'menu': '光盘菜单', 'tv-cm': '电视广告', 'tv cm': '电视广告',
              'bd & dvd selling notice cm': '蓝光与 DVD 发售广告',
              'ncop': '无字幕片头曲', 'nced': '无字幕片尾曲'}


def disc_extra(item):
    path = PurePosixPath(item.get('Path') or '')
    series = item.get('SeriesName')
    if (item.get('Type') != 'Episode' or not anime_path(item) or not series
            or path.parent.name.casefold() not in ('extras', '特典', '映像特典')
            or item.get('ParentIndexNumber') not in (None, 0)):
        return None
    stem = re.sub(r'\s*\([^()]*?(?:\d{3,4}[px]|x\.26[45]|flac|BDRip)[^()]*\)$',
                  '', path.stem, flags=re.I).strip()
    match = DISC_LABEL.search(stem)
    if match:
        kind = match['kind'].lower()
        if kind.endswith('pv'):
            order = re.match(r'\d+', kind)
            name = ('第' + order[0] + '弹' if order else '') + '宣传片'
        else:
            name = DISC_NAMES[' '.join(kind.split())]
        if match['oad']:
            name = 'OAD ' + name
        if match['number']:
            name += ' ' + match['number']
        if match['short']:
            name += '（短版）'
        return name, f'《{series}》的{name}影像。'
    # Preserve a named Chinese bonus feature when the filename identifies its series.
    if stem.startswith(series) and ' - ' in stem:
        label = stem.rsplit(' - ', 1)[1]
        if chinese(label) and re.fullmatch(r'[一-鿿]{2,32}', label):
            return label, f'《{series}》收录的特典《{label}》。'
    return None


def verified_title_key(item, name):
    return [item.get('Path'), item.get('SeriesId'), item.get('ProviderIds') or {},
            item.get('ParentIndexNumber'), item.get('IndexNumber'), name]


def title_action(item, verified=None):
    name = (item.get('Name') or '').strip()
    if item.get('Type') not in ('Episode', 'Movie'):
        return 'keep', name
    if verified is not None and verified == verified_title_key(item, name):
        return 'keep', name
    if name == PurePosixPath(item.get('Path') or '').stem and disc_extra(item):
        return 'translate', name
    if chinese(name) and not FILENAME_TITLE.search(name) and not placeholder(name):
        return 'keep', name
    return 'translate', name


def refresh_metadata_pending(journal, items):
    """Reconcile recorded gaps independently of source retries and write limits."""
    pending = journal.setdefault('metadata_pending', {})
    retries = journal.setdefault('metadata_retry_v2', {})
    title_rechecks = journal.setdefault('metadata_title_rechecks', {})
    current = {item['Id']: item for item in items}
    for key, entry in list(pending.items()):
        item_id = entry.get('id')
        item = current.get(item_id)
        if item and anime_path(item):
            stage = entry.get('stage')
            if stage == 'overview' and not chinese(item.get('Overview')):
                continue
            if stage == 'title':
                if title_action(item, journal.get('verified_titles', {}).get(item_id))[0] != 'keep':
                    continue
                title_rechecks.pop(item_id, None)
            if stage not in ('overview', 'title'):
                continue
        pending.pop(key)
        retries.pop(key, None)
    return pending


def grouped_tmdb_episode(item, tmdb, season, episode, group_id, subgroup_id):
    stamp = item.get('PremiereDate') or ''
    # Emby serializes .NET timestamps with up to seven fractional digits.
    try:
        premiered = datetime.datetime.fromisoformat(re.sub(r'\.\d+', '', stamp).replace('Z', '+00:00'))
    except ValueError:
        return None
    if premiered.tzinfo is not None:
        premiered = premiered.astimezone(EMBY_TIMEZONE)
    air_date = premiered.date().isoformat()
    group = tmdb_json(f'tv/episode_group/{group_id}', 'en')
    if group.get('id') != group_id:
        return None
    matches = [
        row for subgroup in group.get('groups', [])
        if subgroup.get('id') == subgroup_id and subgroup.get('order') == season
        for row in subgroup.get('episodes', [])
        if row.get('order') == episode - 1
    ]
    if len(matches) != 1:
        return None
    match = matches[0]
    target_season = match.get('season_number')
    target_episode = match.get('episode_number')
    episode_id = match.get('id')
    if (match.get('show_id') != int(tmdb) or match.get('air_date') != air_date
            or not all(type(number) is int and number > 0
                       for number in (target_season, target_episode, episode_id))):
        return None
    emby_tmdb = (item.get('ProviderIds') or {}).get('Tmdb')
    if emby_tmdb and str(emby_tmdb) != str(episode_id):
        return None
    route = f'tv/{tmdb}/season/{target_season}/episode/{target_episode}'
    expected = {'season_number': target_season, 'episode_number': target_episode,
                'id': episode_id, 'air_date': air_date}
    return route, tuple(expected.items())


def tmdb_route(item, series_tmdb):
    path = PurePosixPath(item.get('Path') or '')
    item_type = item.get('Type')
    if item_type == 'Movie':
        tmdb = str((item.get('ProviderIds') or {}).get('Tmdb') or '')
        route = f'movie/{tmdb}'
        expected = {'id': int(tmdb)} if tmdb.isdecimal() else {}
    elif item_type == 'Episode':
        tmdb = str(series_tmdb.get(item.get('SeriesId')) or '')
        matches = EPISODE_FILE.findall(path.stem)
        if len(matches) != 1:
            return None
        season, episode = map(int, matches[0])
        season_dir = re.fullmatch(r'Season[ _]+(\d+)', path.parent.name, re.I)
        if (season, episode) != (item.get('ParentIndexNumber'), item.get('IndexNumber')):
            return None
        if season_dir and int(season_dir[1]) != season:
            return None
        route = f'tv/{tmdb}/season/{season}/episode/{episode}'
        expected = {'season_number': season, 'episode_number': episode}
    else:
        return None
    if not tmdb.isdecimal() or any(tag != tmdb for tag in TMDB_TAG.findall(str(path.parent))):
        return None
    if item_type == 'Episode':
        group = TMDB_EPISODE_GROUPS.get((tmdb, season))
        if group:
            return grouped_tmdb_episode(item, tmdb, season, episode, *group)
    # Verified TMDB episode-group crosswalk, not a generic season offset.
    # tv/episode_group/6784fcdf2256023dfd4e696a: Season 2 order 0..11.
    if item_type == 'Episode' and tmdb == '223564' and season == 2:
        ids = (5894724, 5894725, 5894726, 5894727, 5894729, 5894730,
               5894731, 5894732, 5894733, 5894734, 5894735, 5894736)
        if not 1 <= episode <= len(ids):
            return None
        route = f'tv/223564/season/1/episode/{episode + 12}'
        expected = {'season_number': 1, 'episode_number': episode + 12,
                    'id': ids[episode - 1]}
    return route, tuple(expected.items())


@lru_cache(maxsize=128)
def tmdb_json(route, language):
    try:
        data = tmdb_request(route, language, request_json)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise
    return data if isinstance(data, dict) else {}


def tmdb_metadata(route, expected, language):
    data = tmdb_json(route, language)
    if any(data.get(key) != value for key, value in expected):
        return {}
    return data


def tmdb_source(item, series_tmdb, field):
    extra = disc_extra(item)
    if extra:
        return 'direct', extra[1 if field == 'overview' else 0]
    route = tmdb_route(item, series_tmdb)
    if route is None:
        return 'unverified', None
    # The publisher numbers Wedding Rings II continuously, from 13 to 25.
    # https://talesofweddingrings-anime.jp/story/episode25/
    if (field == 'name' and series_tmdb.get(item.get('SeriesId')) == '218493'
            and item.get('ParentIndexNumber') == 2 and 1 <= item['IndexNumber'] <= 13):
        return 'verified', f"第{item['IndexNumber'] + 12}话"
    zh = (tmdb_metadata(*route, 'zh-CN').get(field) or '').strip()
    is_title = field in ('name', 'title')
    if chinese(zh) and (not is_title or not (placeholder(zh) or FILENAME_TITLE.search(zh))):
        return 'direct', zh
    if is_title and re.fullmatch(r'[A-Z]{2,8}', zh):
        return 'verified', zh
    original = (tmdb_metadata(*route, 'ja').get(field) or '').strip()
    if is_title and re.fullmatch(r'[A-Z]{2,8}', original):
        return 'verified', original
    if original and (not is_title or not (placeholder(original) or FILENAME_TITLE.search(original))):
        return 'translate', original
    english = (tmdb_metadata(*route, 'en').get(field) or '').strip()
    if is_title and re.fullmatch(r'[A-Z]{2,8}', english):
        return 'verified', english
    if english and (not is_title or not (placeholder(english) or FILENAME_TITLE.search(english))):
        return 'translate', english
    if field == 'name' and placeholder(original):
        translations = tmdb_json(route[0] + '/translations', 'ja')
        for row in translations.get('translations', []):
            recorded = (row.get('data') or {}).get('name') or ''
            if (row.get('iso_639_1') == 'ja' and recorded == original
                    and re.fullmatch(r'第\s*\d+\s*[話话集]', recorded)):
                return 'verified', '第' + str(int(re.search(r'\d+', recorded)[0])) + '话'
    return 'missing', None


def subtitle_status(probe, sidecar_languages):
    languages = [s.get('tags', {}).get('language', '').lower() for s in probe['streams'] if s.get('codec_type') == 'subtitle'] + sidecar_languages
    if any(l in ('zh', 'zho', 'chi', 'zh-cn', 'zh-tw', 'chs', 'cht') for l in languages):
        return 'skipped', '已发现中文独立字幕，跳过翻译；原字幕保留。'
    return 'waiting', '未发现标记为中文的独立字幕。Sublarr 已启用自动扫描与日文、英文字幕转中文；生成并校验前保持等待，画面压制字幕也可能存在。'


def request_json(url, data=None, headers=None, opener=None):
    h = dict(headers or {})
    if data is not None:
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=None if data is None else json.dumps(data, ensure_ascii=False).encode(), headers=h)
    with (opener.open(req, timeout=45) if opener else urllib.request.urlopen(req, timeout=45)) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def translation_backfill_policy():
    try:
        policy = json.loads((STATE / 'translation-backfill.json').read_text())
        if policy.get('date') == datetime.date.today().isoformat():
            return policy
    except (OSError, ValueError, TypeError):
        pass
    return {}


def emby_api_key():
    """Prefer the stable Emby API key from the homelab .env over a scraped user session token."""
    for name in ('EMBY_API_KEY', 'JELLYFIN_API_KEY'):
        value = os.environ.get(name, '').strip()
        if value:
            return value
    try:
        for raw in ENV_FILE.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            if key.strip() in ('EMBY_API_KEY', 'JELLYFIN_API_KEY'):
                value = value.strip().strip('\'"')
                if value:
                    return value
    except OSError:
        pass
    # Last resort: an active session token from Emby's own database.
    db = sqlite3.connect('file:' + str(EMBY_CONFIG / 'data/authentication.db') + '?mode=ro', uri=True)
    try:
        return db.execute('select AccessToken from Tokens_2 where IsActive=1 limit 1').fetchone()[0]
    finally:
        db.close()


class Emby:
    def __init__(self):
        self.token = emby_api_key()

    def api(self, path, data=None):
        return request_json('http://127.0.0.1:6100/emby' + path, data, {'X-Emby-Token': self.token})

    def items(self):
        return self.api('/Items?Recursive=true&IncludeItemTypes=Series,Episode,Movie&Fields=' + FIELDS)['Items']

    def metadata_item(self, item_id):
        if not hasattr(self, '_metadata_user'):
            self._metadata_user = next(user['Id'] for user in self.api('/Users')
                                       if user.get('Policy', {}).get('IsAdministrator'))
        return self.api(f'/Users/{self._metadata_user}/Items/{item_id}')

    def update_metadata(self, original, field, text):
        item = self.metadata_item(original['Id'])
        identity = ('Path', 'ProviderIds', 'SeriesId', 'ParentIndexNumber', 'IndexNumber')
        if any(item.get(key) != original.get(key) for key in (*identity, field)):
            raise ValueError('EMBY_METADATA_CHANGED')
        locks = set(item.get('LockedFields') or [])
        if item.get('LockData') or field in locks:
            return False
        backup = STATE / 'metadata-backups' / (
            f"{item['Id']}-{datetime.datetime.now():%Y%m%d-%H%M%S%f}-{field}.json")
        atomic_json(backup, item)
        return write_metadata(item, field, text)


def metadata_translation_text(text):
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]*>', ' ', text))).strip()


def translate(text):
    result = translate_with_gateway(metadata_translation_text(text))
    if not chinese(result):
        raise ValueError('NON_CHINESE_TRANSLATION')
    return result


def torrents(config):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base = 'http://172.30.61.2:8080'
    data = urllib.parse.urlencode({'username': config['downloadToolUsername'], 'password': config['downloadToolPassword']}).encode()
    with op.open(urllib.request.Request(base + '/api/v2/auth/login', data=data), timeout=30):
        pass  # HTTP204 means already authenticated on trusted subnet.
    return request_json(base + '/api/v2/torrents/info', opener=op)


def torrent_media_path(torrent, local_media=Path('/volume1/homes/guangluo/entertainments/Media')):
    """Resolve a single episode in a torrent that also contains sidecars/fonts."""
    content = torrent.get('content_path', '')
    prefix = '/entertainments/Media/'
    if content.startswith(prefix):
        relative = Path(content[len(prefix):])
        if '..' not in relative.parts and (local_media / relative).is_file():
            return content
    save = torrent.get('save_path', '')
    name = torrent.get('name', '')
    if not save.startswith(prefix) or not name or '/' in name or name in ('.', '..'):
        return content
    relative = Path(save[len(prefix):])
    if '..' in relative.parts:
        return content
    directory = local_media / relative
    if not directory.is_dir():
        return content
    matches = [p for p in directory.iterdir() if p.is_file() and p.stem == name
               and p.suffix.lower() in ('.mkv', '.mp4', '.m4v', '.ts')]
    if len(matches) == 1:
        return prefix + matches[0].relative_to(local_media).as_posix()
    return content


def file_snapshot(path, media_root=Path('/volume1/homes/guangluo/entertainments/Media/番剧')):
    """Cheap change check; generation format remains compatible with old journal entries."""
    relative = Path(path).relative_to('/entertainments/Media/番剧')
    if '..' in relative.parts:
        raise ValueError('UNSAFE_PATH')
    local = media_root / relative
    stat = local.stat()
    languages, versions = [], []
    for sidecar in local.parent.iterdir():
        if sidecar.name.startswith(local.stem + '.') and sidecar.suffix.lower() in ('.srt', '.ass', '.ssa', '.vtt'):
            languages.extend(sidecar.name[len(local.stem) + 1:].lower().split('.')[:-1])
            st = sidecar.stat()
            versions.append((sidecar.name, st.st_size, st.st_mtime_ns))
    version = hashlib.sha256(json.dumps(sorted(versions)).encode()).hexdigest()
    return local, languages, '{}:{}:{}'.format(stat.st_size, stat.st_mtime_ns, version)


def probe_file(path):
    local, languages, generation = file_snapshot(path)
    relative = local.relative_to('/volume1/homes/guangluo/entertainments/Media/番剧')
    media_path = '/media/Media/番剧/' + relative.as_posix()
    r = subprocess.run([DOCKER, 'exec', 'media-sublarr', 'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', media_path], capture_output=True, text=True, timeout=90)
    if r.returncode:
        raise ValueError('MEDIA_PROBE_FAILED')
    if file_snapshot(path)[2] != generation:
        raise ValueError('MEDIA_CHANGED')
    return json.loads(r.stdout), languages, generation



def repair_missing_episode_images(emby, items, limit=2):
    """Fill only absent episode artwork using one frame, leaving media bytes intact."""
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    repaired = 0
    errors = []
    for item in items:
        if repaired + len(errors) >= limit:
            break
        if item.get('Type') != 'Episode' or item.get('ImageTags', {}).get('Primary'):
            continue
        if not item.get('Path', '').startswith('/media/番剧/'):
            continue
        try:
            before = emby.api('/Items?Ids=' + item['Id'] + '&Fields=Path,ProviderIds')['Items'][0]
            if before.get('ImageTags', {}).get('Primary'):
                continue
            relative = Path(before['Path']).relative_to('/media')
            if '..' in relative.parts:
                raise ValueError('UNSAFE_IMAGE_SOURCE')
            local = Path('/volume1/homes/guangluo/entertainments/Media') / relative
            stat_before = local.stat()
            runtime = float(before.get('RunTimeTicks') or 0) / 10000000
            position = min(180, max(1, runtime * .3)) if runtime else 30
            result = subprocess.run([DOCKER, 'exec', 'media-sublarr', 'ffmpeg', '-v', 'error',
                '-threads', '1', '-ss', str(position), '-i', '/media/Media/' + relative.as_posix(),
                '-frames:v', '1', '-vf', 'thumbnail=10,scale=640:-2,format=yuvj420p',
                '-threads', '1', '-q:v', '3', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
                capture_output=True, timeout=45)
            if result.returncode or not result.stdout.startswith(b'\xff\xd8'):
                raise ValueError('EPISODE_IMAGE_CAPTURE_FAILED')
            stat_after = local.stat()
            if (stat_after.st_size, stat_after.st_mtime_ns) != (stat_before.st_size, stat_before.st_mtime_ns):
                raise ValueError('IMAGE_SOURCE_CHANGED')
            current = emby.api('/Items?Ids=' + item['Id'] + '&Fields=Path')['Items'][0]
            if current.get('ImageTags', {}).get('Primary'):
                continue
            atomic_json(STATE / 'metadata-backups' / (item['Id'] + '-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S%f') + '-image.json'),
                {'action': 'add_missing_episode_image', 'before': before, 'new_image_sha256': hashlib.sha256(result.stdout).hexdigest()})
            req = urllib.request.Request('http://127.0.0.1:6100/emby/Items/' + item['Id'] + '/Images/Primary',
                data=base64.b64encode(result.stdout), headers={'X-Emby-Token': emby.token, 'Content-Type': 'image/jpeg'})
            with op.open(req, timeout=30):
                pass
            after = emby.api('/Items?Ids=' + item['Id'])['Items'][0]
            if not after.get('ImageTags', {}).get('Primary'):
                raise ValueError('EPISODE_IMAGE_VERIFY_FAILED')
            repaired += 1
        except Exception as exc:
            errors.append({'stage': 'episode_image', 'id': item['Id'], 'error': type(exc).__name__})
    return {'images_repaired': repaired, 'errors': errors}


def stage_notifications_managed():
    # The shared observer continuously verifies all stages and owns their delivery.
    try:
        config = json.loads(Path('/volume1/docker/homelab/notification/business-watch/config.json').read_text())
        return bool(config.get('pipeline_enabled'))
    except (OSError, ValueError):
        return False


def check_arrivals(config, journal, outbox, errors):
    completed = 0
    # Only recent completions at install, then future completions. No historical spam.
    cutoff = 1793634000  # 2026-11-02 23:40 +08:00
    for torrent in torrents(config):
        if torrent.get('progress') != 1 or torrent.get('completion_on', 0) < cutoff:
            continue
        path = torrent_media_path(torrent)
        if not path.startswith('/entertainments/Media/番剧/'):
            continue
        key = torrent['hash'] + ':' + str(torrent['completion_on'])
        if journal['torrents'].get(key) == 'missing':
            continue
        try:
            _, sidecars, generation = file_snapshot(path)
            fingerprint = key + ':' + generation
            if journal['torrents'].get(key) == fingerprint:
                continue
            probe, sidecars, probed_generation = probe_file(path)
            if probed_generation != generation:
                raise ValueError('MEDIA_CHANGED')
            state, detail = subtitle_status(probe, sidecars)
            if not stage_notifications_managed():
                outbox.enqueue('subtitle', state, path, fingerprint, detail + '（自动到达检查）')
            journal['torrents'][key] = fingerprint
            completed += 1
        except FileNotFoundError:
            # Ani-RSS renames files after qbittorrent stored content_path; nothing left to observe.
            journal['torrents'][key] = 'missing'
        except Exception as exc:
            errors.append({'stage': 'arrival', 'id': torrent['hash'], 'error': type(exc).__name__})
    return completed


class MetadataRepair:
    """Repair overviews and titles using persistent field-specific state."""

    def __init__(self, emby, journal, save, errors, items, subscriptions):
        self.emby = emby
        self.journal = journal
        self.save = save
        self.errors = errors
        self.cached_overviews = {
            str(entry['tmdb']['id']): entry['tmdb']['overview'] for entry in subscriptions
            if entry.get('tmdb') and chinese(entry['tmdb'].get('overview'))
        }
        self.overview_limit = 5 if translation_backfill_policy() else 2
        self.retries = journal.setdefault('metadata_retry_v2', {})
        self.title_rechecks = journal.setdefault('metadata_title_rechecks', {})
        self.pending = refresh_metadata_pending(journal, items)
        self.newest_first = sorted(items, key=lambda item: item.get('DateCreated') or '', reverse=True)
        self.series_tmdb = {item['Id']: (item.get('ProviderIds') or {}).get('Tmdb')
                            for item in items if item.get('Type') == 'Series'}

    def translated_text(self, field, cache_key, action, source):
        translations = self.journal.setdefault(cache_key, {})
        digest = hashlib.sha256(f'v2:{field}:{source}'.encode()).hexdigest()
        text = source if action in ('cached', 'direct') else translations.get(digest)
        if text is None:
            reserve_translation(self.journal, datetime.date.today().isoformat(), self.save)
            text = translate(source)
        if not chinese(text) or (field == 'Name' and FILENAME_TITLE.search(text)):
            raise ValueError('INVALID_CHINESE_METADATA')
        if action == 'translate' and digest not in translations:
            translations[digest] = text
            self.save(self.journal)
        return text

    def repair_item(self, item, field, cache_key, stage, retry_key, action, source):
        item_id = item['Id']
        current = self.emby.metadata_item(item_id)
        if current.get('LockData') or field in (current.get('LockedFields') or []):
            self.pending.pop(retry_key, None)
            self.retries[retry_key] = time.time() + 86400
            if field == 'Name':
                self.title_rechecks.pop(item_id, None)
            return False
        if item.get('Type') in ('Episode', 'Movie'):
            source_field = ('overview' if field == 'Overview' else
                            'title' if item['Type'] == 'Movie' else 'name')
            action, source = tmdb_source(item, self.series_tmdb, source_field)
        if not source:
            self.retries[retry_key] = time.time() + 86400
            self.pending[retry_key] = {
                'stage': stage, 'id': item_id, 'name': item.get('Name'), 'series': item.get('SeriesName'),
                'season': item.get('ParentIndexNumber'), 'episode': item.get('IndexNumber'),
                'error': 'UNVERIFIED_MATCH' if action == 'unverified' else 'NO_TMDB_METADATA',
                'checked_at': datetime.datetime.now().isoformat(),
            }
            return False
        self.pending.pop(retry_key, None)
        verified = field == 'Name' and action == 'verified'
        text = source if verified else self.translated_text(field, cache_key, action, source)
        if field == 'Overview' and item.get('Type') == 'Episode' and item.get('Overview'):
            # Recheck the title too when a fallback provider supplied the synopsis.
            self.title_rechecks[item_id] = True
            self.save(self.journal)
        changed = False
        if field != 'Name' or item.get('Name') != text:
            changed = self.emby.update_metadata(item, field, text)
        if verified and (changed or current.get('Name') == text):
            self.journal.setdefault('verified_titles', {})[item_id] = verified_title_key(current, text)
        if field == 'Name':
            self.title_rechecks.pop(item_id, None)
        self.retries.pop(retry_key, None)
        return changed

    def repair_field(self, field, cache_key, stage, attempt_limit):
        priority = (lambda item: bool(item.get('Overview'))) if field == 'Overview' else (
            lambda item: item['Id'] in self.title_rechecks)
        attempted = repaired = 0
        for item in sorted(self.newest_first, key=priority, reverse=True):
            if attempted >= attempt_limit:
                break
            retry_key = f"{stage}:{item['Id']}"
            if not anime_path(item) or self.retries.get(retry_key, 0) > time.time():
                continue
            action, source = (overview_action(item, self.cached_overviews) if field == 'Overview'
                              else title_action(item, self.journal.get('verified_titles', {}).get(item['Id'])))
            if action == 'keep' and not (field == 'Name' and item['Id'] in self.title_rechecks):
                self.pending.pop(retry_key, None)
                continue
            if item.get('Type') not in ('Episode', 'Movie') and action == 'missing':
                continue
            attempted += 1
            try:
                if self.repair_item(item, field, cache_key, stage, retry_key, action, source):
                    repaired += 1
            except Exception as exc:
                self.retries[retry_key] = time.time() + 3600
                self.errors.append({'stage': stage, 'id': item['Id'],
                                    'error': str(exc) if isinstance(exc, ValueError) else type(exc).__name__})
        return repaired


def deliver_notifications(outbox, sender, errors):
    delivered = 0
    for path in outbox.root.glob('*.json'):
        try:
            event = json.loads(path.read_text())
            if stage_notifications_managed() and event.get('stage') == 'subtitle' and not event['delivered']:
                if not event.get('superseded'):
                    event['superseded'] = True
                    event['superseded_reason'] = 'shared_media_stage_observer'
                    atomic_json(path, event)
                continue
            if not event.get('superseded') and not event['delivered'] and outbox.deliver(path, sender):
                delivered += 1
        except Exception as exc:
            errors.append({'stage': 'notification', 'id': path.stem, 'error': type(exc).__name__})
    return delivered


def run():
    STATE.mkdir(parents=True, exist_ok=True)
    os.chmod(str(STATE), 0o700)
    with (STATE / 'monitor.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        config = json.loads((ANI / 'config.v2.json').read_text())
        journal_path = STATE / 'journal.json'
        journal = json.loads(journal_path.read_text()) if journal_path.exists() else {'torrents': {}, 'metadata': {}}
        journal.pop('translation_limit', None)
        outbox = Outbox(STATE / 'outbox')
        notifications = next(n for n in config['notificationConfigList'] if n.get('notificationType') == 'WEB_HOOK' and n.get('enable'))
        headers = {k.strip(): v.strip() for k, v in (line.split(':', 1) for line in notifications['webHookHeader'].splitlines() if line.strip())}
        sender = http_sender('http://127.0.0.1:8000/notify/nas', headers)
        errors = []
        completed = check_arrivals(config, journal, outbox, errors)
        emby = Emby()
        items = emby.items()
        subscriptions = json.loads((ANI / 'ani.v2.json').read_text())
        repairs = MetadataRepair(emby, journal, lambda value: atomic_json(journal_path, value), errors,
                                 items, subscriptions)
        repaired = repairs.repair_field('Overview', 'metadata', 'overview', repairs.overview_limit)
        titles_repaired = repairs.repair_field('Name', 'titles', 'title', 3)
        images = repair_missing_episode_images(emby, items)
        errors.extend(images['errors'])
        atomic_json(journal_path, journal)
        delivered = deliver_notifications(outbox, sender, errors)
        summary = {'metadata_revision': METADATA_REVISION, 'time': datetime.datetime.now().isoformat(), 'arrival_checked': completed, 'overview_repaired': repaired, 'title_repaired': titles_repaired, 'notifications_delivered': delivered, 'episode_images_repaired': images['images_repaired'], 'translation_budget_used': journal.get('translation_budget', {}).get(datetime.date.today().isoformat(), 0), 'temporary_backfill_active': bool(translation_backfill_policy()), 'pending_fields': len(repairs.pending), 'errors': errors}
        atomic_json(STATE / 'last-run.json', summary)
        publish_status(STATE)
        print(json.dumps(summary, ensure_ascii=False))

if __name__ == '__main__':
    run()
