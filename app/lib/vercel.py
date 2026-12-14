"""Add a page's own domain to this Vercel project, so media buyers don't need a Vercel login.

Needs VERCEL_TOKEN (set by Vlad in Vercel). Optional VERCEL_PROJECT (default nutra-dashboard) and
VERCEL_TEAM (team slug, default vlad-raush). Only ever ADDS domains to this one project, adds the certificate TXT records,
asks for SSL certificates and reads status. Never deletes anything."""
import os, json, urllib.request, urllib.error, urllib.parse

API = 'https://api.vercel.com'


class VercelError(Exception):
    def __init__(self, status, code, message):
        super().__init__(f'{status} {code}: {message}')
        self.status, self.code, self.message = status, code, message


def configured():
    return bool(os.environ.get('VERCEL_TOKEN'))


def project():
    return os.environ.get('VERCEL_PROJECT') or 'nutra-dashboard'


def call(method, path, body=None):
    team = os.environ.get('VERCEL_TEAM') or 'vlad-raush'
    sep = '&' if '?' in path else '?'
    url = f'{API}{path}{sep}slug={urllib.parse.quote(team)}'
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': 'Bearer ' + os.environ.get('VERCEL_TOKEN', ''), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            err = (json.loads(e.read() or b'{}').get('error') or {})
        except Exception:
            err = {}
        raise VercelError(e.code, err.get('code') or '', err.get('message') or str(e)) from None


def root_of(d):
    p = d.split('.')
    return '.'.join(p[-2:]) if len(p) > 2 else d


def on_project(name):
    try:
        return call('GET', f'/v9/projects/{urllib.parse.quote(project())}/domains/{urllib.parse.quote(name)}')
    except VercelError as e:
        if e.status == 404:
            return None
        raise


def add(name):
    """Add one domain to the project. Already there = fine."""
    try:
        return call('POST', f'/v10/projects/{urllib.parse.quote(project())}/domains', {'name': name})
    except VercelError as e:
        if e.status == 409 or e.code == 'domain_already_in_use':
            have = on_project(name)
            if have:
                return have
            raise VercelError(409, e.code, f'{name} is already used by another Vercel project or account. Ask Vlad to remove it there first.')
        raise


def enable_zone(root):
    """Switch on Vercel DNS for the domain (the dashboard's 'Set up Vercel DNS'). Without it, Vercel's nameservers
    answer 'no such domain' and no SSL certificate can be made. Safe to repeat."""
    try:
        call('PATCH', f'/v3/domains/{urllib.parse.quote(root)}', {'op': 'update', 'zone': True})
        return True
    except VercelError as e:
        if e.status != 404:
            return False
    except Exception:
        return False
    try:  # not on the team yet: add it as an external domain with its DNS zone on
        call('POST', '/v7/domains', {'name': root, 'method': 'add', 'zone': True})
        return True
    except Exception:
        return False


def uses_vercel_ns(root):
    """True when the domain's nameservers are Vercel's (Namecheap step done), so Vercel DNS can answer the certificate check."""
    try:
        d = (call('GET', f'/v5/domains/{urllib.parse.quote(root)}') or {}).get('domain') or {}
    except Exception:
        return None
    ns = [str(x).lower().rstrip('.') for x in (d.get('nameservers') or [])]
    return bool(ns) and all(x.endswith('vercel-dns.com') for x in ns)


def cert_start(root):
    """Step 1 of the SSL certificate for root + *.root, exactly like Vercel's 'Pre-generate SSL Certificates' button:
    start the order, then add the 2 TXT records (_acme-challenge) it asks for to Vercel DNS. Returns {'ok', 'error'}."""
    doms = [root, '*.' + root]
    try:
        r = call('PATCH', '/v5/certs', {'op': 'startOrder', 'domains': doms}) or {}
        vals = []
        for c in r.get('challengesToResolve') or []:
            v = c.get('value') if isinstance(c, dict) else None
            if v and v not in vals:
                vals.append(v)
        for v in vals:
            call('POST', f'/v2/domains/{urllib.parse.quote(root)}/records',
                 {'type': 'TXT', 'name': '_acme-challenge', 'value': v, 'ttl': 60})
        return {'ok': True, 'records': len(vals)}
    except VercelError as e:
        return {'ok': False, 'error': f'{e.status} {e.code}: {e.message}'[:300]}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:300]}


def cert_finish(root):
    """Step 2 (20+ seconds after step 1, so the TXT records are live): Vercel checks them and issues the certificate."""
    try:
        r = call('PATCH', '/v5/certs', {'op': 'finalizeOrder', 'domains': [root, '*.' + root]}) or {}
        return {'ok': True, 'cert': r.get('uid') or ''}
    except VercelError as e:
        return {'ok': False, 'error': f'{e.status} {e.code}: {e.message}'[:300]}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:300]}


def cert_step(root, st, now):
    """Move the certificate one step forward. st = saved state {phase, at, err, cert}; returns the new state.
    phase '' -> 'started' (TXT records added) -> 'done' (certificate issued). Failed tries wait 15 min
    (Let's Encrypt allows only a few failed checks per hour); a finish that fails is retried twice on the same order."""
    st = dict(st or {})
    phase, at = st.get('phase') or '', float(st.get('at') or 0)
    if phase == 'started':
        if now - at < 20:
            return st
        r = cert_finish(root)
        if r['ok']:
            return {'phase': 'done', 'at': now, 'cert': r.get('cert', ''), 'err': ''}
        tries = int(st.get('tries') or 0) + 1
        if tries < 3:  # TXT records may still be spreading: same order, try again in ~1 min
            return {'phase': 'started', 'at': now + 40, 'tries': tries, 'err': r['error']}
        return {'phase': '', 'at': now, 'err': r['error']}
    if now - at < (86400 if phase == 'done' else 900):  # issued: never re-order within a day (Let's Encrypt limits)
        return st
    if uses_vercel_ns(root) is False:
        return {**st, 'at': now - 600, 'err': 'nameservers not on Vercel yet'}  # look again in ~5 min
    enable_zone(root)
    r = cert_start(root)
    if r['ok']:
        return {'phase': 'started', 'at': now, 'err': ''}
    return {'phase': '', 'at': now, 'err': r['error']}


def connect(domain):
    """Add example.com and *.example.com (covers www and every future subdomain)."""
    if not configured():
        return {'ok': False, 'error': 'Vercel is not linked yet: Vlad needs to add VERCEL_TOKEN in Vercel once.'}
    root = root_of(domain)
    added = []
    try:
        for n in (root, '*.' + root):
            add(n)
            added.append(n)
    except VercelError as e:
        msg = e.message if e.status in (400, 409) else (
            'Vercel says the token is not allowed. Vlad: make a new token for the vlad-raush team.' if e.status in (401, 403)
            else f'Vercel error ({e.status}). Try again in a minute.')
        return {'ok': False, 'error': msg, 'added': added}
    except Exception:
        return {'ok': False, 'error': 'Could not reach Vercel. Try again in a minute.', 'added': added}
    zone = enable_zone(root)
    return {'ok': True, 'added': added, 'zone': zone}


def status(domain):
    """Is the root domain on the project, and does Vercel see its DNS as correct?"""
    if not configured():
        return {'linked': False}
    root = root_of(domain)
    try:
        have = on_project(root)
        if not have:
            return {'linked': True, 'added': False}
        cfg = call('GET', f'/v6/domains/{urllib.parse.quote(root)}/config')
        return {'linked': True, 'added': True, 'dns_ok': not cfg.get('misconfigured', True), 'root': root}
    except Exception:
        return {'linked': True, 'added': None}
