# Pterodactyl Panel — Python/Django port

A Python 3.12+/Django 5 port of the Pterodactyl Panel (the PHP/Laravel app in
the repository root), built **PostgreSQL-first** and written as idiomatic
Django/DRF: feature parity with the PHP panel, not line-by-line transliteration.

## Stack

- **PostgreSQL** (psycopg 3) with a native Django schema: real booleans,
  `jsonb`, timezone-aware timestamps, snake_case columns.
- **Django REST Framework**: `ModelSerializer`s own validation and
  representation, `ViewSet`s + routers own routing (nested resources register
  under a `servers/<server_id>/` prefix), permission classes own access
  control, and standard DRF pagination/error shapes are used throughout.
- **Laravel interop** where it still matters (`panel/core/laravel.py`): the
  AES-256-CBC encrypter compatible with Laravel's `Crypt` facade and bare
  `$2y$` bcrypt password hashing, so secrets and credentials imported from a
  legacy panel database keep working.

## What is implemented

- **All domain models** (`panel/core/models.py`): users, servers, nodes, eggs
  + variables, allocations, databases + hosts, backups, schedules + tasks,
  subusers, mounts, tags, extensions, activity logs, transfers.
- **Authentication**: session login with a 2FA checkpoint (TOTP with replay
  protection, bcrypt-hashed recovery tokens), and `ptlc_` Bearer API keys
  (16-char identifier + 32-char encrypted secret, `allowed_ips`, `expires_at`,
  `last_used_at`).
- **The Client API** (`/api/client`): account (incl. profile/email/password),
  API keys, SSH keys, activity; servers (list/detail/search), websocket JWTs,
  live resources, logs, power, commands; files, backups, databases, schedules
  + tasks, network allocations, subusers, startup variables, and settings.
- **The Application API** (`/api/application`): users (incl. external-id
  lookup and the admin-escalation guard), locations, nodes (+ the Wings
  config.yml endpoint, bulk allocation creation with port ranges, deployable
  node search), eggs + tags (read-only; nests are gone in 2.x), and servers —
  creation with explicit allocations **or** automatic deployment (viable-node
  selection honoring overallocation percentages, egg tags, and deployment-tag
  reservations), detail/build/startup updates (including egg changes that
  carry over still-valid variable values), suspension, reinstalls,
  (force-)deletion, and server databases. Application (`ptla_`) keys are gated
  by the per-resource `r_*` ACL bitmask; root-admin sessions and account keys
  bypass it, exactly like the PHP panel.
- **The Wings remote API** (`/api/remote`) — a byte-level wire contract with
  the Go daemon, reproduced from the PHP panel's golden tests: node auth
  (`Bearer <token_id>.<token>`), the paginated server-configuration listing
  (`meta.per_page` strictly an int — Wings panics otherwise), the `settings` +
  `process_configuration` blobs (egg config inheritance, `{{server.*}}` /
  `{{env.*}}` placeholder substitution with the legacy rewrites, `{{config.*}}`
  left for Wings), install script delivery and result reporting, boot-time
  state resets, SFTP auth (password + public key, username+server-keyed
  lockout), activity ingestion, backup completion/restore callbacks, and
  transfer success/failure (allocation swapping, old-node cleanup).
- **The Admin API** (`/api/admin`) — the root-admin surface (sessions or
  account keys only; application keys rejected, the reverse of
  /api/application): full egg management (CRUD, variables with reordering and
  reserved-name guards, install scripts, **PTDL_v1/PTDL_v2 import and
  self-contained PTDL_v2 export**, tag assignment), tags (CRUD + the egg/node
  sync endpoints with the cross-kind conflict guard), mounts (path-safety
  validation, egg/node attachment, server mounting), database hosts (with the
  mandatory synchronous connection test), the persistent settings store
  (general/mail/advanced, SMTP password encrypted at rest, test-mail
  endpoint), application API key management (`r_*` bitmask), user 2FA
  disabling, node extras (daemon system-information proxy, utilization, the
  session-only config.yml and `wings configure` deploy-token endpoints, bulk
  allocation tooling), server transfers (initiation + progress), and the
  `admin:`-prefixed activity feed.
- **Wings integration** (`panel/services/`): daemon HTTP client and HS256 JWT
  issuing signed with the node's daemon token (integer unix timestamps, `aud`
  array, `jti` duplicated into the JOSE header — the format Wings requires).
