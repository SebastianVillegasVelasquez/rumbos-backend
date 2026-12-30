# Rumbos Backend

FastAPI + async SQLAlchemy 2 + Alembic backend for the Rumbos course maps. It
stores maps and their bubbles in PostgreSQL and reads course contents from
Moodle's Web Services. The JSON API is camelCase.

## Running

```bash
cp .env.example .env        # then fill in the real values
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

Checks (all must stay green): `uv run pytest`, `uv run ruff check .`,
`uv run lint-imports` (which package may import which, see `pyproject.toml`),
`uv run mypy .`. Tests need the PostgreSQL server from the `POSTGRES_*` settings; they use
separate `<name>_test` and `<name>_migration_test` databases and never touch
the configured one. `RUN_MOODLE_SMOKE=1 uv run pytest tests/test_moodle_smoke.py`
runs an opt-in check against the real Moodle.

## Configuration

Environment variables (or `.env`); see `.env.example`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `POSTGRES_USER` | required | PostgreSQL user. |
| `POSTGRES_PASSWORD` | required | PostgreSQL password. |
| `POSTGRES_DB` | required | PostgreSQL database name. |
| `POSTGRES_HOST` | `localhost` | PostgreSQL host. |
| `POSTGRES_PORT` | `5432` | PostgreSQL port. |
| `MOODLE_BASE_URL` | required | Moodle instance the service talks to. |
| `MOODLE_SERVICE_TOKEN` | required | Web Services token. Server-side only. |
| `MOODLE_CONNECT_TIMEOUT` | `5` | Seconds to connect to Moodle. |
| `MOODLE_READ_TIMEOUT` | `15` | Seconds to wait for Moodle's response. |
| `MOODLE_CONTENTS_TTL_SECONDS` | `60` | A cached copy of a course's contents is served without asking Moodle for this long. |
| `MOODLE_STALE_MAX_SECONDS` | `3600` | When Moodle fails, a cached copy up to this old is still served (reported as `cached`). |
| `ASSETS_UPLOADS_ENABLED` | `false` | Master switch for `POST /assets`. **Keep it off on anything reachable from the internet** (see "Uploads and security"). Serving existing assets never depends on it. |
| `ASSETS_DIR` | `data/assets` | Directory of the local-disk asset storage (git-ignored). **Must be persistent**: in a container, mount a volume on it (see "Persistent storage"). The image provides `/data/assets` for that. |
| `STORAGE_FAIL_FAST` | `false` | Refuse to start when the storage directory does not match the database (an unmounted or replaced volume). Off, the app starts anyway, logs an error, answers `storage: "degraded"` on `/health/ready` and refuses uploads. See "Persistent storage". |
| `ASSETS_MAX_BACKGROUND_BYTES` | `8388608` | Largest accepted background upload (8 MB). |
| `ASSETS_MAX_BUBBLE_BYTES` | `2097152` | Largest accepted bubble image upload (2 MB). |
| `ASSETS_MAX_BACKGROUND_SIDE` | `8192` | Longest side, in pixels, of a background. |
| `ASSETS_MAX_BUBBLE_SIDE` | `1024` | Longest side, in pixels, of a bubble image. |
| `ASSETS_MAX_IMAGE_BYTES` | `4194304` | Largest accepted content image upload (`kind=image`, 4 MB). |
| `ASSETS_MAX_IMAGE_SIDE` | `2048` | Longest side, in pixels, of a content image. |
| `ASSETS_MAX_TOTAL_BYTES` | `2147483648` | Quota: sum of every stored file (2 GB). Over it, uploads answer 507. |
| `AUDIO_UPLOADS_ENABLED` | on in dev, **off in production** | Switch for editors uploading **their own audio** (`POST /assets` with `kind=audio`). Unset, it follows `APP_ENV`; set it to `true`/`false` to decide explicitly. It blocks only uploading (503 `audio_uploads_disabled`): serving, playing and choosing library tracks never depend on it. Independent of `ASSETS_UPLOADS_ENABLED`. See "Music". |
| `ASSETS_MAX_AUDIO_BYTES` | `8388608` | Largest accepted audio upload (8 MB). |
| `ASSETS_MAX_AUDIO_SECONDS` | `600` | Longest accepted track (ten minutes). |
| `ASSETS_MAX_COVER_BYTES` | `2097152` | Largest accepted cover picture for an audio track (2 MB), whether sent or found inside the audio. |
| `ASSETS_MAX_COVER_SIDE` | `2048` | Longest side, in pixels, of a cover before it is shrunk. |
| `PUBLICATIONS_KEEP` | `20` | Publications kept per map; older ones are pruned when a new one is published. The latest is never pruned (minimum 1). |
| `CORS_ALLOWED_ORIGINS` | empty | Comma-separated browser origins. Empty adds no CORS middleware. Credentials are never allowed. `If-Match` is an allowed request header and `ETag` an exposed response header. The dev frontend uses a Vite proxy and needs nothing here. |

### Moodle cache

Course contents are cached in memory, per course, with single-flight (a burst
of requests for one course makes one Moodle call) and stale-on-error. The cache
is **per process**: with several workers each has its own copy, so Moodle may be
called once per worker per TTL. A shared cache (Redis) is a later decision.

## Tenants and authentication

Rumbos is a Moodle course format: a thin plugin (`format_rumbos`) embeds the app
in the course page. Each Moodle site that uses it is a **tenant**, registered on
this service by an operator. Nothing here is anonymous for a tenant: the plugin
signs a short-lived assertion, this service trades it for a bearer token bound
to `(tenant, course, role)`, and every request is scoped to that.

### Why the tenant model is the real protection against reuse

The plugin's code is public and copyable, and so is the frontend bundle. What a
copy cannot have is a **registered tenant**: an assertion is only accepted if its
`iss` is a registered Moodle `wwwroot` and its signature verifies against a public
key the operator registered for that site. A copied plugin on an unregistered
site (or one that holds a different private key) gets `401 launch_invalid`, and
the SPA's `frame-ancestors` policy only lets registered sites embed it.

### Registering a Moodle site (end to end with the plugin)

1. In the Moodle site, the plugin generates an RSA key pair (at least 2048 bits)
   and keeps the private half in the site's configuration. It shows the public
   key (PEM) and its `kid` to the administrator.
2. The operator saves the public key to a file and registers the site:

   ```
   python -m app.scripts.tenants add --name "Universidad Demo" \
       --issuer https://moodle.demo.edu --host-origin https://moodle.demo.edu \
       --public-key-file demo.pub.pem [--kid <kid>] [--asset-quota-bytes N]
   ```

   `--issuer` is the Moodle `wwwroot` exactly as the plugin sends it as `iss`
   (https, no trailing slash; the host is lower-cased and a `:443` dropped).
   `--host-origin` is the origin that embeds the app. Without `--kid`, the kid is
   the first 16 hex digits of the SHA-256 of the key's DER `SubjectPublicKeyInfo`;
   the plugin must put the same `kid` in its JWS header. The key must be a
   parseable RSA public key of at least 2048 bits. `--asset-quota-bytes` defaults
   to `ASSETS_MAX_TOTAL_BYTES`.
3. Run `python -m app.scripts.tenants frame-ancestors`, put the printed header in
   the nginx that serves the SPA, and reload it (see below).
4. In the plugin, set the Rumbos URL. Opening a course page now posts a signed
   assertion to `POST /api/v1/auth/launch`.

Other commands: `list`, `disable --issuer ...` / `enable --issuer ...` (a disabled
tenant gets `403 tenant_disabled` on launch and all its tokens stop working at
once), `add-key`, `revoke-key`. There is deliberately **no admin HTTP surface**.

### The launch

Assertion: a JWS, `RS256` only (anything else, `none` and `HS*` included, is
rejected), header `{alg, typ: "JWT", kid}` (no other header), claims
`iss` (Moodle wwwroot), `aud` (`AUTH_AUDIENCE`, default `rumbos`), `sub` (32 hex
characters, pseudonymous), `course` (positive int), `role` (`editor` | `student`),
`iat`, `exp` (at most 60 s after `iat`; 30 s of clock skew tolerated) and `jti`
(at least 128 random bits, base64url or hex).

`POST /api/v1/auth/launch` with `{"assertion": "<JWS>"}` checks, in order: size
(at most 4 KB) → parse without trusting → tenant by `iss` → the key named by `kid`
among the tenant's **active** keys → signature → `aud`, times, `course`, `role`,
`sub`, `jti` format → tenant is active → **single use of the `jti`** (a primary
key on `used_jtis`, so a replay, even a simultaneous one, fails) → token.

- `200 { accessToken, tokenType: "Bearer", expiresIn, role, courseId, hostOrigin }`
- `401 launch_invalid`: **one answer for every verification failure**. The reason
  (`bad_signature`, `expired`, `replay`, `unknown_issuer`, ...) is only in the
  server's `rumbos.audit` log, with the tenant and client address, never the
  assertion or the token (untrusted values are logged with `repr`, truncated).
- `403 tenant_disabled`, only after the signature verified (an outsider cannot
  probe which sites exist), `429 rate_limited` (with `Retry-After`).

The token is opaque, 256 random bits, stored only as its SHA-256, valid
`ACCESS_TOKEN_TTL_SECONDS` (30 min), bound to tenant + course + role. No cookies
anywhere; send `Authorization: Bearer <token>`. `GET /auth/me` returns
`{ role, courseId }`. Responses under `/auth` carry `Cache-Control: no-store`.

**Rate limits** (`/auth/launch`): `LAUNCH_RATE_PER_IP` (30/min, an IPv6 client is
keyed by its /64) counts every attempt; `LAUNCH_RATE_PER_TENANT` (300/min) counts
only assertions whose signature verified, so a forger cannot use up a site's
allowance. The counters are in **process memory** (fixed one-minute windows): they
reset on restart and are not shared between workers, so with `WORKERS=n` the
effective limit is up to n times higher. Behind nginx, run uvicorn with
`--proxy-headers --forwarded-allow-ips=<nginx>` or every client looks like the proxy.

### What each role can do

| | no token | student | editor |
|---|---|---|---|
| `GET /published/**` | 401 | its own course | its own course |
| draft endpoints (`/course-maps/**`, `/skins`, `/assets`, `/view3d/**`) | 401 | 403 | its own tenant (maps: its own course) |
| `GET /assets/{id}`, `/thumb` | public by id | | |

Foreign resources (another course or another tenant) are **404, never 403**.
Scoping is enforced below the repositories (`app/contexts/access/infrastructure/scope.py`): a session
carries the caller's tenant and course and every query is rewritten with it, new
rows are stamped with it, and a session without a scope that touches tenant data
raises instead of leaking. Custom skins and the asset library belong to the
tenant (shared by its courses); built-in skins are visible to all. The asset
quota is per tenant (`asset_quota_bytes`). In plugin mode the course-maps list
returns only the token's course.

The Moodle-web-service endpoints (`/course-maps/{id}/activities`,
`/course-maps/{id}/resolved`, `/published/course-maps/{id}/resolved`) answer
`501 moodle_source_not_provided` for plugin tenants: per-user Moodle state
(visibility, restrictions, completion) comes from the plugin through the browser,
this service never calls Moodle for them and stores no student personal data.
Activity ids in bubbles are design data; the backend never accepts Moodle data
from clients as proof of anything.

**Image ids are the access control for images.** `GET /assets/{id}` and the
thumbnail need no header (an `<img>` or a canvas cannot send one); the random
UUID is the only protection. Ids are shown only to the tenant's editors and
inside the maps its students may read.

### `frame-ancestors`

`python -m app.scripts.tenants frame-ancestors` prints
`Content-Security-Policy: frame-ancestors https://a https://b` built from the
`host_origin` of every active tenant (`'none'` when there are none). In the nginx
that serves the SPA: `add_header Content-Security-Policy "frame-ancestors ...;" always;`.
Re-run it and reload nginx after every `add`, `enable`, `disable` (the policy does
not update itself).

### Legacy mode and how to retire it

`LEGACY_ANONYMOUS_MODE` (default: on when `APP_ENV=dev`, off in `production`)
keeps the old behaviour for the **legacy tenant**, which every pre-existing row
belongs to: a request without a token acts as an anonymous editor of that tenant
over every course, and the Moodle endpoints still use `MOODLE_SERVICE_TOKEN`. A
token that is sent but invalid is refused even then. The legacy tenant has no keys,
so no launch can ever name it. To retire it: move each site to the plugin
(register it, re-create its maps under its tenant), set `LEGACY_ANONYMOUS_MODE=false`
(the production default), and finally drop the Moodle settings and client.

### Key rotation

`add-key` the new public key, switch the plugin to sign with it (`kid` in the
header), then `revoke-key` the old one. Both work in between (the key is chosen by
`kid`). A `kid` is never reused, even after revocation. Revoking a key stops
launches with it; tokens already issued live out their 30 minutes. `disable`
kills tokens at once.

### Cleanup

`python -m app.scripts.purge_auth` deletes expired tokens and redeemed `jti`s
(expired rows are already refused; this keeps the tables small). Run it daily from
cron. A `jti` is kept until its assertion could no longer pass the time checks.

### What is NOT protected

- Design data (maps, bubbles, published snapshots) is readable by **any enrolled
  student of that course**, and the ids of its images with it. It is not secret.
- The frontend bundle and the plugin's code are inspectable in a browser; the
  protection is the registered tenant and its private key, not obscurity.
- A leaked private key lets its holder launch as that site until the key is
  revoked.
- Image and audio bytes are fetchable by anyone who knows the id (above).

### Uploads and security

Teachers can upload their own backgrounds and bubble images (`POST /assets`,
`multipart/form-data` with `file` and `kind` = `background` | `bubble` | `image` | `audio`).
`image` is for pictures inside content bubbles (see "Content bubbles"): up to
2048 px per side and 4 MB, through the same pipeline as a background, with a
WebP thumbnail (`thumbUrl`). `document` is a PDF for the steps of a welcome flow
(up to `DOCUMENT_MAX_BYTES`, 10 MB by default; it needs a `title` and
`rightsDeclared=true`, is checked for encryption, page count and active content,
and is stored as uploaded). See [docs/WELCOME-FLOW.md](docs/WELCOME-FLOW.md).

> Uploads, edits and deletes are **editor-only** and stay inside the editor's
> tenant (see "Tenants and authentication"); the quota is per tenant. In legacy
> mode the endpoint is anonymous: `ASSETS_UPLOADS_ENABLED` (off by default) must
> stay off on a publicly reachable legacy deployment.

What the pipeline does with an upload:

- Streams the body and cuts it off as soon as it passes the size cap (it is
  never read whole into memory); checks the per-kind size.
- Never trusts the `Content-Type`, file name or extension: the format is decided
  from the bytes. Only PNG, JPEG and static WebP are accepted (no SVG, GIF or
  animations).
- Decodes with Pillow in a worker thread, refuses images over the per-kind side
  limit before decoding any pixel (decompression bombs), and caps concurrent
  decodes.
- **Re-encodes** the pixels: EXIF (GPS included), XMP, comments and any data
  appended after the image are gone; the EXIF orientation is applied first.
  Palette/CMYK/grayscale become RGB(A).
- De-duplicates by the SHA-256 of the stored bytes and kind (the same upload
  again answers `200` with the existing asset).
- Backgrounds also get a WebP thumbnail, at most 640 px wide.

Files are served from `GET /api/v1/assets/{id}` (and `/thumb`) with the stored
`Content-Type`, an `ETag`, `Cache-Control: public, max-age=31536000, immutable`,
`X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src
'none'; sandbox`. Any id that is not a known asset is a 404.

Storage sits behind the `AssetStorage` Protocol (`LocalDiskAssetStorage` today;
an S3 adapter needs no service changes). **The directory must be persistent**:
see "Persistent storage" below.

**Deleting** needs an editor of the tenant. What is protected is images **in use**: a delete is refused with
409 `asset_in_use` (and `usage: { maps, skins, publications }`) while a draft
map, a skin or any publication of the tenant references it, so a published map
can never lose its picture (usage counts every course of the tenant). The check
and the row delete are one SQL statement; it is not a lock, so a map that starts
using the image in the very same instant can still lose it. The row is deleted
first and the files after: if removing the files fails the asset is simply gone
(the failure is logged and the bytes become unreachable garbage), never
listed-but-broken.

Every asset has a `title` (default: the file name without extension), an
optional `credit` and the sanitized `originalFilename` (display text; stored
files are named by id only). A map whose `imageUrl` is `/api/v1/assets/{id}` must name
an existing `background` asset (422 `background_asset_not_found` /
`background_asset_wrong_kind`); any other URL is accepted as before.

### Persistent storage

Uploaded files (images and music) live in a **directory**, `ASSETS_DIR`; only
their metadata lives in the database. A container's own filesystem is thrown
away when the container is recreated (every `docker compose up` after an image
change, every redeploy), but the database survives. Without a volume that holds
the directory, each deployment leaves assets that are listed, and used by maps,
whose file no longer exists: playback and pictures answer 404.

So `ASSETS_DIR` must point to a path that is **mounted from outside the
container**. The image provides an empty `/data/assets` owned by the app user
(uid and gid **1001**, `appuser`) for that purpose; set `ASSETS_DIR=/data/assets`
and mount a volume there. The image deliberately declares no `VOLUME`: that would
make Docker create a fresh anonymous volume on every recreation and strand the
files in the previous one.

#### How the app protects itself

The first start with a writable directory generates a `storage_id`, keeps it in
the database (`app_meta` table) and writes it to `ASSETS_DIR/.rumbos-storage-id`.
Every start compares the two. If the database lists assets but the marker is
**missing or different**, the directory is empty or is not the one those assets
were stored in (an unmounted or replaced volume), and the app:

- logs an **ERROR** saying so and what to check;
- answers `"storage": "degraded"` on `GET /health/ready` (still HTTP 200: a wrong
  mount must not take the maps out of rotation; `"ok"` otherwise);
- refuses uploads with **503 `storage_unavailable`**, so new files do not land in
  the wrong place, and the `gc_assets` command refuses to run;
- keeps serving and listing as usual. Fix the mount and **restart** to clear it.

A new database with an empty directory is the normal first run: the marker is
created and nothing is reported. A database that predates this check (assets, but
no id yet) adopts the directory only if some of its newest files are in it, so
the deployment that introduces the check cannot bless an empty volume. A
directory that cannot be created or written stops the start with a message that
names it.

`STORAGE_FAIL_FAST=true` makes the degraded case **refuse to start** instead.
Use it in production when a restart policy and monitoring are in place: a wrong
mount then stops a rollout, loudly, instead of serving 404s. Leave it off if you
prefer the maps to stay readable while you fix the storage.

`GET /assets` items and `audioInfo` (draft and published) carry `available`:
`false` when a file of the asset (original or thumbnail) is missing from the
directory. It is checked on each request with a `stat`, is never stored, and is
not part of snapshots or hashes. Serving a missing file is a 404 (never a 500)
and logs `Asset <id>: the file is missing from storage ...`.

`python -m app.scripts.assets verify [--json]` is the read-only audit: it lists
every asset whose file is missing (tenant, kind, title, creation date, and the
maps, skins and publications that use it), prints the totals and exits **1** if
anything is missing or the directory is not the database's. It deletes and
modifies nothing. Run it after every deployment that touches storage.

#### Compose: bind mount (recommended for a single VPS)

A host folder is easy to see, back up with `rsync` or `tar`, and cannot be
removed by a Docker command.

```bash
sudo mkdir -p /srv/rumbos/assets
sudo chown 1001:1001 /srv/rumbos/assets      # the container's uid and gid
```

```yaml
services:
  app:
    image: rumbos-backend
    environment:
      ASSETS_DIR: /data/assets
      STORAGE_FAIL_FAST: "true"
    volumes:
      - /srv/rumbos/assets:/data/assets
      # On SELinux hosts (Fedora, RHEL, Rocky...) the container may not write to
      # a host folder until it is relabelled: add :Z, i.e.
      # - /srv/rumbos/assets:/data/assets:Z
```

#### Compose: named volume (alternative)

```yaml
services:
  app:
    image: rumbos-backend
    environment:
      ASSETS_DIR: /data/assets
    volumes:
      - rumbos-assets:/data/assets

volumes:
  rumbos-assets:
```

Docker creates the volume with the image's owner (1001), so no `chown` and no
SELinux flag are needed. Trade-offs: a named volume lives under
`/var/lib/docker/volumes`, is harder to reach for backups (use a throwaway
container, below) and **is deleted by `docker compose down -v` and by
`docker volume prune`** once nothing uses it; a bind mount survives both.

#### Migrating a deployment that is already running

Order matters: copy the files out of the running container **before** changing
anything, because recreating the container destroys them.

```bash
# 1. Where the files are now (empty output: the default, /app/data/assets).
docker compose exec app printenv ASSETS_DIR
# 2. Back up the database.
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > rumbos-$(date +%F).sql
# 3. Prepare the host folder and copy the files out of the running container.
sudo mkdir -p /srv/rumbos/assets && sudo chown 1001:1001 /srv/rumbos/assets
docker cp rumbos-backend:/app/data/assets/. /srv/rumbos/assets/    # the path from step 1
sudo chown -R 1001:1001 /srv/rumbos/assets
find /srv/rumbos/assets -type f | wc -l                            # not zero?
# 4. Only now edit the compose file (mount + ASSETS_DIR=/data/assets), then:
docker compose up -d --force-recreate app
# 5. Check.
docker compose logs app | grep -i storage
curl -s http://localhost:<published-port>/api/v1/health/ready    # "storage":"ok"
docker compose exec app python -m app.scripts.assets verify
```

The first start after step 4 finds assets in the database and their files in the
directory, and writes the marker. If `verify` lists missing files, they were lost
in an earlier deployment: re-upload them. If the app stays `degraded` although
the directory is the right one (the files are gone for good, or a restore lost
the marker), record it with `python -m app.scripts.assets storage-adopt --apply`
and restart; uploads and `gc_assets` work again from then on.

#### Backups

Back up the **database and the storage directory together**, and take the
database dump **first**: a file without a row is harmless garbage, a row without
its file is a broken asset.

```bash
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > rumbos-$(date +%F).sql
sudo rsync -a /srv/rumbos/assets/ /backups/rumbos-assets/          # keeps .rumbos-storage-id
# named volume:
docker run --rm -v rumbos-assets:/data:ro -v "$PWD":/backup alpine tar czf /backup/assets-$(date +%F).tgz -C /data .
```

Copy the whole directory, **dotfiles included** (`cp -a dir/.`, `rsync -a`;
not `cp dir/*`): `.rumbos-storage-id` is what tells the app it is the right
directory. **Test a restore** before you need one: load the dump into a scratch
database, put the files in a scratch directory, start the app against both and
run `assets verify`; it must exit 0.

Never run `docker compose down -v` or `docker volume prune` on a host whose
uploads live in a named volume without a backup.

#### Recovering files from orphaned volumes

If a compose file or image once created anonymous volumes for the uploads, the
files may still be in one that no container uses:

```bash
docker volume ls -f dangling=true                       # candidates (hash names)
docker run --rm -v <volume>:/v:ro alpine sh -c 'find /v -type f | head'
docker run --rm -v <volume>:/from:ro -v /srv/rumbos/assets:/to alpine cp -a /from/. /to/
sudo chown -R 1001:1001 /srv/rumbos/assets
```

Look for a layout of two-hex-digit folders holding files named by UUID. Restart
the app and run `assets verify`. Do not `docker volume prune` before you have
checked.

#### Later: object storage

Storage sits behind the `AssetStorage` Protocol, so an S3-compatible adapter
(MinIO, R2, ...) is the natural next step: it removes the volume, the ownership
and the backup-together problem. It is not implemented yet.

### Draft and published maps

Every editor endpoint reads and writes the **draft** (the normalized rows).
**Publishing** stores an immutable snapshot of it (title, background, settings,
default skin and rules, the skins involved as frozen copies, and the bubbles'
position/icon/skin/order) as publication `n` of that map; students read the
latest one through `/published/...`. Content bubbles are part of it (see
"Content bubbles"). Live data is never in the snapshot: bubble
`status`, the level `position`, `moodleCourseId` and `moodleSectionId` are
joined from the live rows. Bubble order is stored as the dense rank 0..n-1.

The draft's `draftHash` is the SHA-256 of the canonical JSON of the snapshot it
would produce (sorted keys, no whitespace, floats normalized to 12 significant
digits), so it does not depend on key order or number formatting. An editor
reviews `GET /course-maps/{id}/publication-state` and publishes with that
`draftHash`; if the draft moved in between, publish answers 409
`draft_changed_since_review`. Publishing runs in one `REPEATABLE READ`
transaction (retried once on a serialization failure) and refuses unchanged
drafts (409 `no_changes_to_publish`) and drafts whose background or skin images
no longer exist (422 `publish_invalid`, every problem listed).
`discard-changes` and `restore` load a snapshot back into the draft in one
transaction (they do **not** publish); skins that no longer exist are reset
with `skin_missing` warnings, and a 3D scene that is no longer in the registry
is dropped with a `scene_unknown` warning (see "3D view").

Because a tenant's skins are shared by its courses, editing or deleting a skin a map uses changes that
map's draft (it shows as `skinsChanged`) but never what students see until the
map is published again; `discard-changes` cannot undo a skin edit.

> For plugin tenants this **is** access control: drafts are editor-only and a
> student reads only the published map of its own course. In legacy mode there
> is no authentication, and "published" only means "what students are shown,
> consistently".

### 3D view

A map can show a hand-authored 3D world ("La Región de los Encuentros", built
with three.js) in addition to the flat map. The backend only stores **which
scene a map uses and which bubble is bound to which zone**, with optional ES/EN
text overrides. It does not serve 3D assets (textures and sprites are static
frontend files), does not call Moodle for this and stores no tokens or
credentials. Students only view; editors configure bindings in the editor.

**Scene registry.** `app/contexts/maps/domain/view3d/scenes.py` is a code constant mapping a scene id
to its number of zones (today `region-encuentros` -> 9). Adding a scene is a code
change deployed together with the frontend; maps store only the id, so it needs
no migration. `GET /view3d/scenes` serves it: `{ items: [{ id, zoneCount }] }`.
A generic 3D view for any course is not possible this way (the world is
hand-authored per scene).

**Contract.** `CourseMapRead.view3d` and `PublishedMapRead.view3d` are
`null` or `{ scene, bindings: [{ zoneId, bubbleId, title, description }] }`,
bindings ordered by `zoneId`. `title` / `description` are `null` or
`{ es?, en? }` (a language that was not given is absent, not `null`); the
frontend falls back to the activity name and the scene's own text.
`PUT /course-maps/{id}/view3d` takes that object (or a JSON `null`, which
removes the 3D view), needs `If-Match` (428 / 412 as everywhere), bumps the map
revision and replaces the scene and every binding in one transaction (a single
`UPDATE ... WHERE revision = :expected`), so one invalid binding changes
nothing. A request without any body is a 422, so a forgotten payload cannot
remove the view. 422 codes, checked in this order, with `detail = { code,
message, ...extras }`: `scene_unknown` (`scene`, `scenes`), `zone_out_of_range`
(`zoneIds`, `zoneCount`; valid zones are `0 <= zoneId < zoneCount`),
`duplicate_zone` (`zoneIds`), `duplicate_bubble` (`bubbleIds`),
`bubble_not_in_map` (`bubbleIds`). Malformed bodies (wrong types, unknown keys,
over-long text) are FastAPI's usual 422 with a list `detail`. Deleting a bubble
deletes its binding in the same transaction (foreign key cascade); the scene
stays.

**Text** is plain text. On write it is normalized to Unicode NFC, control
characters are removed (line breaks stay in descriptions, normalized to LF), it is
trimmed and limited to 120 characters (title) / 600 (description), counted after
cleaning. A language left empty after cleaning is not stored, and a title or
description with no language left is `null`. Nothing is ever interpreted; the
frontend renders it with `textContent`, but it is treated as untrusted anyway.

**Draft and published.** The 3D view is part of the map's content: the snapshot
holds it, `publication-state.changes.view3dChanged` reports a difference
(added, removed, another zone or bubble, or only a text), the published read
returns the frozen copy whatever the draft does afterwards, and publishing a
draft whose scene is not in the registry is a `publish_invalid` problem
(`scene_unknown`). `discard-changes` and `restore` recreate the scene and
bindings once the bubbles are back with their original ids; a binding whose
bubble could not be brought back (already reported as `bubble_not_restored`) or
whose zone is no longer in the scene is left out.

**Why the snapshot key is omitted, not `null`.** A map with no 3D view has no
`view3d` key in its snapshot. Snapshots published before this feature have no
such key either, so a draft that still has no 3D view builds the very same
canonical JSON, and hash, as that old publication: nothing shows up as an
unpublished change after the migration, and a map shows
`unpublished_changes` only once its 3D view actually changes. Writing
`"view3d": null` would change every existing hash. `tests/test_snapshot.py`
pins the hash of a snapshot in the old format, and `tests/test_migrations.py`
checks a publication made before the migration. The same rule applies to any
future optional snapshot field.

### Music

Each map can play background music. Music is a copyright exposure (we host and
stream audio to students of public institutions), so the model is built around
control and traceability.

**Two sources.** A map's music is an `audio` asset that is either

- a **library** track: curated by the operator with the CLI below, owned by no
  tenant, readable and selectable by every tenant, and impossible for an editor
  to change or delete (403 `asset_is_library`); or
- an editor's **own upload**, which belongs to their tenant (listing, quota,
  isolation as for images) and can be switched off with `AUDIO_UPLOADS_ENABLED`.

`GET /assets?kind=audio&scope=library|tenant` lists them (`tenant`, the default,
is the caller's own uploads). Quarantined tracks are never listed.

**Upload** (`POST /assets`, `multipart/form-data`, editors only): `file`,
`kind=audio`, `title`, `credit` (required, at most 300 characters), `license`
(optional, at most 120) and `rightsDeclared=true`. Errors: 503
`audio_uploads_disabled`; 422 `audio_rights_declaration_required` (missing or
not exactly `true`), `audio_credit_required`, `audio_invalid`, `audio_too_long`
(over ten minutes, with `maxSeconds`), `audio_quarantined` (the same audio was
taken down) and `invalid_asset_metadata` (a missing or over-long title, credit
or licence); 413 `asset_too_large` (8 MB); 507 when the tenant quota is full.
The same bytes are one asset: sending them again answers `200` with the
existing one.

**What is kept about the person:** only `uploaded_by_sub`, the launch's
pseudonymous user id (nothing for the anonymous legacy editor), and
`rights_declared_at`, with the licence text. The uploaded file name is not
stored. Neither appears in the API; the operator sees them with `assets list`.

**Parsing and cleaning** (`app/contexts/multimedia/infrastructure/audio.py`, no extra runtime dependency).
Nothing the client says is trusted: the container is decided from the bytes and
parsed strictly, and what is stored is **rebuilt from the audio alone**.

- *MP3*: only the run of MPEG Layer III frames is kept, so ID3v2/ID3v1/APE tags,
  cover pictures and anything appended to the file are gone. The frame
  parameters must stay constant and the audio must not be cut by data that is
  not audio.
- *M4A (AAC in MP4)*: `ftyp`, a `moov` rebuilt from an allow-list of boxes (so
  `udta`/`meta` with tags, artwork and GPS atoms, `uuid` XMP packets and `free`
  padding are gone, and the clock fields are zeroed) and an `mdat` holding only
  the bytes the sample tables point at. The index goes first ("fast start").
  Encrypted tracks (`drms`/`enca`/`sinf`, the `M4P ` brand), fragmented files,
  non-AAC codecs (ALAC, MP3-in-MP4), several tracks and references to data
  outside the file are refused.
- The duration comes from the frames or the sample table, never from a header
  that can claim anything.
- The SHA-256 (also the `ETag`) is computed over the stored bytes.
- Raw AAC (ADTS), WAV, OGG and everything else are `audio_invalid`.
- An MP4 with a video track (`vide` handler) is refused with 422
  `audio_has_video`. Audio is not extracted from video: the editor extracts it
  first (`ffmpeg -i in.mp4 -vn -c:a copy audio.m4a`).

`mutagen` is a development dependency only: tests use it as an independent
parser to check that cleaned files still read and carry no tags.

**Covers.** An audio track may have a picture. The cover is always **an asset of
its own** (`kind=cover`), built by the image pipeline and never the bytes the
editor or the audio file supplied: it is decoded and verified, checked against
the decompression-bomb guard, centre-cropped to a square, shrunk to at most
512x512, stripped of all metadata (EXIF, ICC, XMP, text chunks) and re-encoded
as WebP (transparency is kept). Accepted input: PNG, JPEG or static WebP, at most
`ASSETS_MAX_COVER_SIDE` (2048) pixels a side and `ASSETS_MAX_COVER_BYTES` (2 MB).
Animated images, SVG, GIF and anything else are refused.

- *Where it comes from.* `POST /assets` (`kind=audio`) accepts an optional
  multipart part `cover`. Without it, the artwork inside the audio is used (MP4
  `covr`, ID3 `APIC`/`PIC`; the front cover is preferred, else the first
  picture). The audio file that is stored never carries the artwork.
- *A cover the editor sent has to be good*: 422 `cover_invalid` or 413
  `cover_too_large`, and nothing is stored. *Artwork found inside the audio never
  fails the upload*: if it is corrupt, hostile, animated, over the limits or in an
  unknown format it is dropped and the response (`POST /assets` now answers the
  asset plus `warnings: []`) carries `"warnings": ["cover_dropped"]`.
- `PUT /assets/{id}/cover` (multipart `file`; 200 with the track) sets or replaces
  the cover, `DELETE /assets/{id}/cover` (204, also when there is none) removes
  it. Errors: 404 for a track that is not the tenant's (or is not audio or is
  quarantined), 403 `asset_is_library` for a library track, 413
  `cover_too_large`, 422 `cover_invalid`, 503 `audio_uploads_disabled`. Audio
  assets carry `coverAssetId` and `coverUrl` (both `null` without a cover); the
  cover asset itself appears in `GET /assets?kind=cover` only, with the `tracks`
  usage count.
- *Ownership.* A cover belongs to the tenant of its track (global for a library
  track), counts in the tenant's quota and is deduplicated by content, so one
  album picture used by several tracks is stored once. The track is what refers
  to it: it is protected from `DELETE /assets/{id}` (409 `asset_in_use` with a
  `tracks` count) and `gc_assets` while a track uses it, and deleting or
  replacing the track releases it (unless another track still uses it).
- *Takedown.* A cover is served like any asset (immutable cache, `nosniff`, `image/webp`),
  but only while at least one track that uses it is not quarantined: quarantining
  the track hides its cover and `release` restores both. A cover cannot be
  quarantined on its own (the CLI says so); quarantine its track.
- The rights declaration, `uploaded_by_sub` and the licence apply to the audio
  and its cover as a unit.

**Serving and `Range`.** `GET /assets/{id}` (and `HEAD`) honours a single
`Range`: `206` with `Content-Range`, `416` with `Content-Range: bytes */size`
when nothing of the file lies in the range, and the whole file (`200`) for
ranges it does not honour (other units, several ranges, nonsense). `If-Range`
with the current `ETag` keeps the range, anything else gets the whole file;
`If-None-Match` is evaluated first. Every response says `Accept-Ranges: bytes`
and keeps `X-Content-Type-Options: nosniff`, the stored `Content-Type` and the
immutable cache headers. iOS Safari will not play audio it cannot seek in. With
CORS on, `Range`/`If-Range` are allowed request headers and
`Content-Range`/`Accept-Ranges`/`ETag` are exposed. (A ranged request reads the
whole stored file, at most 8 MB, and slices it.)

*Behind nginx:* a plain `proxy_pass` forwards `Range` and the `206` back
untouched. If you turn on `proxy_cache` for `/api/v1/assets/`, make sure ranged
requests still work (the cache must either hold the full file or use the
`slice` module), and do not gzip audio. This repository does not contain the
nginx configuration, so this was not checked against it.

**In the map.** `settings.audio` is `null` or `{ assetId, volume (0..1, default
0.4), loop (default true), startAfterInteraction (default false) }`, set through
`PUT /course-maps/{id}/appearance` like the rest of the settings (one
transaction, nothing is written if anything is invalid). The asset must exist,
be `audio`, belong to the tenant or the library and not be quarantined, else
422 `audio_asset_not_found` / `audio_asset_wrong_kind` (another tenant's track
simply does not exist for you). `CourseMapRead.audioInfo` and
`PublishedMapRead.audioInfo` are `null` or `{ title, credit, durationSeconds,
available, license, coverUrl }` (read-only): a draft reads them live from the
asset, a publication freezes `title`, `credit` and `durationSeconds`. The rest is
read from the track on every request, for drafts and publications alike, and is
never part of a snapshot or of its hash: `available` (false when the audio file
is missing, see "Persistent storage"), `license` and `coverUrl` (`null` when the
track has no licence text or no cover). Changing a track's licence or cover
therefore never turns a published map into "unpublished changes".
`publication-state.changes.audioChanged` reports any difference in the music,
its settings or the frozen description; `settingsChanged` does not include music.

A map's music counts as a use of the asset: the `maps` and `publications`
counts, `DELETE /assets/{id}` (409 `asset_in_use`) and `gc_assets` all see it.
`discard-changes` and `restore` put the snapshot's music back, or drop it with
an `audio_unavailable` warning if the track has been deleted or taken down.

**Hash stability.** `settings.audio` and the top-level `audioInfo` are omitted,
never `null`, when a map has no music (the same rule as `view3d`), so every map
published before this feature still reports `up_to_date`.
`tests/test_snapshot.py` pins the stored form of settings without music and
`tests/test_migrations.py` checks a publication made before the migration.
Covers did not change any snapshot: `snapshot.py` writes only `title`, `credit`
and `durationSeconds` into `audioInfo`, and `tests/test_cover_read_models.py` pins
the hashes that `main` produced before covers existed.

**Curating the library and taking tracks down** (the operator's CLI, run with
the app's environment):

```
python -m app.scripts.assets import-audio --file song.mp3 \
    --title "Brisa" --credit "Ana Perez, CC BY 4.0" [--license "CC BY 4.0"] \
    [--cover cover.jpg]
