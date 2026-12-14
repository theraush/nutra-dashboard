"""Hourly watch on custom domains (called from sync.run), so a domain that doesn't open is caught by us, not by a buyer.

1. Once a day: is the Vercel key still working? (read-only calls)
2. Every page with its own domain: does https://<domain> open this page? If not, keep the SSL certificate moving
   (vercel.cert_step, same as Check connection). Stuck for 1 hour -> one alert (Telegram/email) + a red line on Pages.
   Opens again -> one "fixed" message.
State: kv `_system/domain_watch` {key: {at, ok, err}, domains: {page_id: {domain, since, ok, alerted, why}}}."""
import time
from concurrent.futures import ThreadPoolExecutor
from . import db, pages, vercel, notify

PATH = '_system/domain_watch'
STUCK_AFTER = 3600
MAX_PAGES = 25


def key_check():
    """Read-only: can the key see the project and the team's domains?"""
    try:
        vercel.call('GET', f'/v9/projects/{vercel.project()}')
        vercel.call('GET', '/v5/domains?limit=1')
        return True, '', False
    except vercel.VercelError as e:
        return False, ('The Vercel key was refused (deleted or expired). Make a new token for the vlad-raush team and put it in '
                       'VERCEL_TOKEN in Vercel.' if e.status in (401, 403) else f'Vercel answered {e.status}: {e.message}')[:300], e.status in (401, 403)
    except Exception as e:
        return False, f'Could not reach Vercel: {e}'[:300], False


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return float(default)


def run(now=None):
    """Returns (messages to send, warnings for the dashboard)."""
    now = now or time.time()
    t0 = time.time()
    st = db.kv_data(PATH) or {}
    st = st if isinstance(st, dict) else {}
    key = st.get('key') if isinstance(st.get('key'), dict) else {}
    doms = {k: v for k, v in (st.get('domains') or {}).items() if isinstance(v, dict)} if isinstance(st.get('domains'), dict) else {}
    msgs = []

    if vercel.configured() and now - _num(key.get('at')) > 86000:
        ok, err, refused = key_check()
        if ok:
            if key.get('ok') is False:
                msgs.append('✅ Custom domains: the Vercel key works again.')
            key = {'at': now, 'ok': True, 'err': ''}
        elif refused:  # only a real "no" counts; one alert, then the red box stays until it works again
            if key.get('ok') is not False:
                msgs.append(f'⚠️ Custom domains: {err} Until then new domains will not get their SSL certificate.')
            key = {'at': now, 'ok': False, 'err': err}
        # network blip / Vercel hiccup: keep the old state, try again next hour
    elif not vercel.configured():
        key = {'at': now, 'ok': None, 'err': ''}

    rows = db.q("select id, name, domain from pages where coalesce(domain, '') <> '' order by updated_at desc limit 200")
    rows = sorted(rows, key=lambda r: bool((doms.get(r['id']) or {}).get('ok')))[:MAX_PAGES]  # not-working ones first
    def look(row):
        try:
            return pages.check_domain(row)
        except Exception as e:
            return {'connected': False, 'why': str(e)[:200]}
    with ThreadPoolExecutor(max_workers=8) as ex:  # each check can wait 10 s; in parallel the whole watch stays short
        results = list(ex.map(look, rows)) if rows else []
    seen = set()
    for row, r in zip(rows, results):
        pid, d = row['id'], row['domain']
        seen.add(pid)
        w = doms.get(pid) or {}
        if w.get('domain') != d:
            w = {'domain': d, 'since': now, 'ok': False, 'alerted': False, 'why': ''}
        if r.get('connected'):
            if w.get('alerted'):
                msgs.append(f'✅ {d} ({row.get("name") or pid}) opens now.')
            w = {'domain': d, 'since': now, 'ok': True, 'alerted': False, 'why': ''}
        else:
            if w.get('ok'):  # was working, now broken: start the clock again
                w = {'domain': d, 'since': now, 'ok': False, 'alerted': False, 'why': ''}
            why, cert_err = r.get('why') or '', ''
            if vercel.configured() and time.time() - t0 < 60:  # time budget: the rest waits for next hour
                try:
                    vs = vercel.status(d)
                    if vs.get('added'):
                        root = vs.get('root') or vercel.root_of(d)
                        k = f'_system/vercel_fix/{root}'
                        old = db.kv_data(k) or {}
                        new = vercel.cert_step(root, old, now)
                        if new != old:
                            db.kv_set(k, new)
                        cert_err = new.get('err') or ''
                    elif vs.get('added') is False:
                        why = 'Not added in Vercel yet: open the page → Domain step → press "Connect in Vercel".'
                except Exception:
                    pass
            w['why'] = (why + (f' (certificate: {cert_err})' if cert_err else ''))[:400]
            if not w.get('alerted') and now - _num(w.get('since'), now) >= STUCK_AFTER:
                msgs.append(f'⚠️ {d} ({row.get("name") or pid}) still does not open after 1 hour. {w["why"]}')
                w['alerted'] = True
        doms[pid] = w
    with_domain = {r['id'] for r in db.q("select id from pages where coalesce(domain, '') <> ''")}
    doms = {k: v for k, v in doms.items() if k in with_domain or k in seen}
    db.kv_set(PATH, {'key': key, 'domains': doms})
    return msgs, warnings({'key': key, 'domains': doms})


def warnings(st=None):
    """Short lines for the dashboard (Pages list)."""
    st = st if st is not None else (db.kv_data(PATH) or {})
    st = st if isinstance(st, dict) else {}
    out = []
    key = st.get('key') if isinstance(st.get('key'), dict) else {}
    if key.get('ok') is False:
        out.append({'kind': 'key', 'text': 'Vercel key does not work: new domains won\'t get SSL. ' + (key.get('err') or '')})
    for pid, w in (st.get('domains') or {}).items() if isinstance(st.get('domains'), dict) else []:
        if isinstance(w, dict) and w.get('alerted') and not w.get('ok'):
            out.append({'kind': 'domain', 'page': pid, 'domain': w.get('domain'), 'text': f"{w.get('domain')} does not open. {w.get('why') or ''}"})
    return out
