"""Pages the team designs outside the dashboard (e.g. with Claude Code) and uploads as a .zip (kind 'upload').

Files live in table page_files. They are served on the page's OWN domain (live, with the Pixel, buy-link tracking and
heatmap added), and on the dashboard only as a sandboxed preview: uploaded JavaScript must never run on the dashboard's
own address, where it could act as the signed-in user.

Buy buttons: write href="{{BUY_URL}}" in the design (or link straight to the affiliate/checkout link). The server puts the
page's buy link in, and the tracking script adds the ad ID (tid / sub1 / ClickBank fields) to every buy link it finds."""
import io
import json
import posixpath
import re
import zipfile
from datetime import datetime, timezone

from . import db

SCHEMA = """
create table if not exists page_files (
  page_id text not null,
  path text not null,
  mime text not null,
  data bytea not null,
  size int not null,
  primary key (page_id, path)
);
"""

MAX_FILES = 300
MAX_TOTAL = 25_000_000  # unpacked
MAX_FILE = 4_000_000  # Vercel can't send responses over ~4.5 MB
TYPES = {
    'html': 'text/html; charset=utf-8', 'htm': 'text/html; charset=utf-8', 'css': 'text/css; charset=utf-8',
    'js': 'text/javascript; charset=utf-8', 'mjs': 'text/javascript; charset=utf-8', 'json': 'application/json',
    'txt': 'text/plain; charset=utf-8', 'xml': 'application/xml', 'svg': 'image/svg+xml', 'png': 'image/png',
    'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'gif': 'image/gif', 'webp': 'image/webp', 'avif': 'image/avif',
    'ico': 'image/x-icon', 'woff': 'font/woff', 'woff2': 'font/woff2', 'ttf': 'font/ttf', 'otf': 'font/otf',
    'mp4': 'video/mp4', 'webm': 'video/webm', 'mp3': 'audio/mpeg', 'webmanifest': 'application/manifest+json',
}
SKIP = re.compile(r'(^|/)(__MACOSX|\.DS_Store|Thumbs\.db|\.git|node_modules)(/|$)|(^|/)\._')
PATH_OK = re.compile(r'^[A-Za-z0-9._@+~ ()\-/]{1,200}$')

_ready = False


def setup():
    global _ready
    if not _ready:
        db.conn().execute(SCHEMA)
        _ready = True


def _mime(path):
    return TYPES.get(path.rsplit('.', 1)[-1].lower()) if '.' in path else None


def read_zip(raw):
    """Check a .zip and return {path: bytes}. Raises ValueError with a plain-English reason."""
    head = raw[:2048].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if not raw.startswith(b'PK') and head.startswith((b'<!doctype html', b'<html', b'<head', b'<!--', b'<meta', b'<body', b'<style', b'<title', b'<link', b'<script')):
        if len(raw) > MAX_FILE:  # one plain .html file (all CSS/JS inside it, images as links or data:)
            raise ValueError('The page is too big (over 4 MB).')
        return {'index.html': raw}, []
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValueError('Upload a .zip (folder with index.html) or a single .html file.')
    infos = [i for i in z.infolist() if not i.is_dir() and not SKIP.search(i.filename)]
    if not infos:
        raise ValueError('The .zip is empty.')
    if len(infos) > MAX_FILES:
        raise ValueError(f'Too many files ({len(infos)}). The limit is {MAX_FILES}.')
    if sum(i.file_size for i in infos) > MAX_TOTAL:
        raise ValueError('The site is too big when unzipped (over 25 MB). Shrink the images or host videos on YouTube/Vimeo.')
    names = [i.filename.replace('\\', '/') for i in infos]
    # Zipping a folder puts everything under "folder/": find index.html and use its folder as the root
    idx = sorted((n for n in names if posixpath.basename(n).lower() == 'index.html'), key=lambda n: n.count('/'))
    if not idx:
        raise ValueError('No index.html in the .zip. The main page must be called index.html.')
    root = posixpath.dirname(idx[0])
    out, skipped = {}, []
    for i, n in zip(infos, names):
        if root and not n.startswith(root + '/'):
            continue
        rel = n[len(root) + 1:] if root else n
        rel = posixpath.normpath(rel).lstrip('/')
        if rel.startswith('..') or not PATH_OK.match(rel):
            skipped.append(n)
            continue
        if not _mime(rel):
            skipped.append(n)
            continue
        if i.file_size > MAX_FILE:
            raise ValueError(f'{rel} is too big (over 4 MB). Shrink it, or host videos on YouTube/Vimeo.')
        try:
            data = z.read(i)
        except Exception:
            raise ValueError(f'{rel} could not be unpacked. The .zip may be broken or password-protected: zip the folder again.')
        if len(data) > MAX_FILE:
            raise ValueError(f'{rel} is too big (over 4 MB).')
        out[rel] = data
    if 'index.html' not in out:
        raise ValueError('No index.html in the .zip.')
    return out, skipped


