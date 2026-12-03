import datetime
import json


STALE_SECONDS = 600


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
    errors = last.get('errors') or []
    if age is None:
        state, label = 'unknown', '没有运行记录'
    elif age > STALE_SECONDS:
        state, label = 'stale', '已停滞'
    elif errors:
        state, label = 'warn', '有告警'
    else:
        state, label = 'ok', '正常'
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
        'error_text': '; '.join(str(e.get('stage')) + ' ' + str(e.get('error')) for e in errors),
        'repaired_total': len(journal.get('metadata') or []) + len(journal.get('titles') or []),
        'overview_repaired_total': len(journal.get('metadata') or []),
        'title_repaired_total': len(journal.get('titles') or []),
        'budget_today': budget,
    }
    if default_budget_limit is not None:
        snapshot['budget_limit'] = int(journal.get('translation_limit') or default_budget_limit)
    return snapshot
