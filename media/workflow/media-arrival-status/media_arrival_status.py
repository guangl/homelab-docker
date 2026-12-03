import datetime
import json


STALE_SECONDS = 600
DATA_ERRORS = {'NO_TMDB_METADATA', 'UNVERIFIED_MATCH'}


def load(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def human_age(seconds):
    if seconds < 90:
        return str(int(seconds)) + ' 秒前'
    if seconds < 5400:
        return str(int(seconds // 60)) + ' 分钟前'
    if seconds < 172800:
        return format(seconds / 3600, '.1f') + ' 小时前'
    return format(seconds / 86400, '.1f') + ' 天前'


def describe_pending(entry):
    title = entry.get('name') or ('条目 ' + str(entry.get('id')))
    series = entry.get('series')
    if series and series not in title:
        title = series + ' · ' + title
    field = '简介' if entry.get('stage') == 'overview' else '标题'
    reason = '需确认匹配' if entry.get('error') == 'UNVERIFIED_MATCH' else '上游资料待补'
    return f'{title}（{field}：{reason}）'


def build_status(state_dir, *, default_budget_limit=None):
    last = load(state_dir / 'last-run.json')
    journal = load(state_dir / 'journal.json')
    now = datetime.datetime.now()
    stamp = last.get('time')
    age = None
    if stamp:
        try:
            age = max(0.0, (now - datetime.datetime.fromisoformat(stamp)).total_seconds())
        except ValueError:
            age = None
    events = last.get('errors') or []
    errors = [event for event in events if event.get('error') not in DATA_ERRORS]
    pending = list((journal.get('metadata_pending') or {}).values())
    recorded = {(entry.get('stage'), entry.get('id')) for entry in pending}
    pending.extend(event for event in events if event.get('error') in DATA_ERRORS
                   and (event.get('stage'), event.get('id')) not in recorded)
    if age is None:
        state, label = 'unknown', '没有运行记录'
    elif age > STALE_SECONDS:
        state, label = 'stale', '已停滞'
    elif errors:
        state, label = 'warn', '运行中，有异常'
    else:
        state, label = 'ok', '运行正常，有待办' if pending else '正常'
    budget = (journal.get('translation_budget') or {}).get(now.strftime('%Y-%m-%d'), 0)
    snapshot = {
        'state': state,
        'state_label': label,
        'time': stamp,
        'age_seconds': None if age is None else round(age),
        'age_text': '从未运行' if age is None else human_age(age),
        'stale_after_seconds': STALE_SECONDS,
        'last_repaired': last.get('overview_repaired', 0),
        'last_errors': len(errors),
        'pending_fields': len(pending),
        'pending_items': len({entry.get('id') for entry in pending}),
        'missing_source_fields': sum(entry.get('error') == 'NO_TMDB_METADATA' for entry in pending),
        'review_fields': sum(entry.get('error') == 'UNVERIFIED_MATCH' for entry in pending),
        'pending_text': '; '.join(describe_pending(entry) for entry in pending[:8]),
        'pending_details': pending,
        'error_text': '; '.join(f"{event.get('stage')} / {event.get('id')}：{event.get('error')}" for event in errors),
        'repaired_total': len(journal.get('metadata') or []) + len(journal.get('titles') or []),
        'overview_repaired_total': len(journal.get('metadata') or []),
        'title_repaired_total': len(journal.get('titles') or []),
        'budget_today': budget,
    }
    if default_budget_limit is not None:
        snapshot['budget_limit'] = int(journal.get('translation_limit') or default_budget_limit)
    return snapshot
