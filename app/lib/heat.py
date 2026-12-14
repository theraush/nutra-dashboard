"""Heatmaps for built pages: where visitors click and how far they scroll, per device (phone/desktop) and A/B version.

A small script on published pages (never for signed-in team members) sends one beacon when the visitor leaves/hides the page:
{page, v (A/B code), vid (random per visit), d ('m'|'d'), w (viewport width), h (page height), depth (max % of the page seen),
 clicks: [[x offset from page centre px, y px from top, label], ...]}.
Tables heat_visits (one row per visit, deepest scroll kept) and heat_clicks. No personal data: no IPs, no typed text."""
import json, random, re
from . import db

SCHEMA = """
create table if not exists heat_visits (
  vid text primary key, page_id text not null, variant text, device text not null, depth smallint not null default 0,
  height integer, at timestamptz not null default now());
create index if not exists heat_visits_page on heat_visits (page_id, at);
create table if not exists heat_clicks (
  id bigserial primary key, page_id text not null, vid text, variant text, device text not null,
  x integer not null, y integer not null, h integer, label text, at timestamptz not null default now());
create index if not exists heat_clicks_page on heat_clicks (page_id, at);
"""
_ready = False
MAX_CLICKS = 40          # per visit
MAX_NEW_VISITS = 3000    # per page per 10 minutes (stops junk floods)
KEEP_DAYS = 120

HEAT_JS = r"""<script>(function(){try{if(/[?&]notrack=1/.test(location.search))localStorage.setItem('nt_notrack','1');if(localStorage.getItem('nt_notrack')==='1')return;}catch(e){}
try{var P=__PAGE__,vid=Math.random().toString(36).slice(2)+Date.now().toString(36),q=[],n=0,depth=0,
sent=-1,dev=function(){return innerWidth<768?'m':'d'},H=function(){var b=document.body,d=document.documentElement;return Math.max(b.scrollHeight,d.scrollHeight)},
sc=function(){var p=Math.round((scrollY+innerHeight)/H()*100);if(p>depth)depth=Math.min(100,p)};
addEventListener('scroll',sc,{passive:true});sc();
document.addEventListener('click',function(e){if(n>=__MAX__)return;n++;var t=e.target&&e.target.closest?e.target.closest('a,button,[data-bundle],img,h1,h2,h3,summary,label,li,p'):null,
l='';if(t){var b=t.getAttribute('data-bundle');l=(b?'Bundle '+b:t.tagName==='IMG'?'Image':t.tagName==='A'?'Link: ':'')+(t.tagName==='IMG'?'':(t.innerText||'').replace(/\s+/g,' ').trim().slice(0,50));}
q.push([Math.round(e.pageX-document.documentElement.clientWidth/2),Math.round(e.pageY),l]);},true);
var send=function(){sc();if(!q.length&&depth<=sent)return;sent=depth;try{navigator.sendBeacon('/api/public/heat',JSON.stringify({page:P,v:window.__AB||null,vid:vid,d:dev(),w:innerWidth,h:H(),depth:depth,clicks:q}));q=[];}catch(e){}};
addEventListener('pagehide',send);document.addEventListener('visibilitychange',function(){if(document.visibilityState==='hidden')send();});
}catch(e){}})();</script>"""


def setup():
    global _ready
    if not _ready:
        db.conn().execute(SCHEMA)
        _ready = True


def script(page_id):
    return HEAT_JS.replace('__PAGE__', json.dumps(page_id)).replace('__MAX__', str(MAX_CLICKS))


def with_heat(html_, page_id):
    tag = script(page_id)
    return html_.replace('</body>', tag + '</body>', 1) if '</body>' in html_ else html_ + tag


