"""Test Plan: which offers we test, who runs them, when, and how it went. Shareable read-only with partners.

Table plan_items. Status: idea → scheduled → testing → winner | killed.
Moves by itself: its page goes live → testing; its product is archived in History while testing → killed.
Results come from the page's product (pages.offer_key): live numbers from the snapshot, or the frozen History summary.
Partner link: kv private/plan_share {token, on, money, who} → /plan/<token> (read-only, no login)."""
import datetime, secrets, re, html
from . import db, history

SCHEMA = """
create table if not exists plan_items (
  id text primary key, name text not null, url text, network text, payout text, scout_id text, page_id text,
  status text not null default 'idea', assigned_to text, start_date date, budget numeric, days integer,
  kill_rule text, angles text, notes text, why text, ended_at date, position integer not null default 0,
  created_by text, created_at timestamptz not null default now(), updated_at timestamptz not null default now());
"""
STATUSES = ('idea', 'scheduled', 'testing', 'winner', 'killed')
LABEL = {'idea': 'Idea', 'scheduled': 'Scheduled', 'testing': 'Testing', 'winner': 'Winner', 'killed': 'Killed'}
TEXT = {'name': 80, 'url': 1000, 'network': 30, 'payout': 60, 'kill_rule': 300, 'angles': 3000, 'notes': 3000, 'why': 300}
_ready = False


def setup():
    global _ready
    if not _ready:
        db.conn().execute(SCHEMA)
        _ready = True


def today():
    return datetime.datetime.now(datetime.timezone.utc).date()


def get(pid):
    setup()
    return db.q1('select * from plan_items where id = %s', (pid,))


def clean(p, admin):
    """Only known fields, trimmed. Returns (fields, error)."""
    out = {}
    for k, n in TEXT.items():
        if k in p:
            out[k] = str(p.get(k) or '').strip()[:n] or None
    if 'url' in out and out['url'] and not re.match(r'^https?://\S+$', out['url']):
        return None, 'The offer link must start with https://'
    if 'status' in p:
        if p['status'] not in STATUSES:
            return None, 'Unknown status'
        out['status'] = p['status']
    if 'start_date' in p:
        s = str(p.get('start_date') or '').strip()
        if s and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
            return None, 'Pick a start date'
        out['start_date'] = s or None
    for k, hi in (('budget', 1_000_000), ('days', 365)):
        if k in p:
            v = re.sub(r'[^0-9.]', '', str(p.get(k) or ''))
            try:
                out[k] = min(float(v), hi) if v else None
            except ValueError:
                return None, f'{k.title()} must be a number'
            if k == 'days' and out[k] is not None:
                out[k] = int(out[k])
    if 'assigned_to' in p and admin:
        out['assigned_to'] = str(p.get('assigned_to') or '').strip().lower()[:200] or None
    if 'name' in out and not out['name']:
        return None, 'Give the offer a name'
    return out, None


def create(p, user, admin):
    setup()
    f, err = clean(p, admin)
    if err:
        return {'ok': False, 'error': err}
    if not f.get('name'):
        return {'ok': False, 'error': 'Give the offer a name'}
    sid = str(p.get('scout_id') or '')
    f['scout_id'] = sid if re.fullmatch(r'sc_[A-Za-z0-9]{8,20}', sid) else None
    if f['scout_id']:
        have = db.q1('select id from plan_items where scout_id = %s', (f['scout_id'],))
        if have:
            return {'ok': True, 'id': have['id'], 'existed': True}
    f.setdefault('status', 'idea')
    if f['status'] == 'testing' and not f.get('start_date'):
        f['start_date'] = today().isoformat()
    if f['status'] in ('winner', 'killed'):
        f['ended_at'] = today().isoformat()
    if not admin or not f.get('assigned_to'):
        f['assigned_to'] = user['email'].lower()
    f['id'] = 'pl_' + secrets.token_hex(6)
    f['created_by'] = user['email'].lower()
    cols = list(f)
    db.q(f"insert into plan_items ({', '.join(cols)}) values ({', '.join(['%s'] * len(cols))})", tuple(f[c] for c in cols))
    return {'ok': True, 'id': f['id']}