def save(page_id, files):
    """Replace the page's files in one go."""
    setup()
    with db.conn().transaction():
        db.q('delete from page_files where page_id = %s', (page_id,))
        for path, data in files.items():
            db.q('insert into page_files (page_id, path, mime, data, size) values (%s, %s, %s, %s, %s)',
                 (page_id, path, _mime(path), data, len(data)))


def meta(files, skipped, by):
    title = ''
    m = re.search(rb'<title[^>]*>(.*?)</title>', files.get('index.html', b''), re.I | re.S)
    if m:
        title = re.sub(r'\s+', ' ', m.group(1).decode('utf-8', 'replace')).strip()[:120]
    html = b''.join(v for k, v in files.items() if k.endswith(('.html', '.htm', '.js', '.mjs')))
    return {'files': len(files), 'bytes': sum(len(v) for v in files.values()), 'title': title,
            'pages': sorted(k for k in files if k.endswith(('.html', '.htm')))[:20],
            'buy_tags': html.count(b'{{BUY_URL}}'), 'skipped': skipped[:20],
            'at': datetime.now(timezone.utc).isoformat(), 'by': by}


BUY_OK = re.compile(r'''^https://[A-Za-z0-9.-]+(/[^\s"'<>`\\]*)?$''')


def render_js(data, buy_url):
    """{{BUY_URL}} inside JavaScript (React/Vite builds draw their buttons from .js files)."""
    if buy_url and BUY_OK.match(buy_url) and b'{{BUY_URL}}' in data:
        return data.replace(b'{{BUY_URL}}', buy_url.encode())
    return data


def get_file(page_id, path):
    setup()
    path = posixpath.normpath(path or '').lstrip('/')
    if not path or path == '.':
        path = 'index.html'
    r = db.q1('select mime, data from page_files where page_id = %s and path = %s', (page_id, path))
    if not r and '.' not in posixpath.basename(path):  # pretty URLs: /about -> about.html or about/index.html
        r = db.q1('select mime, data from page_files where page_id = %s and path in (%s, %s) order by path limit 1',
                  (page_id, path + '.html', path.rstrip('/') + '/index.html'))
    return r


def delete(page_id):
    setup()
    db.q('delete from page_files where page_id = %s', (page_id,))


