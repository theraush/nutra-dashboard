# NUTRA dashboard — notes for Claude

Owner: Master V (Vlad Raush, Scale Calls LLC). Explain things simply; he is a media buyer, not a developer.

## What this is
A dashboard for JVZoo affiliate nutra offers run with Meta ads: Wellness Notes (Synaptril), NeuroSharp, Glpatches.
Live at **https://nutra.palmtreemedia.co** (Vercel project `nutra-dashboard`, team vlad-raush; also
https://nutra-dashboard-taupe.vercel.app). Pushing to `main` deploys automatically.

## Layout
- `app/` — **the live app** (Vercel root directory). Python, one WSGI function, Postgres (Neon).
  - `api/index.py` — router: login/setup/invite pages, `/api/db` (Settings documents), postbacks, `/api/cron`, import, health.
  - `lib/sync.py` — the hourly job: Meta numbers + postback events → `snapshot`, then budget pauses, pause rules, alerts.
  - `lib/engine.py` — the maths (merging data, budget alerts, pause rules, offer check, new-ads alerts).
  - `lib/meta.py` — Meta Graph API with `META_TOKEN` (system user). `lib/postback.py`, `lib/auth.py`, `lib/notify.py`, `lib/db.py`.
  - `lib/pages.py`, `lib/agent.py`, `lib/advertorial.py`, `lib/images.py` — the **Pages** tab: Claude (Managed Agents API,
    `ANTHROPIC_API_KEY`) researches a product and posts page content JSON to `/api/agent/<page>/...` (per-page token); the server
    renders it with the advertorial template and hosts it at `/p/<slug>`. Images via OpenAI (`OPENAI_API_KEY`, optional).
    Skills come from the private repo in `SKILLS_REPO` (+ `SKILLS_GITHUB_TOKEN`), else the built-in brief in `lib/pages.py`.
  - `lib/infoad.py` (+ `lib/infoad.css`) — the **Information advertorial** page type (kind `info`, design = /demo/info-advertorial-v4):
    Claude sends data, the server draws the animated figures (loop, before_after, product, cost, ingredients) for desktop and phone.
    **Design is LOCKED (Vlad approved v4, Nov 2026): AI photo of someone using the product above the fold (clock drawing
    moves into Change #1; clock is the fallback when there's no photo), product photos in bundle cards.** It's the default page type. Don't change the look,
    colours, fonts or section order without asking him; content/bug fixes are fine.
    Hide parts: `pages.hidden` (ids from `infoad.sections(content)`: hero, clock, intro, preview, buybox, why, c<i>, c<i>f<j>, easy,
    reviews, faq, cta, bio), page act `/hidden`, checklist in the Studio Write step. Bundles/offer can't be hidden.
  - `lib/scout.py` — **Offer Scout** tab (sidebar, after Budgets): paste an offer link, Claude (Managed Agents, its own agent in kv
    `_system/scout_agent`) reads the offer + checkout, searches competitor ads in Gethookd and reviews, and POSTs a scorecard to
    `/api/agent/<sc_id>/result` (8 categories → /100; unknown payout caps it at 65; Go 80+ / Conditions 65–79 / Pass). Gethookd is
    only reached through the server proxy `/api/agent/<sc_id>/gethookd` (`GETHOOKD_API_KEY` stays in Vercel; read-only paths, 15 calls
    per check). Table `scouts`. UI API `/api/scouts` (list/create) and `/api/scouts/<id>/recheck|archive|restore|stop|retry|delete`.
    "Start test" opens Pages → new page prefilled (url, name, network, buy links, notes = `scout.page_notes`) and links `scouts.page_id`.
    Style is square on purpose (Vlad: no pill/rounded buttons or badges); help panel EN/RU.
  - `lib/plan.py` — **Test Plan** tab (sidebar, after Offer Scout): table `plan_items` (idea → scheduled → testing → winner | killed;
    buyer, start date, budget, days, kill rule, angles). API `/api/plan` (GET; POST op create|update|delete|share). Buyers edit only items
    assigned to/created by them; delete + share = admin. Auto: linked page published → testing; its offer archived → killed. Results from
    the page's `offer_key` (snapshot / History summary). Partner link `/plan/<token>` (kv `private/plan_share` {token,on,money,who}), read-only
    server-rendered. Offer Scout "Add to Test Plan"; card "Build the page →" prefills Pages and links `plan_id`.
  - `lib/netapps.py` — **Networks** tab (sidebar, after Test Plan): every affiliate network we applied to. Table `net_apps`
    (name, kind, login_url, login = which email (never a password), status, status_at, next_step, contact, notes, top ★). Statuses → groups:
    approved/active = ok; reply/confirm/unfinished/noemail = us; waiting = them; denied = no; skipped = off. API `/api/networks`
    (GET any signed-in; POST op create|update|delete = owner/admin only). Seeded once (kv `_system/netapps_seeded`) with the Dec 14, 2026 list.
    Repo is public: no personal emails/handles in the seed; they're added in the tab.
  - `lib/heat.py` — **Heatmap** (Studio Grow step "Heatmap"): published pages (never for signed-in team) get `HEAT_JS`, which sends one
    beacon on pagehide/hidden to `/api/public/heat` (also on custom domains): visit id, device m|d, A/B code, max scroll %, up to 40 clicks
    (x = px from page centre, y px, page height, short label). Tables `heat_visits` (deepest scroll per visit) and `heat_clicks`; kept 120 days.
    Read via page act `/api/pages/<id>/heat` (POST {device, v: all|A|B, days}, any signed-in role). UI draws it over an iframe of `/p/<slug>?v=`.
  - `lib/upload.py` — **Own designs** (page kind `upload`, Dec 2026): Pages → new page step 3 "Upload my own design" posts a .zip
    (index.html + assets, ≤4 MB, made e.g. with Claude Code) to `/api/pages/upload`; re-upload = page act `/files` (raw zip body).
    Files in table `page_files`. Served LIVE only on the page's own domain (any path; pixel + MARK_JS + infoad.TRACK + heatmap injected,
    `{{BUY_URL}}` replaced by the buy link); on the dashboard only as a preview at `/p/<slug>/…` with `Content-Security-Policy: sandbox`
    (uploaded JS must never run on the dashboard origin). Go live requires a domain. Claude acts (changes, heroes, abtest, hidden) are blocked.
    Studio steps for uploads = `PS_UP` (Product, Your design, Buy link, Ad account, Domain, Go live).
  - `lib/history.py` — **History** tab: archiving a product pauses its active campaigns, sets `offers.status='archived'`
    (hidden everywhere) and freezes a summary in kv `history/<key>`. Restore sets it active again (ads stay paused).
  - `lib/abtest.py` — **copy A/B tests** on built pages: Claude writes version B (`/api/agent/<page>/variant`), `/p/<slug>`
    splits 50/50 with a sticky cookie, tid gets `~<test><A|B>` (postback strips it into `events.variant`), views in `ab_stats`.
    Hourly sync auto-picks a winner (7+ days, 500+ views each, 95%) when the page has auto on.
  - `lib/heroes.py` — **hero photo options**: Claude casts 5/10 different audience-matched photos, checks each, posts good ones
    to `/api/agent/<page>/hero_option`; the team picks one (`Use this`) or A/B tests 1–2 of them. Audience comes from the new-page form.
    Engines: OpenAI (newest gpt-image model the key has) or Higgsfield SOUL V2 (`HF_API_KEY_ID`/`HF_API_KEY_SECRET`) + OpenAI edit that
    places the real product into the SOUL photo; "mix" alternates.
  - **Custom domains**: `pages.domain` (e.g. brain.example.com). On a non-dashboard Host the router serves only that page at `/`,
    its `/u/` images, tracking beacons and `/api/public/domain-check`; everything else 404s.
    `lib/vercel.py` + page act `domain_connect`: adds `root` and `*.root` to the Vercel project with `VERCEL_TOKEN`
    (optional `VERCEL_PROJECT`, `VERCEL_TEAM`), so buyers don't need a Vercel login. It also switches on the Vercel DNS zone
    (`PATCH /v3/domains {zone:true}`) and, from Check connection once DNS is OK, makes the SSL cert like Vercel's "Pre-generate" button (`vercel.cert_step`, state in kv `_system/vercel_fix/<root>`):
    once nameservers are `*.vercel-dns.com`: `PATCH /v5/certs {op:startOrder}` → add the 2 TXT `_acme-challenge` records
    (`POST /v2/domains/<root>/records`) → 20s+ later `PATCH /v5/certs {op:finalizeOrder}`. Failed tries wait 15 min (Let's Encrypt limits).
    `lib/domwatch.py` (run first in every hourly sync): daily read-only Vercel key check; checks every page domain in parallel, keeps
    cert_step moving, alerts once (notify) when a domain is stuck 1 hour / opens again; state kv `_system/domain_watch`; red box on
    Pages/Overview from `/api/pages` → `domain_alerts`.
    (`POST /v8/certs` alone does NOT work for new domains: "DNS zone not enabled… Cannot solve dns-01".) It only ADDS; never delete there. Vlad points Namecheap nameservers
    to Vercel and adds `example.com` + `*.example.com` in Vercel Domains (steps shown in the page's "Your own domain" box).
  - **Page Studio** (Pages tab detail): one step per screen — Product, Audience, Write, Hero photo, Buy link, Domain, Go live, then
    Grow: Split test (what → B → check & start) and Results; live preview on the right. "Classic view" link keeps the old one-page view.
    New page = 3 steps (Product, Audience, Style & build). Endpoints: `/api/pages/<id>/audience`, `/buy_link`; public() has `headline`, `buy_url`.
  - **Left sidebar** (Nov 2026, Zentra look): the old top bar is styled as a fixed left sidebar (≥861px) / bottom bar (phone).
    Home = Overview. Pages lists pages; the open page's steps are nested under it (`window.psSteps`, `psGoExt`).
  - `lib/accounts.py` — **Ad accounts**: extra Facebook connections (system-user tokens, kv `private/meta/conns`), account→connection
    map (`private/meta/accounts`); `meta.using(acct)` picks the right token. Offer→account = `offers.ad_account_id`; page→offer =
    `pages.offer_key` (studio step "Ad account", `/api/pages/<id>/offer`). API: `/api/accounts` (GET, POST op connect|remove|map|refresh).
  - **Гайд** (Russian how-to for Alex): content `app/guide/ru.json` (chapters → steps with `go: {tab, page, step, sel}`),
    served only by `/api/guide` to emails in kv `config/guide.emails` (default propaganda.tae@gmail.com) + owner preview;
    progress in kv `private/guide/<hash>`. UI = sidebar item "Гайд", checklist, "Показать" spotlight + tour.
  - **Updates** tab (sidebar, red dot until seen): `app/guide/updates.json` (newest first; en + `ru_t`/`ru_d` for Alex; tag new|better|fix)
    + posts by owner/editors in kv `updates/custom`; seen ids per user in kv `private/updates_seen/<hash>`. API `/api/updates`, `/seen`, `/post`.
    **With every change people will notice, add an entry to `app/guide/updates.json` in the same commit.**
  - **Roles** (Dec 2026, `auth.role_of`/`is_admin`/`can_work`): owner > admin > buyer (media buyer; old stored "editor" = buyer) > viewer.
    Buyers build pages/scouts/rules but change only pages with `pages.assigned_to` = their email (`pages.owns`) and rules with `createdBy` = them;
    they never delete, archive (`/api/history` op archive → request in kv `config/archive_requests`), manage team, offers or networks,
    or see `private/*`. Ad accounts: buyers may connect their own Business Managers, link accounts to offers of pages assigned to them,
    and remove only connections they added (`added_by`); admins do everything. Pages made before roles were backfilled to the owner; admins reassign via `/api/pages/<id>/assign`.
    Activity log: `lib/activity.py` → kv `private/activity` {items}, admin-only `/api/activity`, Settings → Activity.
    kv docs listed by `/api/db` op all must be objects (lists are skipped).
  - `static/dashboard.html` — the page. `static/shim.js` gives it `window.claude.use('db'|'user')` backed by `/api/db`.
  - `app/README.md` — env vars and routes.
- `dashboard.html` (repo root) — same page, used by the old Claude artifact. **After editing the page, copy it to
  `app/static/dashboard.html`** (they must stay identical). Hosted-only behaviour sits behind `window.NUTRA_HOSTED`.
- `update.py`, `index.html` — the retired Claude-artifact pipeline. Leave alone unless asked.
- `.github/workflows/hourly-sync.yml` — calls `/api/cron` every hour (Vercel free plan only allows a daily cron).
  `/api/cron` runs at most once per 25 min for anonymous callers; signed-in editors can force it ("Sync now").

## Hard rules
- **Meta: only ever PAUSE.** Never activate, create, delete or change budgets/targeting/creatives. `meta.pause()` is the only write.
- Never handle secrets: don't print, copy, commit or type passwords, tokens or the postback key. Env vars
  (`META_TOKEN`, `POSTBACK_KEYS`, `DATABASE_URL`, `OWNER_EMAIL`, …) are set by Vlad in Vercel. The repo is **public**.
- Facebook/Meta browser work happens in his **Dolphin** browser, not other browsers.
- Don't change JVZoo postbacks, DNS (Namecheap) or landing pages without asking.
- Landing pages are separate Lovable projects (wellnestnotes.com, vitalroutinedaily.com, everydaywellnesspicks.com);
  they forward clicks and JVZoo postbacks to `https://nutra.palmtreemedia.co/api/public/postback`.

## Working on it
- **Before every push (Vlad, Dec 2026): (1) run `tests/smoke.py` against a local throwaway Postgres — it calls every screen/API for
  every role and fails on any server error; add a line to it for every new endpoint or SQL query; (2) launch a separate reviewer
  agent on the diff (SQL columns exist, imports, JS scope, nothing that blocks users) and fix what it finds.** CI (`.github/workflows/smoke.yml`)
  runs the same checks on every push; a red X on GitHub means something broke — fix it right away.
- Test locally against a throwaway Postgres: `DATABASE_URL=... OWNER_EMAIL=... python -c "..."` with `wsgiref`
  serving `api/index.py:app`; mock `lib.meta` functions instead of calling Meta.
- Check pages at phone width (390px) too — no horizontal scroll.
- Keep commits small; Vercel deploys each push to `main`. Verify with `https://nutra.palmtreemedia.co/api/health`.
- Data that matters lives in Postgres tables `offers`, `events`, `notes`, `budget_events`, `snapshot` and the `kv`
  table (Settings: `rules/*`, `offers/*`, `team/*`, `networks/*`, `config/*`, `log/recent`, `private/postback`).
  Never wipe or rebuild these.