def update(row, p, admin):
    f, err = clean(p, admin)
    if err:
        return {'ok': False, 'error': err}
    if 'page_id' in p:
        pg = str(p.get('page_id') or '')
        f['page_id'] = pg if re.fullmatch(r'pg_[A-Za-z0-9]{8,20}', pg) else None
    st = f.get('status')
    if st and st != row['status']:
        if st == 'testing' and not (f.get('start_date') or row.get('start_date')):
            f['start_date'] = today().isoformat()
        if st in ('winner', 'killed'):
            f.setdefault('ended_at', today().isoformat())
        elif row.get('ended_at'):
            f['ended_at'] = None
    if not f:
        return {'ok': True}
    db.q(f"update plan_items set {', '.join(k + ' = %s' for k in f)}, updated_at = now() where id = %s", (*f.values(), row['id']))
    return {'ok': True}


def link_page(plan_id, page_id):
    setup()
    db.q('update plan_items set page_id = %s, updated_at = now() where id = %s and page_id is null', (page_id, plan_id))


def owns(user, row):
    em = (user or {}).get('email', '').lower()
    return em and em in ((row.get('assigned_to') or '').lower(), (row.get('created_by') or '').lower())


def _results(rows):
    """Numbers per item from its page's product: live snapshot, else the frozen History summary."""
    pids = [r['page_id'] for r in rows if r.get('page_id')]
    pages = {p['id']: p for p in db.q('select id, slug, name, published, offer_key from pages where id = any(%s)', (pids,))} if pids else {}
    keys = [p['offer_key'] for p in pages.values() if p.get('offer_key')]
    offers = {o['key']: o for o in db.q('select key, status from offers where key = any(%s)', (keys,))} if keys else {}
    snap = history._snap() if keys else {}
    sids = [r['scout_id'] for r in rows if r.get('scout_id')]
    scouts = {x['id']: x for x in db.q('select id, score, verdict from scouts where id = any(%s)', (sids,))} if sids else {}
    out = {}
    for r in rows:
        pg = pages.get(r.get('page_id'))
        k = pg and pg.get('offer_key')
        res = None
        if k:
            o = offers.get(k) or {}
            s = db.kv_data(f'history/{k}') if o.get('status') == 'archived' else None
            s = s or history.summary(k, snap)
            res = {'spend': s.get('spend') or 0, 'sales': s.get('sales') or 0, 'revenue': s.get('revenue') or 0,
                   'profit': s.get('profit') or 0, 'first_day': s.get('first_day'), 'last_day': s.get('last_day'),
                   'archived': o.get('status') == 'archived'}
        sc = scouts.get(r.get('scout_id'))
        out[r['id']] = (pg, res, {'score': sc['score'], 'verdict': sc['verdict']} if sc else None)
    return out


def _auto(rows, info):
    """Page went live → testing. Product archived while testing → killed."""
    for r in rows:
        pg, res, _ = info.get(r['id'], (None, None, None))
        ch = {}
        if r['status'] in ('idea', 'scheduled') and pg and pg.get('published'):
            ch = {'status': 'testing', 'start_date': r.get('start_date') or today()}
        elif r['status'] == 'testing' and res and res.get('archived'):
            ch = {'status': 'killed', 'ended_at': today(), 'why': r.get('why') or 'Archived in History'}
        if ch:
            db.q(f"update plan_items set {', '.join(k + ' = %s' for k in ch)}, updated_at = now() where id = %s", (*ch.values(), r['id']))
            r.update(ch)


def public(r, pg, res, sc=None):
    d = lambda v: v.isoformat() if hasattr(v, 'isoformat') else v
    out = {k: r.get(k) for k in ('id', 'name', 'url', 'network', 'payout', 'scout_id', 'page_id', 'status', 'assigned_to',
                                 'kill_rule', 'angles', 'notes', 'why', 'created_by', 'days')}
    out.update({'start_date': d(r.get('start_date')), 'ended_at': d(r.get('ended_at')), 'updated_at': d(r.get('updated_at')),
                'budget': float(r['budget']) if r.get('budget') is not None else None,
                'page': {'id': pg['id'], 'slug': pg['slug'], 'name': pg.get('name'), 'published': pg.get('published'),
                         'offer_key': pg.get('offer_key')} if pg else None,
                'results': res, 'scout': sc})
    return out


def list_items():
    setup()
    rows = db.q('select * from plan_items order by position, created_at desc limit 500')
    info = _results(rows)
    _auto(rows, info)
    return [public(r, *info.get(r['id'], (None, None, None))) for r in rows]


# ── partner link ──
def share():
    return db.kv_data('private/plan_share') or {}