- **Operations**: the `process_schedules` management command (cron-driven
  schedule runner with only-when-online checks and backup pruning), password
  reset mail flow, install-notification mail, avatar uploads, 20-second
  resource caching, and optional **S3-backed backups** (`BACKUP_DRIVER=s3` +
  the `s3` extra: multipart presigning for Wings, upload completion/abort,
  presigned downloads).
- **Per-operation daemon-failure policies** (matching the PHP panel): server
  creation rolls the panel record back entirely; suspension reverts the
  status; reinstalls roll back via their transaction; build updates keep the
  change and log; deletion tolerates a daemon 404 always and everything in
  force mode.
- **Subuser permission model** (`panel/core/permissions.py`) with the gate
  wired up as a DRF permission class (`HasServerPermission`) reading each
  viewset's `server_permissions` map; escalation (granting permissions you do
  not hold) is rejected in the serializer layer.

## Running

```sh
cd python
uv sync --extra dev          # or: pip install -e .[dev]
createdb panel_dev           # PostgreSQL must be running
uv run python manage.py migrate
uv run python manage.py runserver
uv run pytest                # test suite (runs against PostgreSQL)
```

Configuration is environment-driven (or `python/.env`): `APP_KEY` (reuse the
PHP panel's key if you import its data), `APP_URL`, `DB_HOST` (empty = local
socket), `DB_PORT`, `DB_DATABASE` (default `panel_dev`), `DB_USERNAME`,
`DB_PASSWORD`.

## Migrating from a legacy MySQL panel

The PHP panel's MySQL database is not binary-compatible with PostgreSQL, so
data moves through a one-shot importer instead of being shared:

```sh
export LEGACY_DB_DATABASE=panel LEGACY_DB_HOST=... LEGACY_DB_USERNAME=... LEGACY_DB_PASSWORD=...
uv sync --extra legacy-mysql          # mysqlclient, only needed for this step
uv run python manage.py migrate       # fresh Postgres schema
uv run python manage.py import_legacy # copy the data
```

`import_legacy` normalizes the MySQL-isms that cannot be carried over blindly:

| MySQL behavior | Handling |
|---|---|
| Zero dates (`0000-00-00 00:00:00`) | become `NULL` |
| Naive UTC `timestamp` columns | made timezone-aware (UTC) |
| `tinyint(1)` booleans | become real booleans |
| JSON stored in `text`/`longtext` | parsed into `jsonb` |
| `utf8mb4_unicode_ci` case-insensitive uniqueness | usernames/emails/slugs lowercased; the import **aborts with a report** if folding would collide, and `Lower()` unique constraints enforce the contract in Postgres from then on |
| `allocations ⇄ servers` circular FKs | allocations imported first, `server_id` applied in a second pass (same for egg self-references) |
| AUTO_INCREMENT state | rows keep their ids; Postgres sequences are reset afterwards |

Columns that only exist in newer legacy versions are skipped automatically, so
both 1.x and 2.x dumps import. Secrets (daemon tokens, API keys, TOTP secrets,
database passwords) stay encrypted with the Laravel `APP_KEY` — set the same
key in this app's environment.

## API conventions

Standard DRF: lists paginate as `{count, next, previous, results}` with
`?page=` / `?per_page=`; validation errors are field→message dicts; other
errors are `{"detail": ...}`; creates return 201, deletes 204. The server list
supports `?search=` (name, uuid, short uuid, external id) and `?type=`
(`owner` / `admin` / `admin-all`).

## Scheduled jobs

Two cron entries replace Laravel's scheduler and queue workers:

```cron
* * * * *  cd /srv/panel/python && ./manage.py process_schedules
```

Create the first admin with Django's built-in `manage.py createsuperuser`.

## Intentionally not ported

- **The PHP extensions system and themes** — PHP-specific plugin machinery.
  Django apps are the extension mechanism here: add an app, include its URLs.
- **The egg catalog proxy** (`eggs.pterodactyl.io` browser) — egg files import
  directly via `POST /api/admin/eggs/import` instead.
- **The bundled React frontend serving layer** — the PHP frontend expects the
  legacy Fractal wire format; this port's APIs are idiomatic DRF by design, so
  a frontend needs its API layer adapted either way. Serve a frontend from any
  static host pointed at these APIs.
