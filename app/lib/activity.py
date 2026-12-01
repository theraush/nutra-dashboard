"""Activity log: who did what (admins see it in Settings → Activity). kv private/activity, newest first, capped."""
import datetime
from . import db

PATH = 'private/activity'
KEEP = 400


def log(user, text, kind='note'):
    try:
        who = (user or {}).get('name') or (user or {}).get('email') or 'Someone'
        items = (db.kv_data(PATH) or {}).get('items') or []
        items.insert(0, {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), 'who': who,
                         'email': (user or {}).get('email'), 'kind': kind, 'text': str(text)[:300]})
        db.kv_set(PATH, {'items': items[:KEEP]})
    except Exception:
        pass  # the log must never break the action


def recent(n=200):
    return ((db.kv_data(PATH) or {}).get('items') or [])[:n]