def record(d, row):
    """Store one beacon. row = the published page."""
    setup()
    vid = str(d.get('vid') or '')[:40]
    if not re.fullmatch(r'[a-z0-9]{6,40}', vid):
        return
    dev = 'm' if d.get('d') == 'm' else 'd'
    v = str(d.get('v') or '')
    t = row.get('test') or {}
    v = v if (t.get('id') and re.fullmatch(r'[0-9a-f]{4}[AB]', v) and v[:4] == t.get('id')) else None
    if not db.q1('select 1 as x from heat_visits where vid = %s', (vid,)):
        recent = (db.q1("select count(*)::int as n from heat_visits where page_id = %s and at > now() - interval '10 minutes'", (row['id'],)) or {}).get('n') or 0
        if recent >= MAX_NEW_VISITS:
            return
    try:
        depth = max(0, min(100, int(d.get('depth') or 0)))
        h = max(0, min(200000, int(d.get('h') or 0)))
    except (TypeError, ValueError):
        return
    db.q("""insert into heat_visits (vid, page_id, variant, device, depth, height) values (%s,%s,%s,%s,%s,%s)
            on conflict (vid) do update set depth = greatest(heat_visits.depth, excluded.depth), height = excluded.height""",
         (vid, row['id'], v, dev, depth, h or None))
    clicks = d.get('clicks') if isinstance(d.get('clicks'), list) else []
    have = (db.q1('select count(*)::int as n from heat_clicks where vid = %s', (vid,)) or {}).get('n') or 0
    rows = []
    for c in clicks[:max(0, MAX_CLICKS - have)]:
        try:
            x, y = int(c[0]), int(c[1])
        except (TypeError, ValueError, IndexError):
            continue
        if abs(x) > 5000 or not 0 <= y <= 200000:
            continue
        label = re.sub(r'\s+', ' ', str(c[2] if len(c) > 2 else '') or '').replace('\x00', '')[:60] or None
        rows.append((row['id'], vid, v, dev, x, y, h or None, label))
    if rows:
        db.q('insert into heat_clicks (page_id, vid, variant, device, x, y, h, label) values '
             + ','.join(['(%s,%s,%s,%s,%s,%s,%s,%s)'] * len(rows)), tuple(v for r in rows for v in r))
    if random.random() < 0.01:
        db.q(f"delete from heat_clicks where at < now() - interval '{KEEP_DAYS} days'")
        db.q(f"delete from heat_visits where at < now() - interval '{KEEP_DAYS} days'")


def data(page_id, device='m', version='all', days=30):
    """What the dashboard draws: clicks (as share of page height), scroll reach per 5%, top clicked things."""
    setup()
    dev = 'm' if device == 'm' else 'd'
    days = max(1, min(KEEP_DAYS, int(days or 30)))
    cond, args = 'page_id = %s and device = %s and at > now() - make_interval(days => %s)', [page_id, dev, days]
    if version in ('A', 'B'):
        cond += ' and right(variant, 1) = %s'
        args.append(version)
    visits = (db.q1(f'select count(*)::int as n from heat_visits where {cond}', tuple(args)) or {}).get('n') or 0
    reach = []
    if visits:
        rows = db.q(f'select depth from heat_visits where {cond}', tuple(args))
        ds = [r['depth'] for r in rows]
        reach = [round(sum(1 for d in ds if d >= p) / len(ds) * 100, 1) for p in range(0, 101, 5)]
    pts = db.q(f"""select x, case when h > 0 then round(y::numeric / h, 4)::float else null end as yr, y
                   from heat_clicks where {cond} order by at desc limit 20000""", tuple(args))
    top = db.q(f"""select coalesce(label, '(blank area)') as label, count(*)::int as n from heat_clicks where {cond}
                   group by 1 order by 2 desc limit 12""", tuple(args))
    total = (db.q1(f'select count(*)::int as n from heat_clicks where {cond}', tuple(args)) or {}).get('n') or 0
    return {'visits': visits, 'clicks_total': total, 'reach': reach,
            'clicks': [[p['x'], p['yr'] if p['yr'] is not None else None, p['y']] for p in pts], 'top': top,
            'device': dev, 'version': version if version in ('A', 'B') else 'all', 'days': days}
