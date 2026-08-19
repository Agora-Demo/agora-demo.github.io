# Agora

A civic assembly. Flask site in the **Assembly** design — Swiss-minimalist, Archivo type,
near-black `#0f0f0f` on off-white `#fbfbf9`, volt blue `#003399`.

Articles are written in Markdown in the backend, with a live preview, drag-and-drop image
uploads, and interactive charts built from plain datapoints. The members page is an opt-in
directory each member controls themselves.

Built to the plan in [plans/assembly-flask-rewrite.md](plans/assembly-flask-rewrite.md).

---

## Stack

Python 3.12 · Flask 3 (app factory + blueprints) · SQLAlchemy 2 + Alembic · PostgreSQL ·
Flask-Login / Flask-WTF · `markdown-it-py` + `nh3` · Pillow · Chart.js (self-hosted) ·
Tailwind CSS compiled at build time · gunicorn. Deploys on [Atlasflow](https://atlasflow.com).

```
app/
  __init__.py        create_app() factory, security headers, error pages
  config.py          env-driven config
  models.py          users, articles, revisions, categories, media, member profiles
  markdown.py        the one render pipeline: parse → charts → figures → sanitize
  charts.py          ```chart``` fences: datapoints → validated figure
  media.py           upload validation, EXIF stripping, resizing, storage interface
  blueprints/        public/ · admin/ · auth/
  templates/         base.html ported from the Assembly design
  static/            compiled CSS, editor and chart JS, vendored Chart.js
migrations/          Alembic
scripts/             Jekyll importer
tailwind/            input.css + tokens
tests/               58 tests
```

## Local development

One command, from a fresh clone:

```bash
./start.sh
```

It creates the virtualenv, installs dependencies, starts Postgres, applies migrations, ensures
an admin account exists, and runs the server on http://localhost:3000. Every step is skipped if
it is already done, so it is also the everyday "run it" command.

```bash
./start.sh --prod     # gunicorn, the way the container runs it
./start.sh --fresh    # wipe the database and start over
./start.sh --stop     # stop the Postgres container
```

**Signing in.** The backend is at <http://localhost:3000/admin/login>. On first run an admin
account is created from `SEED_ADMIN_EMAIL` and `SEED_ADMIN_PASSWORD`, which default to:

```
Email     admin@agora.test
Password  assembly-dev-password
```

> These are local development credentials, committed on purpose so a fresh clone can sign in.
> They are only ever reachable from your own machine. In production set both variables to real
> values, sign in once, create your own account, then remove the variables and redeploy — see
> [Deployment](#deployment-atlasflow).

Override anything through `.env` (start from `.env.example`) — point `DATABASE_URL` at your own
Postgres and the script leaves the container alone.

Everything in Docker instead:

```bash
docker compose up             # web on :3000, Postgres on :5432, Tailwind watching
```

Or drive Flask by hand against the containerised database:

```bash
docker compose up -d db
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export FLASK_APP=wsgi.py DATABASE_URL="postgresql+psycopg://agora:agora@localhost:5432/agora"
export SECRET_KEY=dev SITE_URL=http://localhost:3000
.venv/bin/flask db upgrade
.venv/bin/flask seed-admin --email you@example.org --password "a-long-password"
.venv/bin/flask run --port 3000
```

`flask seed-admin` is idempotent, so it is safe to re-run; with no arguments it falls back to
`SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD`. To add teammates later, use
`flask create-user <email> "<name>" --role editor`, or the People page in the backend.

**Assets.** `app/static/css/app.css` and `app/static/vendor/chart.umd.js` are committed so the
app runs straight after a clone. Rebuild them after touching templates or tokens:

```bash
npm install
npm run build          # or: npm run css:watch
```

**Tests:** `.venv/bin/python -m pytest` (SQLite in memory, no services needed).

**After changing the render pipeline.** `body_html` is rendered when an article is saved, so a
fix in `app/markdown.py` only reaches already-saved text once it is re-rendered:

```bash
flask rerender --dry-run     # list what would change
flask rerender               # re-render from the stored Markdown
```

It touches nothing else — no new version, no revision, and `updated_at` is left alone so the
sitemap does not claim every article was edited today.

## Writing

**Two ways to write, one thing stored.** *Markdown* mode is the split view: source on the left,
live preview on the right, both from the same `render_markdown()` the publish step uses.
*Formatted* mode is a toolbar and a document you edit directly — select words and press Bold,
turn a line into a heading, add a link. Switch whenever; the article is only ever Markdown, and
the choice is remembered between sessions.

Formatted is the default; Markdown is the deliberate choice, and whichever you pick is
remembered. Charts can be added there too: the **Chart** button opens a panel where you type the
datapoints and watch the chart draw, and clicking a chart already in the text reopens it to
change or remove. Images are still inserted by dropping a file on the Markdown pane.

Switching back converts the document to Markdown with the rules in
[`app/static/js/md-convert.js`](app/static/js/md-convert.js) — and only if you actually edited
something, so looking at the formatted view never reformats your text. Charts and images are
single blocks there, restored from the source they were written with, so a round trip never
reflows chart data or rewrites an image tag.

`npm run test:js` checks that Markdown → HTML → Markdown returns the original, against fixtures
rendered by the real pipeline (`npm run fixtures` regenerates them after a pipeline change).

**Images** — drag one onto the editor, or paste from the clipboard. The server checks the file
by its content rather than its name, strips EXIF, deduplicates by hash, generates 400/800/1600px
variants, and drops a Markdown snippet at the cursor. A standalone image becomes a `<figure>`
with its alt text as the caption and a `srcset` from those variants. Manage everything at
`/admin/media`; deletion is blocked while an article or profile still uses the file.

**Charts** — write only the numbers:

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

Types: `line`, `bar`, `area`, `scatter`, `donut`. A one-series shorthand (`data:` at the top
level) also works, and `stacked: true`, `x_label:`, `y_label:` are available. The spec is
validated on the server — a mistake shows as a note in the preview, never as a broken page.
Every chart also ships its datapoints as a table, visible without JavaScript and kept in the
accessibility tree afterwards, so feeds, crawlers, and screen readers always get real numbers.
The look is not configurable per chart: one house theme keeps every dispatch consistent.

**Starting from a PDF** — upload one in the editor's "Start from a PDF" panel and each page is
sent to a model through [LiteLLM](https://docs.litellm.ai), asked to reproduce that page as
Markdown rather than summarise it, and the result is dropped in at your cursor. Pages are sent
as images by default so layout, tables, and scans survive; the extracted text rides along as a
spelling hint, and stands in on its own if the model has no vision. Reading runs in the
background with per-page progress, so a long PDF never ties up a request.

Set `LITELLM_MODEL` to switch it on — anything LiteLLM understands (`openai/gpt-4o-mini`,
`anthropic/claude-sonnet-4-5`, `gemini/gemini-2.0-flash`, `ollama/llama3.2-vision` with
`LITELLM_API_BASE`). Leave it unset and the panel says so instead of failing. Limits and
behaviour: `PDF_IMPORT_MAX_PAGES` (30), `PDF_IMPORT_MAX_MB` (25), `PDF_IMPORT_VISION`,
`LITELLM_MAX_TOKENS`, `LITELLM_TIMEOUT`, `LITELLM_API_KEY`, `LITELLM_API_BASE`.

The prompt drops running headers, footers, and page numbers, since those are artefacts of
pagination rather than content — change `SYSTEM_PROMPT` in `app/pdf_import.py` if you want them.
A transcription is a starting point: it lands as an unsaved draft for someone to read against
the original.

**Reasoning models need care here.** A model that thinks before answering spends the *same*
output budget on the thinking, so a dense page can use it all up and come back cut off. With
`hosted_vllm/qwen3.5-9b` and a 4096-token budget, a page of references produced 11,000 characters
of reasoning and 272 characters of transcript. `LITELLM_DISABLE_THINKING=auto` (the default)
notices this on the first page that shows reasoning and asks the model to stop thinking for the
rest of the job — which on that model returned full pages, in a third of the tokens and half the
time. The hint is the vLLM/Qwen `chat_template_kwargs` convention and is dropped automatically if
an endpoint does not recognise it.

A page that is *still* cut off after that keeps whatever came back and is marked in place with
`> [Page N is incomplete …]`, counted on the job, and reported in the editor. A transcription
never silently loses text.

**Collaboration.** Everyone sees everything. Authors write and submit for review; editors
publish and can trash; admins manage accounts and delete permanently. Every save files a
revision with a diff and one-click restore. If someone else saved while you were editing, your
save is refused with a comparison rather than quietly overwriting their work.

## Home page beliefs

The "What we hold to be true" section is edited by admins at `/admin/beliefs` — the section
heading, and each principle's statement and explanation. Numbering (01, 02, …) follows the
stored order, so moving a principle renumbers the section; the count in the corner follows the
data too. The move buttons submit the row they sit in, so reordering keeps any text you edited
at the same time. Remove every principle and the section disappears from the home page.

## Members page

`/members/` lists only profiles the member switched on themselves at `/admin/profile` —
**off by default**. Each person writes their own name or alias, role, background, up to five
`https://` links, and picks an optional photo (a monogram tile stands in without one).
Nobody else can switch a listing **on**, not even an admin; an admin can only switch one off,
and deactivating an account hides its listing immediately.

## Deployment (Atlasflow)

Push to `main` and Atlasflow builds the `Dockerfile` and rolls it out. The container entrypoint
runs `flask db upgrade`, then gunicorn on `$PORT` (3000). Traffic only reaches a deployment
after its health check passes; the previous one keeps serving until then — so **migrations must
stay backward compatible** (expand → deploy → contract).

Runtime environment variables:

| Name | Purpose |
| --- | --- |
| `DATABASE_URL` | Pooled Postgres URL, `?sslmode=require` on managed providers. |
| `SECRET_KEY` | Session and CSRF signing. Long, random, per environment. |
| `SITE_URL` | Canonical origin for links, feeds, and the sitemap. No trailing slash. |
| `PORT` | Injected by Atlasflow; defaults to 3000. |
| `MAX_UPLOAD_MB` | Image upload cap (default 10). |
| `SEED_ADMIN_EMAIL` / `SEED_ADMIN_PASSWORD` | First-run admin. Remove after launch. |

The database is external (Neon, Supabase, Aiven, RDS) — Atlasflow VMs are replaced on every
deploy and keep nothing on disk. Use the pooled connection string and an EU region.

## Importing from Jekyll

```bash
flask import-jekyll --path _posts --dry-run
flask import-jekyll --path _posts
```

Maps front matter onto articles, pulls thumbnails into the media library, and records each old
permalink so `/YYYY/MM/DD/slug/` keeps redirecting (301) to `/dispatches/slug/`. Named authors
become **inactive** accounts: they keep their byline but cannot sign in until an admin sets a
password. No member profiles are created — listing is the member's own choice.

## Decisions worth knowing

- **SVG uploads are not accepted.** The plan left this open; raster only (JPEG, PNG, WebP, GIF)
  is the call. A trustworthy SVG sanitizer is its own project, charts come from the fence syntax
  rather than uploaded vectors, and PNG covers the logo case. To re-enable, add the type in
  `app/media.py` and sanitize before `save()`.
- **Media lives in Postgres**, behind a `save`/`open`/`delete` interface in `app/media.py`. Fine
  at blog scale and inside the one service that gets backed up; swap in an S3-compatible driver
  if the library outgrows it — only the bytes move.
- **Assets are built with the pinned npm Tailwind CLI** (`package.json`) rather than the
  standalone binary the plan named: same result, no per-architecture download in the image.