UP_TRACK = r"""<script>(function(){var hs=__HOSTS__,PAGE=__PAGE__,re=/(jvzoo\.com\/b\/|hop\.clickbank\.net|\.pay\.clickbank\.net|clkbank|digistore24\.com\/(redir|product)|buygoods\.com|everflow|hwaffiliate|wealthpay)/i;
var q=new URLSearchParams(location.search),u={};try{var s=JSON.parse(sessionStorage.getItem('pg_utm')||'null');if(s)u=s;}catch(e){}
['utm_source','utm_campaign','utm_content','fbclid'].forEach(function(k){if(q.get(k))u[k]=q.get(k);});try{sessionStorage.setItem('pg_utm',JSON.stringify(u));}catch(e){}
function isBuy(a){if(a.hasAttribute('data-bundle')||a.hasAttribute('data-buy'))return true;var h='';try{h=new URL(a.href,location.href).hostname.toLowerCase();}catch(e){}return hs.indexOf(h)>=0||re.test(a.href);}
function rw(l){try{var x=new URL(l.href,location.href),cb=/clickbank\.net$/i.test(x.hostname),ef=!cb&&(/everflow/i.test(x.hostname)||(x.searchParams.has('oid')&&x.searchParams.has('affid'))||x.searchParams.has('sub1')||/^\/[A-Za-z0-9]{5,10}\/[A-Za-z0-9]{5,10}\/?$/.test(x.pathname)),k=function(v){return String(v||'').replace(/[^A-Za-z0-9 _+-]/g,'').slice(0,100);};
if(u.utm_content&&!x.searchParams.get('tid'))x.searchParams.set('tid',cb?k(u.utm_content):u.utm_content);
if(cb){if(u.fbclid&&!x.searchParams.get('fbclid'))x.searchParams.set('fbclid',String(u.fbclid).slice(0,256));if(!x.searchParams.get('traffic_source'))x.searchParams.set('traffic_source','meta');
if(u.utm_content&&!x.searchParams.get('ad'))x.searchParams.set('ad',k(u.utm_content));if(u.utm_campaign&&!x.searchParams.get('campaign'))x.searchParams.set('campaign',k(u.utm_campaign));}
if(ef){var sp=function(n,v){if(v&&!x.searchParams.get(n))x.searchParams.set(n,k(v));};sp('sub1',u.utm_content);sp('sub2',u.utm_campaign);if(u.fbclid&&!x.searchParams.get('sub3'))x.searchParams.set('sub3',String(u.fbclid).slice(0,256));}
if(!cb&&!ef){['utm_source','utm_campaign','utm_content'].forEach(function(n){if(u[n]&&!x.searchParams.get(n))x.searchParams.set(n,String(u[n]).slice(0,200));});}l.href=x.toString();}catch(e){}}
function mark(){document.querySelectorAll('a[href]').forEach(function(a){if(!a.__nt&&isBuy(a)){a.__nt=1;if(!a.hasAttribute('data-bundle'))a.setAttribute('data-bundle',a.getAttribute('data-buy')||'1');rw(a);}});}
mark();document.addEventListener('DOMContentLoaded',mark);window.addEventListener('load',mark);
try{new MutationObserver(function(){clearTimeout(window.__ntm);window.__ntm=setTimeout(mark,150);}).observe(document.documentElement,{childList:true,subtree:true});}catch(e){}
var sent=false;function click(e){var l=e.target.closest&&e.target.closest('a[href]');if(!l||!isBuy(l))return;if(!l.__nt){l.__nt=1;l.setAttribute('data-bundle',l.getAttribute('data-buy')||'1');rw(l);}
if(window.fbq&&!window.__fbic){window.__fbic=1;try{fbq('track','InitiateCheckout');}catch(x){}}if(sent)return;sent=true;
try{navigator.sendBeacon('/api/public/page-click',JSON.stringify(Object.assign({page:PAGE,bundle:l.getAttribute('data-bundle'),href:l.href,variant:null},u)));}catch(x){}}
document.addEventListener('click',click,true);document.addEventListener('auxclick',click,true);})();</script>"""


def render(row, data, live, buy_url, pixel=None, heat_fn=None, preview_base=''):
    """Prepare one uploaded HTML file. live = on the page's own domain for a visitor (add tracking)."""
    h = data.decode('utf-8', 'replace')
    if buy_url and BUY_OK.match(buy_url):
        h = h.replace('{{BUY_URL}}', buy_url.replace('&', '&amp;'))
    if preview_base:  # dashboard preview lives under /p/<slug>/: point root-absolute links there
        h = re.sub(r'''(\s(?:src|href|action|poster)\s*=\s*["'])/(?!/)''', r'\1' + preview_base, h)
    if live:
        hosts = []
        for u in (buy_url, *((row.get('input') or {}).get('buy_links') or [])):
            m = re.match(r'https?://([^/:?#]+)', str(u or ''))
            if m and m.group(1).lower() not in hosts:
                hosts.append(m.group(1).lower())
        tail = UP_TRACK.replace('__HOSTS__', json.dumps(hosts)).replace('__PAGE__', json.dumps(row['id']))
        h, n = re.subn(r'</body>', lambda m: tail + m.group(0), h, count=1, flags=re.I)
        if not n:
            h += tail
        if '</head>' not in h and re.search(r'</head>', h, re.I):
            h = re.sub(r'</head>', '</head>', h, count=1, flags=re.I)  # the Pixel and heatmap helpers look for lowercase tags
        if '</body>' not in h and re.search(r'</body>', h, re.I):
            h = re.sub(r'</body>', '</body>', h, count=1, flags=re.I)
        if pixel:
            h = pixel(h)
        if heat_fn:
            h = heat_fn(h)
    return h.encode('utf-8')
