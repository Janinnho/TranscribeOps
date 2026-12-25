# Updating TranscribeOps

This guide covers updating an existing TranscribeOps deployment to the latest version from GitHub. Your local configuration (`docker-compose.yml`, `.env`) and named volumes (database, uploads, model cache) are preserved.

Database migrations run automatically on app start — both for the web app (`_apply_migrations()` in `app/__init__.py`) and for the Model API's admin DB (`init_db()` in `whisper-api/admin/db.py`). No manual schema steps required.

---

## Release notes 1.6.2

Parakeet can prioritize dictionary terms during recognition. [Word boosting](api-reference.md#parakeet-word-boosting) defaults to off and can be enabled per speech model.

Rebuild and update the Model API, web app and worker images together. The web app adds the database columns at startup. Dependency updates include NeMo 3.1 and Transformers 5. Model management renders status messages as text and the API keeps internal error details private.

---

## Release notes 1.6.1

Cohere Transcribe 2 and Nano now support Verbatim (`verbatim`) and Clean (`clean`) in the web app and [both APIs](api-reference.md#transcript-mode).

Update the Model API, web app and worker together. The web app adds the model settings and per-job mode columns automatically on startup. Existing models keep their previous behavior. Enable the selector for each Cohere entry under **Admin → Speech Models → Transcript mode**.

---

## Release notes 1.5.1

Patch release. No database migration.

- **Authlib 1.9.5.** The web app moves from 1.9.1 to 1.9.5. This closes CVE-2026-114615: `authlib.jose` no longer accepts an OpenSSH public key or certificate as an HMAC secret, so a public key that verifies RS256 or EdDSA cannot be reused to forge HS256. The same range also limits ID-JAG access tokens to the assertion's `scope` claim, refuses OpenID `response_mode=form_post` when the redirect URI is not `http` or `https`, and resolves ID-JAG users with `iss` and `sub` together. TranscribeOps is an OIDC client (Flask integration on requests), not an authorization server. Sign-in, the nonce on the authorization redirect, and ID-token checks are unchanged. No new secrets.
- **Celery worker.** A fresh image resolved kombu 5.7.0. That release still imports `packaging` from the Redis transport, but only installs it with the redis extra, which Celery does not install. The worker crash-looped with `ModuleNotFoundError: No module named 'packaging'`. kombu is pinned to 5.7.0 and packaging to 26.3, the version kombu's redis extra requires and the one the 1.5.0 image already had.

---

## Release notes 1.5.0

Performance release. No database migration.

- **Parakeet ONNX threads.** The default is about half the CPUs the process can use (`sched_getaffinity`, otherwise `cpu_count`), at least 1 and at most 8. `PARAKEET_ONNX_NUM_THREADS` still overrides that, including values above 8. The effective count is logged, and the log says when the cap of 8 applies.
- **Parakeet ONNX windows.** Long audio is read once as 16 kHz mono PCM and sliced in memory. The per-window ffmpeg process and the Python float list are gone. The samples match the previous windows.
- **Timings.** Every Parakeet ONNX transcription logs audio duration, convert / decode / diarize time, and RTF, including short clips.
- **Web app splitting.** Chunk and speaker-reference ffmpeg commands put `-ss` before `-i`, so a later chunk does not decode the file from the start. Chunk boundaries are unchanged. Split chunks are uploaded as MP3 (`audio/mpeg`) with a matching filename. A file too small to reach a duration limit (under 1 kbit/s) skips ffprobe.
- **Status polling** starts at 0.25 s and backs off to 2 s.
- **Celery** builds the Flask app once per worker process and reuses it.

---

## Release notes 1.4.1

Patch release. No database migration.

- **Model API admin UI** has a favicon (the purple TranscribeOps mark) on the dashboard, models, instances, API keys, sign-in, and disabled pages.
- **Admin pages are usable on a narrow screen.** The top bar collapses behind a menu button, system and model cards use the full width, and wide tables scroll inside the page instead of stretching it.
- **Dependency updates** for the web app: SQLAlchemy 2.1.6, OpenAI SDK 3.37.0 (the app talks to OpenAI over HTTP with `requests` and does not import this package), Authlib 1.9.1, Werkzeug 3.1.9, python-dotenv 1.2.4, gunicorn 26.2.0, WTForms 3.3.1. The Model API image moves to gunicorn 26.2.0 and requires huggingface_hub 0.36.2 or newer, still below 1.0 because WhisperX does. Vendored front-end assets are Bootstrap 5.3.8, Bootstrap Icons 1.13.2, and marked 15.0.12.
- **Not updated:** NeMo stays on 2.7.3 (3.0.0 is a major split that can fight the WhisperX torch pin). sherpa-onnx stays on 1.13.8 (2.0.0 is a major; 1.13.8 is the build the Parakeet ONNX graphs were checked against). marked stays on the 15.x line.

---

## Release notes 1.4.0

New speech engine **Parakeet ONNX** (`parakeet_onnx`, sherpa-onnx) in the existing Model API image. No database migration. From the admin UI on port 8000 you can download:

1. **Parakeet Ultra** (`parakeet-ultra`) — sherpa-onnx int8 export of Moondream Parakeet Ultra (CC-BY-4.0), about 653 MB. Stronger German and English than NVIDIA `parakeet-tdt-0.6b-v3`, same 25 European languages.
2. **Parakeet Redux** (`parakeet-redux`) — sherpa-onnx export of Moondream Parakeet Redux (CC-BY-4.0). The download is about 397 MB; the Photon ternary weights are about 178 MB. Aimed at CPU. Same 25 languages.

Create an instance (or switch the main engine) with engine **Parakeet ONNX**, then call `/v1/audio/transcriptions` with `model=<instance name>`. The default image runs both models on CPU. `device=cuda` falls back to CPU unless this sherpa-onnx build includes the CUDA provider (the PyPI wheel does not). Compute type is ignored. Optional environment variables, none of them secrets: `PARAKEET_ONNX_CHUNK_SECS` (default 30), `PARAKEET_ONNX_CHUNK_OVERLAP_SECS` (default 2), `PARAKEET_ONNX_NUM_THREADS`, `PARAKEET_ONNX_PROVIDER`.

WhisperX and NeMo dependency pins are unchanged.

---

## Release notes 1.2.2

The Model API (whisper-api) has been restructured: **port 8000 is now the single entry point**, and the model is selected via the `model` parameter (instance name = alias). Details in the [Model API docs](whisper-api.md). For existing deployments this means:

1. **Instance ports (8100–8120) are internal-only now.** Workers bind to localhost and are no longer reachable from outside. Clients that used to call an instance port directly must switch to `http://<host>:8000` + `model=<instance name>`. Inside the same pod/compose network the old URLs keep working for a transition period. Publishing the port range (e.g. `-p 8100-8120:8100-8120`) can simply be removed.
2. **Unknown `model` values now return `404`** instead of silently transcribing with the loaded model. Valid values remain `whisper-1` (main engine), the main engine's model name, and all instance names. Check external clients if in doubt.
3. **The admin DB migrates automatically** (new columns `timeout_secs`, `idle_unload_secs`, `last_used_at` on the instances table). Existing instances get the default timeout of 600 s — matching the previous behavior (gunicorn timeout). The web app database has no schema changes in 1.2.2.
4. **Recommended follow-up:** speech-model entries in the web app that point at instance ports (e.g. `http://localhost:8110/...`) should be switched to `http://localhost:8000/v1/audio/transcriptions` with `model_id` = instance name.
5. **New, no migration needed:** per-model timeout + RAM unloading in the admin UI, dictionary correction for the main engine (WhisperX) and NeMo ≥ 2.x, replacement rules (`source=target`) in the dictionary, and the "Parakeet Primeline (German)" catalog model.

---

## Before You Update

1. **Note your deployment mode** — rootless (no `sudo`) or rootful (with `sudo`). The container engine keeps **completely separate** storage for both modes; running the update without `sudo` when you deployed with `sudo` will update a different instance and leave your production untouched.
2. **Back up the database** (recommended):

   ```bash
   # Rootless
   docker run --rm -v transcribeops-db:/data -v "$(pwd)":/backup \
     alpine tar czf /backup/db-backup-$(date +%Y%m%d).tar.gz /data

   # Rootful — prepend sudo
   sudo docker run --rm -v transcribeops-db:/data -v "$(pwd)":/backup \
     alpine tar czf /backup/db-backup-$(date +%Y%m%d).tar.gz /data
   ```

   Replace `docker` with `podman` if you use Podman.
3. **Check disk space** — a full rebuild with `--no-cache` can temporarily need 5–10 GB extra.

---

## Variant 1 — Full Stack (Compose)

This covers Option 1 and Option 2 from the [main README](../../README.md#-deployment-options): the web app together with worker, Redis, and optionally Whisper, all started via `docker compose` / `podman compose`.

### Docker (rootless)

```bash
cd /path/to/TranscribeOps && \
git fetch origin && \
git reset --hard origin/main && \
docker compose build --pull --no-cache && \
docker compose up -d --force-recreate && \
docker image prune -f
```

### Docker (rootful)

```bash
cd /path/to/TranscribeOps && \
sudo git fetch origin && \
sudo git reset --hard origin/main && \
sudo docker compose build --pull --no-cache && \
sudo docker compose up -d --force-recreate && \
sudo docker image prune -f
```

### Podman (rootless)

```bash
cd /path/to/TranscribeOps && \
git fetch origin && \
git reset --hard origin/main && \
podman compose build --pull --no-cache && \
podman compose up -d --force-recreate && \
podman image prune -f
```

### Podman (rootful)

```bash
cd /path/to/TranscribeOps && \
sudo git fetch origin && \
sudo git reset --hard origin/main && \
sudo podman compose build --pull --no-cache && \
sudo podman compose up -d --force-recreate && \
sudo podman image prune -f
```

### What each step does

1. `git fetch origin` — downloads the latest commits from GitHub.
2. `git reset --hard origin/main` — moves the working copy to the latest commit. `docker-compose.yml` and `.env` are gitignored, so they are not touched. **Local edits to tracked source files are discarded** — commit them to a fork or branch first if you have customizations.
3. `compose build --pull --no-cache` — rebuilds all images from scratch and pulls newer base images.
4. `compose up -d --force-recreate` — recreates containers with the new images even if Compose thinks nothing changed.
5. `image prune -f` — frees disk space by removing the now-unused old images.

---

## Variant 2 — Standalone Whisper API only

For Option 3 (the standalone Model API, started with `docker run` / `podman run` without Compose):

### Docker

```bash
cd /path/to/TranscribeOps/whisper-api && \
git -C .. fetch origin && \
git -C .. reset --hard origin/main && \
docker stop transcribeops-whisper && \
docker rm transcribeops-whisper && \
docker build --pull --no-cache -t transcribeops-whisper . && \
docker run -d \
  --name transcribeops-whisper \
  -p 8000:8000 \
  -v whisper-cache:/root/.cache \
  --env-file ../.env \
  transcribeops-whisper && \
docker image prune -f
```

### Podman

```bash
cd /path/to/TranscribeOps/whisper-api && \
git -C .. fetch origin && \
git -C .. reset --hard origin/main && \
podman stop transcribeops-whisper && \
podman rm transcribeops-whisper && \
podman build --pull --no-cache -t transcribeops-whisper . && \
podman run -d \
  --name transcribeops-whisper \
  -p 8000:8000 \
  -v whisper-cache:/root/.cache \
  --env-file ../.env \
  transcribeops-whisper && \
podman image prune -f
```

Prepend `sudo` to all commands if you deployed in rootful mode. Adjust the `podman run` / `docker run` arguments (env vars, port mapping, volume names) to match the flags you used for your original deployment — see [Option 3 in the main README](../../README.md#-option-3--model-api-only) for reference.

---

## After the Update

1. **Verify all containers are running** and on the new image:

   ```bash
   docker compose ps          # or: podman compose ps  (add sudo if rootful)
   ```

2. **Check the version in the UI** — the version number is shown in the navbar header. If you still see the old version after a successful update, it is almost always **browser cache** — do a hard refresh (`Ctrl + Shift + R` on Linux/Windows, `Cmd + Shift + R` on macOS).

3. **Tail the logs** for the first minute to catch migration errors or startup issues:

   ```bash
   docker compose logs -f --tail=100 web worker
   ```

---

## Rolling Back

If the new version misbehaves, restore the database backup and check out the previous commit:

```bash
cd /path/to/TranscribeOps && \
git log --oneline -10            # find the commit hash you want to return to
git reset --hard <commit-hash> && \
docker compose build --pull --no-cache && \
docker compose up -d --force-recreate
```

---

## Troubleshooting

**"Already up to date" but the new version isn't running**
`git pull` succeeded but the containers were not recreated. Make sure you ran `compose build` *and* `compose up -d --force-recreate`. `up -d` alone may skip the rebuild if the image tag is unchanged.

**Update ran but the UI still shows the old version**
Almost certainly browser cache — hard refresh with `Ctrl + Shift + R`. The version is rendered server-side from the `VERSION` file at app startup; if `/app/VERSION` inside the container shows the new version, the deployment is correct.

**You deployed with `sudo` but ran the update without**
The container engine keeps rootless and rootful storage separate. You just updated a different, parallel instance. Run the same commands again with `sudo`.

**`git reset --hard` fails with merge conflicts**
You have local changes to tracked files. Stash them first (`git stash`) or commit them to a branch. Files in `.gitignore` (such as `docker-compose.yml` and `.env`) are not affected by `git reset`.

**Disk full during build**
Run `docker image prune -af` (or `podman image prune -af`) to remove all dangling and unused images, then retry.
