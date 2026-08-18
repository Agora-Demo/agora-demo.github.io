# Agora: Assembly Flask Rewrite

**Status:** Implemented on branch `flask-rewrite` (see §10) · **Date:** 2026-08-18 · **Owner:** Web team

The team has chosen the **Assembly** design ([designs/assembly.html](../designs/assembly.html) — Swiss-minimalist manifesto, Archivo type, near-black `#0f0f0f` on off-white `#fbfbf9`, volt blue `#003399`). This plan turns that static proposal into a real website: a Python/Flask application with an authenticated backend where the team writes articles in **Markdown** (with live preview), can **add, edit, collaborate on, and delete** them, **upload images** straight into the editor, and **embed interactive charts by writing just the datapoints**. The public site additionally gets an **opt-in members page** (mock-up: [designs/members.html](../designs/members.html)). The old Jekyll codebase is removed at the end. The app deploys on **Atlasflow** and uses an **externally hosted PostgreSQL** database.

---

## 1. What "Atlasflow-compatible" means concretely

Sourced from [atlasflow.com/llms.txt](https://atlasflow.com/llms.txt) and the linked docs ([deployments](https://atlasflow.com/docs/deployments.md), [getting started](https://atlasflow.com/docs/getting-started.md), [machines](https://atlasflow.com/docs/machines.md)). These are the constraints the app must satisfy:

| Atlasflow behavior | Consequence for us |
| --- | --- |
| If a `Dockerfile` exists, **it is the entire build definition** (otherwise Railpack auto-detects). | One multi-stage `Dockerfile` at the repo root fully defines the build. No other CI needed. |
| Push-to-deploy: a project links one GitHub repo; the `production` environment tracks `main`; up to 9 more environments track other branches. | Keep `main` always deployable. Add a `staging` environment tracking the rewrite branch so the team can review before merge. |
| A deployment takes traffic **only after its health check passes**: probes `http://<vm>:<port><path>`, **port defaults to 3000**, path defaults to `/`, every 15 s with a 5 s timeout, any `2xx` is healthy, 3 consecutive failures = unhealthy. A failed deployment never takes traffic; the previous one keeps serving. | Gunicorn binds `0.0.0.0:${PORT:-3000}`. Provide a fast `/healthz` (and make sure `/` answers `2xx` in well under 5 s). Rollouts are zero-downtime for free — but see the migration rule below. |
| Old and new revisions overlap during rollout; env supports 1–3 replicas. | The app must be **stateless**: no durable data on local disk, sessions in signed cookies, all durable state in the external database. DB migrations must be **backward compatible** (additive first; destructive changes in a later deploy). |
| Runtime env vars are injected into the VM (names `^[A-Z_][A-Z0-9_]*$`, ≤ 100, encrypted at rest). Build vars exist separately. | Pure 12-factor config: everything (DB URL, secret key, site URL) via env vars set in the Atlasflow dashboard. No secrets in the repo. |
| Logs are read via `atlasflow deployments logs` (runtime and `--type build`). | Log to stdout/stderr only. No log files. |
| URLs: `{project}-{workspace}.atlasflow.dev`; custom domains via CNAME/A records with managed TLS. | `SITE_URL` env var drives canonical URLs, feeds, and sitemap — never hardcode a hostname. |
| Atlasflow has **no managed database product**. Machines exist but their root filesystem is explicitly ephemeral ("keep durable state elsewhere"). | The database must be an external managed Postgres — which matches the requirement anyway. See §7. |

> The current `Dockerfile` already targets Atlasflow (it notes `PORT=3000` injection); we replace its Jekyll/nginx stages with a Python/gunicorn image and keep the same runtime contract.

---

## 2. Target architecture

**Stack:** Python 3.12 · Flask 3 (application factory + blueprints) · SQLAlchemy 2 + Flask-Migrate (Alembic) · PostgreSQL via `psycopg` · Flask-Login + Flask-WTF (auth, CSRF) · `markdown-it-py` for CommonMark rendering + `nh3` for HTML sanitization · Pillow for image processing · **Chart.js** (self-hosted, pinned) for interactive charts · gunicorn · Tailwind CSS compiled at build time with the standalone CLI (the design currently uses the CDN script, which is not for production).

**One Markdown pipeline.** A single `render_markdown()` function (parse → custom fence extensions → render → sanitize) is used by the live preview endpoint, the publish step, and the import script — so the preview is exactly what readers get. The pipeline handles two custom constructs: uploaded images referenced as normal Markdown images, and ` ```chart ` fenced blocks that turn datapoints into interactive figures (see §5).

**Repository layout after the rewrite:**

```
app/
  __init__.py          # create_app() factory
  config.py            # env-driven config
  extensions.py        # db, migrate, login_manager, csrf
  models.py
  markdown.py          # render + sanitize pipeline
  blueprints/
    public/            # home, dispatches, categories, feeds
    admin/             # dashboard, editor, users
    auth/              # login/logout
  templates/           # base.html derived from designs/assembly.html
  static/              # compiled CSS, minimal JS, images
migrations/
scripts/
  import_jekyll_posts.py
tailwind/              # input.css, tailwind.config.js (near/off/volt tokens, Archivo)
tests/
plans/
Dockerfile
docker-compose.yml     # local dev: web + postgres:16
pyproject.toml
README.md
```

---

## 3. Data model

- **users** — id, email (unique), name, password_hash (argon2), role (`admin` / `editor` / `author`), active, created_at.
- **articles** — id, slug (unique), title, excerpt, body_markdown, body_html (rendered on publish), category_id, author_id, status (`draft` / `in_review` / `published`), featured, thumbnail_id (FK → media), legacy_url (for 301 redirects from Jekyll permalinks), published_at, created_at, updated_at, updated_by, current_version.
- **article_revisions** — id, article_id, version, title, body_markdown, edited_by, created_at. Every save appends a revision; any revision can be restored.
- **categories** — id, name, slug.
- **media** — id, filename, mime type, byte_size, width/height, sha256 (dedupe), original bytes plus resized variants, uploaded_by, created_at. Stored in Postgres behind a small storage interface (see §5).
- **member_profiles** — user_id (1:1 with users), display_name (real name **or an alias** — free text, never defaulted from the account), public_role (free text like "Chapter lead · Harrisburg", deliberately separate from the system role), bio_markdown (background text through the same Markdown pipeline; inline formatting and links only, no images/charts), photo_id (FK → media, optional — a typographic monogram stands in), links (JSONB list of up to five `{label, url}` pairs for website/social links), listed (**default false**), updated_at.

**Collaboration model** (this is what "collaborate" means in v1):

- Shared workspace: everyone sees all articles; drafts show who created them and who last touched them.
- Roles: **admin** (everything, incl. user management and deletes), **editor** (create/edit/publish anything), **author** (create and edit own drafts, submit for review).
- Workflow: `draft → in_review → published`, with an activity trail via revisions ("edited by Jane, 14:02").
- Conflict protection via optimistic locking: the editor form carries `current_version`; if someone else saved in the meantime, the save is rejected with a "reload and compare" notice instead of silently overwriting their work.

**Members page (opt-in, off by default):**

- `/members/` lists only profiles with `listed = true` on an active account; deactivating an account unlists it immediately. Everything shown — photo, display name or alias, role text, background, links — is written by the member themselves.
- Each user edits their own profile at `/admin/profile` and flips the listing toggle there. Nobody else can turn a listing **on** — not even admins. Admins can turn one **off** (moderation) and that's it.
- Profile photos go through the same media pipeline as article images (§5); a profile without a photo renders as a typographic monogram tile, so a photo is never required to be listed.
- **Website and social links:** up to five per profile, each a free-text label plus URL ("Website", "Bluesky", "Mastodon", …). Validated to `https://` at save (no other schemes). Rendered as small uppercase text links with the ↗ mark — no icon set, matching the typography-driven design — and marked `rel="me nofollow noopener"`: `nofollow` keeps the directory from becoming an SEO target, and `rel="me"` lets Mastodon-style profile verification work out of the box. Links are optional, like everything else on the card.
- Approved mock-up: [designs/members.html](../designs/members.html) — hairline-ruled card grid, grayscale portraits, monogram tiles for alias/no-photo members, per-card link rows, role-filter row, and the "off by default" explainer strip.

---

## 4. Routes

**Public (Assembly design):**

| Route | Content |
| --- | --- |
| `/` | The Assembly page: manifesto hero, beliefs, work, numbers, **Dispatches** section fed by the 6 latest published articles (replacing the Jekyll Liquid loop), join footer. |
| `/dispatches/` | Full paginated article index in the same ruled-list style. |
| `/dispatches/<slug>/` | Article page: new template extrapolated from the design system — oversized typographic headline, date/category meta row, volt accents, prose styles for the rendered Markdown. |
| `/category/<slug>/` | Filtered index. |
| `/members/` | Opt-in member directory (photo or monogram, name or alias, role, background, website/social links), paginated with a role filter — per the mock-up in `designs/members.html`. |
| `/media/<id>/<filename>` | Uploaded images (variant chosen via query param), served with immutable cache headers and ETags. |
| `/feed.xml`, `/sitemap.xml`, `/robots.txt` | Generated dynamically from the DB (replaces the static/Jekyll versions). |
| `/healthz` | Cheap `200 OK` for the Atlasflow health probe. |
| Old Jekyll permalinks `/:year/:month/:day/:title/` | `301` to `/dispatches/<slug>/` via the stored `legacy_url`. |

**Backend (login required, CSRF-protected):**

| Route | Content |
| --- | --- |
| `/admin/` | Dashboard: drafts, recently edited, in-review queue. |
| `/admin/articles` | List with status/category/author filters. |
| `/admin/articles/new`, `/admin/articles/<id>/edit` | Split-pane Markdown editor: textarea left, **live preview** right (debounced POST to the preview endpoint). Drag-and-drop or paste an image to upload it and insert the snippet at the cursor; ` ```chart ` blocks render as live charts in the preview. Save = new revision; Publish = render + set `published_at`. |
| `POST /admin/api/preview` | Markdown in → sanitized HTML out (same pipeline as publish; the preview pane re-initializes charts after each render). |
| `/admin/media` | Media library: upload, browse, search, re-copy Markdown snippets, delete (blocked with a warning while an article still references the image). |
| `POST /admin/api/media` | Upload endpoint used by the library and by editor drag-drop/paste; returns the `![alt](/media/…)` snippet. |
| `/admin/articles/<id>/revisions` | History with diff and one-click restore. |
| Delete | Soft delete to trash (any editor), permanent purge (admin only). |
| `/admin/profile` | Own member profile: photo, display name or alias, role text, background (Markdown with preview), up to five website/social links, and the **listing toggle** (off by default). |
| `/admin/users` | Admin-only: invite/deactivate users, assign roles; can unlist a member profile but never list one. |
| `/admin/login`, `/admin/logout` | Session auth, rate-limited login. |

---

## 5. Images and interactive charts

### Image uploads

- **Storage:** media lives in the external Postgres (`media` table: original bytes plus resized variants), served through `GET /media/<id>/<filename>` with immutable cache headers and ETags. Rationale: the Atlasflow filesystem is ephemeral, and at blog scale (hundreds of images) Postgres keeps everything in the one external service we already back up. The storage layer is a small interface (`save / open / delete`), so an S3-compatible driver (Cloudflare R2, S3, Supabase Storage) can replace it later without touching any caller.
- **Upload flow:** drag-and-drop or paste into the editor (or upload in `/admin/media`) → the server validates the content type by sniffing magic bytes (never trusting the extension), strips EXIF metadata, deduplicates by SHA-256, and generates variants with Pillow (thumbnail ~400 px, content width ~800 px, hero ~1600 px, original kept) → responds with a ready `![alt text](/media/…)` snippet inserted at the cursor.
- **Media library** at `/admin/media`: browse, search, re-copy snippets, delete — deletion is blocked with a warning while any article body or thumbnail still references the image.
- **Thumbnails:** the article form gets a picker over the same library (`articles.thumbnail_id`), replacing the old front-matter path.
- Upload size is capped by `MAX_UPLOAD_MB` (default 10). Allowed types in v1: JPEG, PNG, WebP, GIF, SVG (SVG is sanitized before storage since it can carry scripts).

### Charts from datapoints

Writers embed a fenced block containing only data — no JavaScript:

````markdown
```chart
type: line
title: Members by year
x: [2022, 2023, 2024, 2025]
series:
  - name: Members
    data: [96000, 143000, 198000, 241000]
```
````

- The Markdown pipeline recognizes ` ```chart ` fences, parses the YAML (JSON also accepted), and **validates it against a schema** — an invalid spec renders a friendly inline error in the preview pane instead of a broken page. Valid specs are emitted as `<figure class="chart" data-chart="…">` where the JSON payload is generated server-side from the validated spec; writer input never becomes raw HTML, so the `nh3` sanitizer stays strict (it only needs to allow this one figure shape).
- A small init script renders every `data-chart` figure with **Chart.js**, self-hosted from `app/static/vendor/` and pinned in the Docker asset-build stage — no runtime CDN dependency. The live preview runs the same init after each render, so charts appear in the preview exactly as they will publish.
- **v1 chart types:** line, bar, area, scatter, donut.
- **Assembly chart theme:** one shared theme file maps every chart onto the design system — Archivo axis labels, near/off grounds in light/dark, volt `#003399` as the lead series color followed by a small fixed palette, hairline grid, no chart-junk. Writers only supply data; the look is not configurable per chart, which keeps every dispatch visually consistent.
- **Fallback:** since the datapoints are known server-side, each figure also renders the data as a visually hidden table (and inside `<noscript>`), so charts degrade to readable numbers for feeds, crawlers, and screen readers.
- If we later need scientific plots (error bars, heatmaps), ECharts can sit behind the same fence syntax via an optional `library:` key — explicitly not in v1.

---

## 6. Phased plan

### Phase 0 — Prep (½ day)
1. Tag current `main` as `jekyll-final` (the safety net that lets us delete aggressively later) and branch `flask-rewrite`.
2. Provision the external Postgres (see §6): one production instance, one staging/dev instance.
3. **Ops check:** the repo is named `agora-demo.github.io`, so GitHub Pages may still be serving the static site in parallel. Disable Pages (and consider renaming the repo) so only Atlasflow serves the site.

### Phase 1 — Scaffold and local dev (1 day)
1. `pyproject.toml`, app factory, env-driven config, `/healthz`, gunicorn entry.
2. Replace `docker-compose.yml` with a dev setup: Flask (autoreload) + `postgres:16` + a Tailwind watch step. Add `.env.example`.
3. Wire the Tailwind standalone CLI with the Assembly tokens (`near`, `off`, `volt`, Archivo/Archivo Expanded via Google Fonts).

### Phase 2 — Data model and content import (1–2 days)
1. Models + initial Alembic migration.
2. `scripts/import_jekyll_posts.py`: parse the 15 files in `_posts/` with `python-frontmatter`; map title, date → `published_at`, category, featured, excerpt, thumbnail; slug from filename; record the old Jekyll permalink in `legacy_url`; seed the named authors as inactive users; keep bodies as Markdown and publish through the shared pipeline.
3. `flask seed-admin` CLI command creating the first admin from env vars.

### Phase 3 — Backend / admin (4–6 days)
Auth (argon2, CSRF, login rate limit) → article CRUD → split-pane editor with live preview → revisions with restore → optimistic-lock conflict handling → roles and the `draft → in_review → published` workflow → soft delete + admin purge → user management → **media library and editor uploads** (drag-drop/paste, magic-byte validation, Pillow variants, dedupe, thumbnail picker) → **chart fences** (YAML parsing, schema validation with inline preview errors, Chart.js init in the preview pane) → **member profile editor** (`/admin/profile` with photo, alias, role text, background, https-validated links, opt-in toggle).

### Phase 4 — Public site in the Assembly design (3–4 days)
1. Port `designs/assembly.html` into a Jinja `base.html` plus section partials, byte-for-byte faithful on type, spacing, and the ruled-grid system; swap the Tailwind CDN for compiled CSS.
2. Drive Dispatches from the DB; build the index, category, and article-detail templates in the same design language; pagination and a designed 404.
3. Prose styles for article bodies incl. image figures (captions from alt text, responsive `srcset` from the media variants) and the **Assembly chart theme** (§5) rendered on published pages.
4. **Members page** from the approved mock-up `designs/members.html`: ruled card grid, grayscale portraits/monogram tiles, per-card link rows, role filter, pagination, and the opt-in band; renders only `listed = true` profiles.
5. Decide the join/newsletter form's v1 behavior: store submissions in a `subscribers` table (no email sending yet). The old PHP contact form is dropped.

### Phase 5 — SEO and feeds parity (1 day)
Port the behavior of `_includes/seo.html`: canonical URLs from `SITE_URL`, Open Graph/Twitter meta, JSON-LD `NewsArticle` per post; dynamic `feed.xml`, `sitemap.xml`, `robots.txt`; the `legacy_url` 301 redirects.

### Phase 6 — Dockerfile and Atlasflow wiring (1 day)
1. New multi-stage `Dockerfile`: **stage 1** builds assets — runs the Tailwind standalone CLI and vendors the pinned Chart.js bundle into `app/static/vendor/`; **stage 2** is `python:3.12-slim`, installs locked deps, copies the app, runs as non-root, and starts via an entrypoint that runs `flask db upgrade` then `exec gunicorn --bind 0.0.0.0:${PORT:-3000}`. Logs to stdout/stderr.
2. Because the previous deployment keeps serving until the new one is healthy, migrations must stay backward compatible (expand → deploy → contract).
3. In the Atlasflow dashboard: set the runtime env vars (§8) on `production`; create a `staging` environment tracking `flask-rewrite` (`atlasflow projects environments create <project> --slug staging --branch flask-rewrite`) with its own `DATABASE_URL`.
4. Verify on staging: health check flips to `RUNNING`, logs stream via `atlasflow deployments logs`, a deliberately broken deploy is held back while the old one keeps serving.

### Phase 7 — Remove the old code (½ day, after staging sign-off)
Everything below is deleted on the rewrite branch; `jekyll-final` and git history keep it recoverable.

| Category | Files/dirs to delete |
| --- | --- |
| Jekyll build system | `_config.yml`, `Gemfile`, `Gemfile.lock`, `vendor/bundle/`, `_site/` |
| Templates & content | `_layouts/`, `_includes/`, `_posts/` (only after the import is verified on staging — content then lives in the DB) |
| Static pages | `index.html`, `about.html`, `contact.html`, `category.html`, `single-post.html`, `starter-page.html` |
| Now-dynamic artifacts | `feed.xml`, `sitemap.xml`, `robots.txt` |
| Dead code | `forms/` (PHP contact form), `original/`, `designs/groundswell.html` |
| Old theme assets | `assets/css/main.css`, `assets/js/main.js`, `assets/scss/` — needed images from `assets/img/` move to `app/static/img/` first |
| Old runtime | `deploy/nginx.conf`, `deploy/nginx.conf.template` (gunicorn serves directly; old `Dockerfile`/`docker-compose.yml` were already replaced in Phases 1/6) |
| Stale docs | `HOW-TO-ADD-POSTS.md`, `SEO-GUIDE.md`, `Readme.txt`, stray `Readme.txt` files — replaced by a rewritten `README.md` (local dev, deployment, backend guide) |

`designs/assembly.html` and `designs/members.html` stay until Phase 4 is signed off, then they are deleted too (git history is the archive).

### Phase 8 — Launch (½ day)
1. Merge `flask-rewrite` → `main`; the push deploys production.
2. Run the importer against the production `DATABASE_URL` from a local machine over TLS (Atlasflow has no documented one-off exec; migrations run in the entrypoint, the importer runs remotely).
3. Create real team accounts, remove the seed-admin env vars, verify feeds/sitemap/redirects, point the custom domain (CNAME) if we use one, confirm provider backups are on, tag `v1.0`.

**Rough total: ~14–18 working days** for one developer, review time excluded.

---

## 7. External database setup

Atlasflow deployment VMs are replaced on every deploy and Machines lose their filesystem on stop — so the database lives outside, on a managed Postgres provider. Recommended: **Neon** (serverless Postgres, has a Frankfurt region — matching Atlasflow's default `de-fra-1` region and its European data-protection posture). Equivalent alternatives: Supabase, Aiven, AWS RDS.

Setup checklist:

1. Create the project in an **EU/Frankfurt region**; create separate **production** and **staging** databases (Neon branches work well for this).
2. Create a least-privilege app role; require TLS (`?sslmode=require` in `DATABASE_URL`).
3. Use the provider's **pooled connection string** (pgbouncer-style): with up to 3 replicas × gunicorn workers, direct connections add up fast.
4. Enable automated backups / point-in-time recovery and verify a restore once before launch.

## 8. Runtime environment variables

| Name | Purpose |
| --- | --- |
| `DATABASE_URL` | Pooled Postgres URL incl. `sslmode=require`. Per environment. |
| `SECRET_KEY` | Flask session/CSRF signing. Long and random; per environment. |
| `SITE_URL` | Canonical origin for links, feeds, sitemap (the `*.atlasflow.dev` URL or the custom domain). |
| `PORT` | Injected by Atlasflow (3000). The app defaults to 3000 if unset. |
| `MAX_UPLOAD_MB` | Image upload size cap (default 10). |
| `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` | First-run admin bootstrap; removed after launch. |

## 9. Risks and open questions

- **Health-check path** — the docs state defaults (port 3000, path `/`); confirm in the dashboard whether the path is configurable to `/healthz`. Either way works: `/` is a fast DB-backed page and `/healthz` exists regardless.
- **One-off commands** — no `atlasflow exec` is documented. Mitigation is already in the plan: migrations in the container entrypoint; the importer runs locally against the remote DB.
- **Media in Postgres** — perfectly fine at blog scale, and it keeps images inside the one backed-up external service. If the library grows past a few GB or image traffic becomes significant, swap the storage driver for S3-compatible object storage (R2/S3/Supabase Storage) — the interface in §5 exists exactly for that, and only the `media` bytes move.
- **SVG uploads** — SVGs can carry scripts; they are sanitized at upload and served with a restrictive `Content-Security-Policy` header. If that feels like more surface than it's worth, drop SVG from the allowed types (decide during Phase 3).
- **Email** — newsletter signups are stored, not yet mailed; the contact form is dropped. Sending (e.g. Postmark/Resend) is v2.
- **Member profiles are personal data** — the opt-in default, member-only listing control, and immediate unlisting on deactivation are designed for that; account deletion must also delete the profile and its photo. Worth a quick check against the privacy policy before launch (Atlasflow itself is operated under European data-protection rules, and the DB is in an EU region, which helps).
- **Legacy demo content** — the imported 2022 posts are placeholder/demo articles; the team should decide before launch which of them stay published.

---

## 10. Implementation notes

Built on branch `flask-rewrite`; `main` is untouched and tagged `jekyll-final` at the last
Jekyll commit. 58 tests pass, the production image builds and reports healthy.

**Done:** Phases 0–7, except the items below. The app runs the Assembly design from the
database, the backend covers writing, collaboration, media, charts, and member profiles, and
the old Jekyll codebase is deleted.

**Deliberately not done** — each needs an account, a credential, or a human decision:

| Item | Why it is still open |
| --- | --- |
| Provision the external Postgres (§7, Phase 0.2) | Needs a Neon/Supabase account. Local dev runs `postgres:16` from `docker-compose.yml`; the app is provider-agnostic and only needs `DATABASE_URL`. |
| Disable GitHub Pages (Phase 0.3) | Repository admin action. Until then Pages may serve the old static site in parallel. |
| Atlasflow project, env vars, `staging` environment (Phase 6.3–6.4) | Needs the Atlasflow API key and dashboard access. |
| Merge to `main` and launch (Phase 8) | Deploys to production. The branch is ready to review first. |
| Delete `designs/assembly.html` and `designs/members.html` (Phase 7) | The plan conditions this on Phase 4 sign-off, which is the team's call. Both are ported; delete them when you have compared the live pages against the mock-ups. |

**Decisions the plan left open:**

- **SVG uploads dropped** (§9 offered this). Raster only: JPEG, PNG, WebP, GIF. A trustworthy
  SVG sanitizer is its own project, charts come from the fence syntax rather than uploaded
  vectors, and PNG covers the logo case. Re-enabling is a few lines in `app/media.py`.
- **Health check path**: `/healthz` exists and does no database work, and `/` is also fast. The
  platform default (`/`) works as-is; point the probe at `/healthz` if the dashboard allows it.
- **Assets built with the pinned npm Tailwind CLI** rather than the standalone binary — same
  output, no per-architecture download inside the image. `app/static/css/app.css` and the
  vendored `chart.umd.js` are committed so a fresh clone runs without Node.

**Deviations worth noting:**

- Article HTML is re-rendered on **every save**, not only on publish, so the stored HTML can
  never drift from the Markdown.
- Two tables were added that the data model did not name: `media_variants` (one row per resized
  copy, keeping the storage interface swappable) and `login_attempts` (the login rate limit
  needs shared state because the app is stateless across replicas).
- The optimistic-lock conflict re-arms the form against the now-current version, so a second
  Save is a deliberate overwrite. Nothing is written on the refused attempt.