python -m app.scripts.assets list
python -m app.scripts.assets quarantine <asset-id> --reason "Complaint from X, ticket 42"
python -m app.scripts.assets release <asset-id>
python -m app.scripts.assets history <asset-id>
```

`import-audio` runs the same checks as an upload and makes a library track; it
does not depend on `AUDIO_UPLOADS_ENABLED` or any quota, the operator vouches
for the rights, and library tracks are never garbage-collected. `--cover` gives
the track a picture through the cover pipeline (a bad file fails the import);
without it the artwork inside the file is used, and if that cannot be used the
track is imported anyway and the command says so. `list` shows every audio track
(the library's and each tenant's) with whether it has a cover, its tenant, the
uploader's pseudonymous id, when the rights were declared, its state and its
usage.

**Takedown procedure.**

1. Find the asset: the id is in the URL (`/api/v1/assets/<id>`); `assets list`
   shows who uploaded it and when they declared the rights.
2. `assets quarantine <id> --reason "<who asked, ticket>"`. It takes effect at
   once: the asset answers 404 (ranged requests included), disappears from
   lists and pickers, cannot be chosen (and cannot be uploaded again:
   `audio_quarantined`), and maps that use it keep working without music.
   Published snapshots keep their frozen reference, but readers are no longer
   shown the music; the draft's `publication-state` then reports `audioChanged`
   so an editor can republish.
3. **Purge the proxy or CDN cache** for `/api/v1/assets/<id>`: responses are
   `immutable` for a year, so a cache in front will keep serving the file.
   Browsers that already hold a copy cannot be recalled, but nothing refers to
   the track any more.
4. Keep the complaint. Every quarantine and release is recorded with its reason
   and time in the asset's audit trail (`assets history <id>`) and in the log
   (`rumbos.assets`).
5. `assets release <id>` undoes it, for example if the complaint is withdrawn.
   The bytes stay on disk while any map or publication still refers to the
   track; once nothing does (editors republish, old publications are pruned by
   `PUBLICATIONS_KEEP`), an own upload is removed by `gc_assets --apply`. There
   is no command yet to erase a library track.

> **Legal notice.** The code only checks that `rightsDeclared` is `true` and that
> a credit exists; it cannot know whether the declaration is true. The text the
> editor sees when declaring their rights (in the frontend), the credit
> conventions, the terms under which institutions upload music and the way
> complaints are handled are legal matters, and the wording has to be reviewed by
> whoever is responsible for them before audio uploads are enabled in
> production.

### Content bubbles

Not every bubble is a Moodle activity: an editor can also write an introduction
or a note. A bubble has a `kind`: `activity` (the default; every bubble that
existed before) or `content`, which has `activityId: null` and a `content`
object that belongs to that one bubble (no reuse across bubbles). Content
bubbles take part in the guided path (`sequence`), the order endpoint, the 3D
zone bindings, publishing and restore like any other; they open nothing in
Moodle, so `activities` and `resolved` ignore them.

`POST /course-maps/{id}/bubbles` takes `{ kind: "content", content, x, y, icon? }`
and `PATCH .../bubbles/{id}` takes `content` (the whole object is replaced; it is
a content edit, so `If-Match` applies). `GET /auth/me` answers
`{ role, courseId, features: { widgets } }` so the frontend knows what to offer.

There are **two tiers**, on purpose:

1. **Blocks** (`type: "blocks"`): data, validated by the server, never HTML.
   `body = { schemaVersion: 1, blocks }` with at most 40 blocks and 20 KB, each
   one of `heading` (level 2 or 3), `paragraph` (plain text, newlines kept),
   `image` (an `assetId` of a `kind=image` or `background` asset of the tenant
   that is not taken down, and **required** `alt`), `video` (`provider`
   `youtube` or `vimeo` plus a `videoId` matching `^[A-Za-z0-9_-]{6,32}$`; a
   free URL is never accepted), `link` (`https` only, no credentials, no
   whitespace or control characters, host in ASCII/punycode) and `divider`.
   Text is Unicode NFC with control and direction-override characters removed
   (newlines survive only in paragraphs) and its length is counted after that.
   Unknown fields are rejected and only the camelCase spelling is accepted. The
   frontend renders blocks with its own components, so there is nothing for the
   server to sanitize.
2. **Widgets** (`type: "widget"`): author-written HTML, CSS and JavaScript
   (`html` up to 200 KB, plus a required `altText` up to 300 characters). They
   are **off for every tenant** until an operator turns them on.

Both have a `title` (1 to 120) and `autoOpen` (`never` | `first_visit`).

**The server does not sanitize widget HTML, and that is deliberate.** Removing
the dangerous parts of arbitrary HTML and JavaScript on the server is an arms
race that cannot be won, and a half-sanitized widget would look safe while not
being so. The server only checks that the `html` is non-empty, valid UTF-8 text
within the size limit, and stores and publishes it byte for byte. **The real
isolation lives in the frontend**, which must run a widget only inside an
`<iframe sandbox>` with no `allow-same-origin` (so it has an opaque origin and
cannot read the app's token, storage or DOM), preferably served with its own
restrictive CSP. This service sends no widget to anybody's origin itself: it
returns the string. A frontend that renders a widget outside that sandbox
breaks the model; there is nothing the backend can do about it.

**The flag.** `tenants.widgets_enabled` defaults to `false`.

    python -m app.scripts.tenants set --issuer https://moodle.uni.edu --widgets on
    python -m app.scripts.tenants set --issuer https://moodle.uni.edu --widgets off
    python -m app.scripts.tenants list      # shows widgets=on|off

The change is logged. With the flag off, creating a widget bubble or replacing a
bubble's content with a widget answers 403 `widgets_disabled`; everything else
keeps working: widgets that already exist stay, can be moved, restyled, deleted
or replaced by blocks, and **published maps keep returning the frozen content
whatever the flag says now** (the frontend decides whether to run it).
Restoring a publication brings widget bubbles back as published and adds a
`widgets_disabled` warning when the flag is off.

*Who should be allowed to turn widgets on.* A widget is code written by a
teacher and run in every student's browser. Turn it on only for an institution
that accepts that: it has editors it trusts (the editor role is whatever the
Moodle plugin grants), a frontend deployed with the sandbox above, and someone
accountable for what its teachers publish. It is per tenant and not per user on
purpose: the server cannot tell a careful author from a careless one. Do not
enable it for a site you cannot reach if something goes wrong; turning it off
stops new widgets immediately, but a widget already published keeps being served
until its bubble is replaced and the map published again.

**Errors.** Content problems are `422 content_invalid` with
`detail.problems: [{ path, code, message }]`, every problem at once (`path` such
as `body.blocks[2].url`; codes include `required`, `unknown_field`, `too_short`,
`too_long`, `too_many_blocks`, `unknown_type`, `invalid_value`, `invalid_url`,
`invalid_video_id`, `invalid_utf8`, `asset_not_found`, `asset_wrong_kind`,
`not_a_content_bubble`). Messages never echo the input. Sizes are
`413 content_too_large` with `limitBytes` and `scope` (`bubble`: a blocks body
over 20 KB or widget HTML over 200 KB; `map`: all the content of a map over
1 MB, the bubble being replaced not counted twice). The map budget is checked
before the write; two simultaneous writes can overshoot it slightly.

**Publishing.** A content bubble's snapshot entry has `kind: "content"` and its
`content` and no `activityId`; an activity bubble's entry has exactly the shape
it always had, so every publication made before content bubbles still hashes the
same and reads as `up_to_date` (a migration test checks it). `publication-state`
gains `changes.contentChanged`. The images a map's content shows are listed in
the publication's asset ids, so they cannot be deleted while a publication
uses them, and they count under `maps` in an asset's `usage` while a draft does.

### Welcome curtain

A map can also open with an ordered flow of steps (welcome, video, HTML/CSS, PDF,
quiz) through `settings.welcome.steps`; it replaces the fields below and is
documented in [docs/WELCOME-FLOW.md](docs/WELCOME-FLOW.md). The rest of this
section describes the single curtain, which is unchanged.

`settings.welcome` configures the full-screen entry screen a student sees before
the map: a title, a message and an optional welcome video. It is part of the map
settings, so it is saved with `PUT /course-maps/{id}/appearance` (same
`If-Match` rules) and flows through draft, publish, history, discard and restore
like the rest; `publication-state.changes.settingsChanged` covers it.

```
welcome: {
  enabled: bool            (default true; false turns the curtain off)
  title: string | null     (1..120 characters; null: the default title)
  message: string | null   (at most 300 characters; newlines kept)
  video: { provider: "youtube" | "vimeo", videoId } | null
  playOnEnter: bool        (default true; only meaningful with a video)
  show: "first_visit" | "always"   (default "first_visit")
} | null
```

`null` or absent means all defaults: enabled, default title, no video, first
visit only. Reads always return the complete object; writing `null` (or the
defaults) clears it. Whether a student has already seen the curtain is kept by
the browser, not here.

**Text** is plain text: Unicode NFC, control characters removed (newlines are
kept in `message` only), ends trimmed, and never interpreted as HTML. **The only
placeholder allowed is `{curso}`** (the course name, filled in by the frontend).
Any other `{...}` (`{nombre}`, `{}`, `{CURSO}`, `{{curso}}`) is refused with the
code `welcome_invalid_placeholder`; a lone `{` or `}` is just text.

**Video** follows the same rules as a video block of a content bubble: a
provider and an id matching `^[A-Za-z0-9_-]{6,32}$`, never a URL.

**Errors.** Problems under `settings.welcome` are
`422 welcome_invalid` with `detail.problems: [{ path, code, message }]` (`path`
such as `title` or `video.videoId`; codes include `required`, `unknown_field`,
`too_short`, `too_long`, `invalid_type`, `invalid_value`, `invalid_video_id`,
`welcome_invalid_placeholder`). Messages never echo the input. If something else
in the body is wrong too, the usual validation answer lists everything. Nothing
is written unless the whole appearance is valid.

**Hash stability.** A curtain that is all defaults is left out of the stored and
snapshot JSON, so every publication made before it existed hashes the same and
reads as `up_to_date` (a migration test checks it, and no migration is needed:
settings are JSON). Restoring a publication without a curtain clears it.

### Concurrent edits (`If-Match`)

`CourseMapRead.revision` and `BubbleRead.version` start at 1 and travel as the
`ETag` (`"3"`) of single-resource responses. Guarded writes must send the number
they are based on as `If-Match: "3"`: `PATCH /course-maps/{id}`,
`PUT .../appearance`, `PUT .../view3d`, `POST .../discard-changes`,
`POST .../publications/{n}/restore` (map revision) and `PATCH`/`DELETE .../bubbles/{id}` (bubble version; the PATCH
only when the body has `x`, `y`, `icon` or `skinId`). Missing header: 428
`precondition_required`; malformed: 400 `invalid_if_match`; stale: 412
`version_conflict` with `currentRevision` / `currentVersion`. Each guarded write
is a single `UPDATE ... WHERE revision = :expected` that also adds 1, so of two
editors on the same number exactly one wins. A PATCH with **only** `status` is
live demo data: it needs no `If-Match` and does not bump the version. Creating
maps/bubbles and the two `order` endpoints are not guarded. Replacing a content
bubble's `content` is a content edit and so is guarded like `x` or `icon`.

### Operations

Run from the project root with the app's environment (`POSTGRES_*`, ...).
Both are **dry runs unless `--apply` is given**.

- **Required deploy step:** `python -m app.scripts.publish_existing_maps --apply`
  after migrating. Maps created before publishing existed have no publication
  and are invisible to students until this publishes them as #1 ("Publicación
  inicial (migración)"). Only maps with at least one bubble and no publication
  are touched, so it is safe to run again.
- `python -m app.scripts.tenants` and `python -m app.scripts.purge_auth`: see "Tenants and authentication".
  `python -m app.scripts.tenants set --issuer <iss> --widgets on|off` is how a
  tenant is allowed widgets (see "Content bubbles").
- `python -m app.scripts.assets`: the audio library and takedowns, see "Music";
  `verify [--json]` (read-only: assets whose files are missing, exit 1 if any)
  and `storage-adopt`, see "Persistent storage".
- `python -m app.scripts.gc_assets [--older-than-days 7] [--apply]` lists, and
  with `--apply` deletes, assets that no map, skin or publication uses and that
  are older than the threshold, reporting the bytes reclaimed. It uses the same
  usage rule as `DELETE /assets/{id}` (maps' music and the images of content
  bubbles included). Library tracks are
  never collected. It refuses to run while the storage is degraded.

### Demo skin pack

`uv run python scripts/make_demo_skin_pack.py` writes an original set of six
256x256 transparent PNGs (`available`, `locked`, `next`, `inProgress`,
`complete`, `hover`, all on identical artboards) to `tmp/demo-skin-pack/`
(git-ignored). Upload them as `kind=bubble` assets and reference them from an
image skin to exercise the whole pipeline. It is **test-fixture material, not
production art**: real skin art is a separate deliverable.

## API

**Every route is served under `/api/v1`** (`/api/v1/course-maps`,
`/api/v1/published/course-maps`, `/api/v1/assets`, `/api/v1/skins`,
`/api/v1/health`, ...), and so is the documentation: `/api/v1/docs`,
`/api/v1/redoc` and `/api/v1/openapi.json`. The paths listed below are written
relative to that prefix. The prefix is defined once, in `app/core/paths.py`.

The URLs the API returns include it too: an asset's `url` is
`/api/v1/assets/{id}` (and `thumbUrl` `/api/v1/assets/{id}/thumb`), and a map
background served by this API is stored as `imageUrl: "/api/v1/assets/{id}"`.
Maps created before the prefix existed are rewritten by migration
`c9d2e5f8a416`, which also fixes the stored publications and their hashes, so
nothing shows up as an unpublished change. A proxy in front of the API needs
no path rewriting.

A Moodle course can have several maps ("levels"). Each map has a `position`
among its course's maps and may be tied to one Moodle section
(`moodleSectionId`, a section id, never a module id). A map's `moodleCourseId`
never changes after creation.

- `GET /course-maps?moodleCourseId=&q=&limit=&offset=`: list (`limit` default
  24, max 100). With `moodleCourseId` the items are the course's levels in
  `position` order; otherwise `updatedAt` desc. Items carry `bubbleCount` and
  `completeCount`.
- `POST /course-maps` (appended as the course's last level),
  `PATCH /course-maps/{id}`, `DELETE /course-maps/{id}` (its bubbles go with
  it, freeing their activities), `GET /course-maps/{id}` (database only, never
  calls Moodle).
- `PUT /course-maps/order` `{ moodleCourseId, mapIds }`: reorders a course's
  maps; `mapIds` must be exactly its maps (422 `order_mismatch`).
- `PUT /course-maps/{id}/appearance` `{ settings, defaultSkinId, skinRules }`:
  replaces the map's presentation settings (mode, fit, initial view, path style,
  ambient effects, intro, welcome curtain), its default skin and its per-activity-type skin rules
  (`{ modname, skinId }`) in **one transaction**: all or nothing (422
  `skin_not_found`, `duplicate_skin_rule`). Settings are always read through the
  `MapSettings` model, so missing keys (or an empty `{}` column) read as defaults;
  unknown keys are rejected on write.
- `GET /view3d/scenes` and `PUT /course-maps/{id}/view3d`: the 3D scene and
  zone bindings; see "3D view".
- `PUT /course-maps/{id}/bubbles/order` `{ bubbleIds }`: the guided path.
  Must be exactly the map's bubbles (422 `order_mismatch`); sets `sequence`
  0..n-1. Only this endpoint changes `sequence`.
- `POST|PATCH|DELETE /course-maps/{id}/bubbles[/{bubbleId}]`. An activity can
  have one bubble per **course**, on any of its maps. A bubble is `kind`
  `activity` (default) or `content`, whose `content` is written in Rumbos: see
  "Content bubbles".
- `GET /course-maps/{id}/activities?includeHidden=&onlySection=`: the course's
  activities, with `sectionId`, `placed` (on any map of the course) and
  `placedInMapId`. `onlySection=true` keeps only the map's section (ignored for
  a map without one).
- `GET /course-maps/{id}/resolved?includeHidden=`: each bubble's
  `availability` (`available`, `hidden`, `missing`, `unknown`) and the
  `moodleStatus` (`live`, `cached`, `unavailable`). Moodle outages answer 200.
- `POST /assets` (201, or 200 for already-known content; optional form fields
  `title`, `credit`; audio also takes `license`, an optional `cover` file and
  needs `rightsDeclared=true`, see "Music"; the answer carries `warnings`),
  `PUT`/`DELETE /assets/{id}/cover` (see "Music"), `GET /assets?kind=&q=&scope=tenant|library&limit=&offset=` (the
  tenant's own assets, or the shared audio library; newest first, with `usage`
  counts and `available`, false when a file is missing from the storage),
  `PATCH /assets/{id}` (`title`, `credit`),
  `DELETE /assets/{id}` (409 while in use), `GET /assets/{id}` (also `HEAD`;
  honours `Range`), `GET /assets/{id}/thumb` (backgrounds and images). A map's
  `imageUrl` may be a bundled frontend path or `/api/v1/assets/{id}`; its music
  is `settings.audio` (see "Music").
- `GET /course-maps/{id}/publication-state`, `POST .../publish`,
  `GET .../publications?limit=`, `POST .../discard-changes`,
  `POST .../publications/{n}/restore`: see "Draft and published maps". Map list
  items carry `publication: { status, number, publishedAt }`.
- `GET /published/course-maps?moodleCourseId=&limit=&offset=`,
  `GET /published/course-maps/{id}` (404 `not_published`) and
  `GET /published/course-maps/{id}/resolved?includeHidden=`: the student view
  (maps with at least one publication only). `resolved` uses the same resolver
  and Moodle cache as the editor's.
- `GET /skins`, `POST /skins`, `PATCH /skins/{id}`, `DELETE /skins/{id}`: how
  bubbles look. A skin is a validated `config` (`kind` `procedural` or
  `image`; every key is checked, unknown ones rejected). Image skins reference
  bubble assets per state, and all of a skin's state images must have the same
  width and height. Four built-in skins (Orbe, the default, Insignia, Pin,
  Hexágono) are seeded by a migration; they cannot be edited or deleted (403
  `skin_is_builtin`). Deleting a skin clears it from the bubbles and maps that
  used it. `PATCH` on a bubble also takes `skinId` (nullable); bubbles carry a
  `sequence` (their place in the guided path; new ones go last).
- `GET /health` (liveness) and `GET /health/ready` (database `SELECT 1`; 503 if
  it fails; never calls Moodle). The readiness body also says `storage`: `"ok"`
  or `"degraded"` (see "Persistent storage"); it never changes the status code.

Conflicts (409) carry `detail: { code, message }`: `map_already_exists_for_section`,
or `activity_already_placed` (plus `courseMapId` and `courseMapTitle` of the map
that already holds the activity).

`includeHidden=true` is only reachable by editors (the endpoints that take it are
editor-only, and Moodle-backed, so legacy tenant only).