def set_share(p):
    s = share()
    if p.get('new') or not s.get('token'):
        s['token'] = secrets.token_urlsafe(9)
    for k in ('on', 'money', 'who'):
        if k in p:
            s[k] = bool(p[k])
    s.setdefault('on', True)
    s.setdefault('money', True)
    s.setdefault('who', False)
    db.kv_set('private/plan_share', s)
    return s


def partner_html(token, names):
    s = share()
    if not s.get('on') or not s.get('token') or not secrets.compare_digest(str(token), str(s['token'])):
        return None
    items = list_items()
    e = lambda v: html.escape(str(v if v is not None else ''))
    order = {'testing': 0, 'scheduled': 1, 'winner': 2, 'killed': 3, 'idea': 4}
    items.sort(key=lambda x: (order.get(x['status'], 9), x.get('start_date') or '9999'))
    fin = [x for x in items if x['status'] in ('winner', 'killed')]
    wins = sum(1 for x in fin if x['status'] == 'winner')

    def when(x):
        sd = x.get('start_date')
        if not sd:
            return '—'
        a = datetime.date.fromisoformat(sd)
        b = datetime.date.fromisoformat(x['ended_at']) if x.get('ended_at') else a + datetime.timedelta(days=max(1, int(x.get('days') or 5)) - 1)
        f = lambda dt: dt.strftime('%b %-d')
        return f'{f(a)} – {f(b)}'

    def money(x):
        r = x.get('results')
        if not s.get('money') or not r or not (r.get('spend') or r.get('revenue')):
            return '<span class="mute">—</span>'
        v = r['profit']
        return f'<span class="{"pos" if v >= 0 else "neg"}">{"+" if v >= 0 else "−"}${abs(v):,.0f}</span>'

    rows = ''.join(
        f'<div class="it"><div><b>{e(x["name"])}</b>' + (f'<small>{e(names.get((x.get("assigned_to") or "").lower(), ""))}</small>' if s.get('who') else '')
        + f'</div><div><span class="st {x["status"]}">{LABEL[x["status"]]}</span></div><div>{when(x)}</div><div>{money(x)}</div></div>'
        for x in items) or '<div class="it"><div>No offers in the plan yet.</div></div>'
    upd = today().strftime('%b %-d, %Y')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Offer test plan · Palm Tree Media</title>
<style>:root{{--bg:#F4F4F5;--card:#fff;--fg:#111118;--fg2:#6B6B7B;--b:#E4E4E7}}*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 Inter,system-ui,-apple-system,sans-serif;padding:28px max(16px,env(safe-area-inset-left)) 60px max(16px,env(safe-area-inset-right))}}
.w{{max-width:920px;margin:0 auto}}.ban{{background:#111118;color:#fff;padding:20px 22px;display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:16px}}
.ban small{{color:#bbb}}.ls{{background:var(--card);border:1px solid var(--b)}}
.it{{display:grid;grid-template-columns:1.6fr 1fr 1fr 1fr;gap:10px;padding:14px 18px;border-bottom:1px solid var(--b);align-items:center}}.it:last-child{{border-bottom:0}}
.it small{{display:block;color:var(--fg2);font-size:12.5px}}.h{{font-size:12px;color:var(--fg2);text-transform:uppercase;letter-spacing:.05em}}
.st{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;padding:3px 7px;display:inline-block}}
.st.testing{{background:#DBEAFE;color:#1D4ED8}}.st.scheduled{{background:#F1F5F9;color:#475569}}.st.winner{{background:#DCFCE7;color:#166534}}.st.killed{{background:#FEE2E2;color:#991B1B}}.st.idea{{background:#FEF3C7;color:#92400E}}
.pos{{color:#16A34A;font-weight:700}}.neg{{color:#DC2626;font-weight:700}}.mute{{color:var(--fg2)}}p{{color:var(--fg2);font-size:13px}}
@media(max-width:600px){{.it{{grid-template-columns:1fr 1fr}}.it .h:nth-child(n+3){{display:none}}}}</style></head><body><div class="w">
<div class="ban"><div><b style="font-size:18px">Palm Tree Media · Offer test plan</b><br><small>Read-only · updates by itself · {upd}</small></div>
<div><b>{wins} winner{'' if wins == 1 else 's'}</b> <small>of {len(fin)} finished test{'' if len(fin) == 1 else 's'}</small></div></div>
<div class="ls"><div class="it"><span class="h">Offer</span><span class="h">Status</span><span class="h">When</span><span class="h">{'Result' if s.get('money') else ''}</span></div>{rows}</div>
<p>Result = commission minus ad spend, before other costs.</p></div></body></html>"""
