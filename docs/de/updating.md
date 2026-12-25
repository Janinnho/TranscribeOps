# TranscribeOps aktualisieren

Diese Anleitung beschreibt das Update einer bestehenden TranscribeOps-Installation auf die neueste Version von GitHub. Deine lokale Konfiguration (`docker-compose.yml`, `.env`) und Named Volumes (Datenbank, Uploads, Modell-Cache) bleiben erhalten.

Datenbank-Migrationen laufen automatisch beim App-Start — sowohl für die Web-App (`_apply_migrations()` in `app/__init__.py`) als auch für die Admin-DB der Modell-API (`init_db()` in `whisper-api/admin/db.py`). Keine manuellen Schema-Schritte nötig.

---

## Versionshinweise 1.6.2

Parakeet kann Wörterbuchbegriffe bereits bei der Erkennung bevorzugen. [Word Boosting](api-reference.md#word-boosting-mit-parakeet) ist standardmäßig deaktiviert und lässt sich pro Sprachmodell freischalten.

Erstelle die Images für Modell-API, Web-App und Worker neu und aktualisiere sie gemeinsam. Die Web-App ergänzt die Datenbankspalten beim Start automatisch. Die Abhängigkeiten enthalten unter anderem NeMo 3.1 und Transformers 5. Die Modellverwaltung gibt Statusmeldungen als Text aus und die API schützt interne Fehlerdetails.

---

## Versionshinweise 1.6.1

Cohere Transcribe 2 und Nano unterstützen jetzt „Wortgetreu“ (`verbatim`) und „Bereinigt“ (`clean`) in der Web-App und in [beiden APIs](api-reference.md#transkriptionsmodus).

Aktualisiere Modell-API, Web-App und Worker gemeinsam. Die Web-App ergänzt beim Start die Spalten für Modus und Standardwert automatisch. Bestehende Modelle behalten ihr Verhalten. Aktiviere die Auswahl für jeden gewünschten Cohere-Eintrag unter **Admin → Sprachmodelle → Transkriptionsmodus**.

---

## Versionshinweise 1.5.1

Patch-Release. Keine Datenbank-Migration.

- **Authlib 1.9.5.** Die Web-App wechselt von 1.9.1 auf 1.9.5. Das schließt CVE-2026-114615: `authlib.jose` nimmt einen OpenSSH-Public-Key oder ein Zertifikat nicht mehr als HMAC-Geheimnis an, sodass ein Schlüssel, der RS256 oder EdDSA prüft, nicht zum Fälschen von HS256 wiederverwendet werden kann. Derselbe Bereich begrenzt ID-JAG-Access-Tokens auf den `scope`-Claim der Assertion, lehnt OpenID `response_mode=form_post` ab, wenn die Redirect-URI nicht `http` oder `https` ist, und löst ID-JAG-Nutzer über `iss` und `sub` gemeinsam auf. TranscribeOps ist ein OIDC-Client (Flask-Integration auf requests), kein Authorization-Server. Anmeldung, die Nonce beim Authorization-Redirect und die ID-Token-Prüfung bleiben unverändert. Keine neuen Secrets.
- **Celery-Worker.** Ein frisches Image hat kombu 5.7.0 gezogen. Der Redis-Transport importiert `packaging`, kombu installiert das Paket aber nur mit dem Extra `redis`, und Celery installiert dieses Extra nicht. Der Worker ist mit `ModuleNotFoundError: No module named 'packaging'` in einer Schleife abgestürzt. kombu ist jetzt auf 5.7.0 gepinnt, packaging auf 26.3 — die Version, die das Redis-Extra von kombu verlangt und die das 1.5.0-Image schon hatte.

---

## Versionshinweise 1.5.0

Performance-Release. Keine Datenbank-Migration.

- **Parakeet-ONNX-Threads.** Der Standard ist etwa die Hälfte der CPUs, die der Prozess nutzen darf (`sched_getaffinity`, sonst `cpu_count`), mindestens 1 und höchstens 8. `PARAKEET_ONNX_NUM_THREADS` überschreibt das weiterhin, auch über 8. Die wirksame Zahl wird geloggt, und das Log sagt, wenn die Obergrenze 8 greift.
- **Parakeet-ONNX-Fenster.** Lange Audios werden einmal als 16-kHz-Mono-PCM gelesen und im Speicher geschnitten. Der ffmpeg-Prozess pro Fenster und die Python-Float-Liste entfallen. Die Samples entsprechen den bisherigen Fenstern.
- **Zeiten.** Jede Parakeet-ONNX-Transkription loggt Audiodauer, Convert-/Decode-/Diarize-Zeit und RTF, auch bei kurzen Clips.
- **Aufteilen in der Web-App.** Chunks und Sprecher-Referenzen setzen `-ss` vor `-i`, damit ein späterer Chunk die Datei nicht von vorn dekodiert. Die Chunk-Grenzen bleiben gleich. Aufgeteilte Chunks gehen als MP3 (`audio/mpeg`) mit passendem Dateinamen raus. Eine Datei, die selbst bei 1 kbit/s das Dauer-Limit nicht erreicht, überspringt ffprobe.
- **Status-Polling** startet bei 0,25 s und geht bis 2 s hoch.
- **Celery** baut die Flask-App einmal pro Worker-Prozess und verwendet sie wieder.

---

## Versionshinweise 1.4.1

Patch-Release. Keine Datenbank-Migration.

- **Admin-UI der Modell-API** hat ein Favicon (das violette TranscribeOps-Zeichen) auf Dashboard, Modelle, Instanzen, API-Keys, Anmeldung und der deaktivierten Seite.
- **Die Admin-Seiten funktionieren auf schmalen Bildschirmen.** Die Leiste klappt hinter einen Menü-Button, System- und Modellkarten nutzen die volle Breite, und breite Tabellen scrollen in der Seite, statt sie auseinanderzuziehen.
- **Abhängigkeiten** der Web-App: SQLAlchemy 2.1.6, OpenAI-SDK 3.37.0 (die App spricht OpenAI per HTTP über `requests` an und importiert dieses Paket nicht), Authlib 1.9.1, Werkzeug 3.1.9, python-dotenv 1.2.4, gunicorn 26.2.0, WTForms 3.3.1. Das Modell-API-Image wechselt auf gunicorn 26.2.0 und verlangt huggingface_hub 0.36.2 oder neuer, weiter unter 1.0, weil WhisperX das so verlangt. Mitgelieferte Frontend-Dateien: Bootstrap 5.3.8, Bootstrap Icons 1.13.2, marked 15.0.12.
- **Nicht aktualisiert:** NeMo bleibt auf 2.7.3 (3.0.0 ist ein großer Schnitt, der mit dem Torch-Pin von WhisperX kollidieren kann). sherpa-onnx bleibt auf 1.13.8 (2.0.0 ist ein Major; 1.13.8 ist der Build, gegen den die Parakeet-ONNX-Graphen geprüft wurden). marked bleibt auf der 15.x-Linie.

---

## Versionshinweise 1.4.0

Neue Sprach-Engine **Parakeet ONNX** (`parakeet_onnx`, sherpa-onnx) im bestehenden Modell-API-Image. Keine Datenbank-Migration. Im Admin-UI auf Port 8000 lassen sich herunterladen:

1. **Parakeet Ultra** (`parakeet-ultra`) — sherpa-onnx-int8-Export von Moondream Parakeet Ultra (CC-BY-4.0), etwa 653 MB. Stärker in Deutsch und Englisch als NVIDIA `parakeet-tdt-0.6b-v3`, dieselben 25 europäischen Sprachen.
2. **Parakeet Redux** (`parakeet-redux`) — sherpa-onnx-Export von Moondream Parakeet Redux (CC-BY-4.0). Der Download ist etwa 397 MB; die ternären Photon-Gewichte sind etwa 178 MB. Für die CPU gedacht. Dieselben 25 Sprachen.

Instanz anlegen (oder die Main-Engine umstellen) mit Engine **Parakeet ONNX**, dann `/v1/audio/transcriptions` mit `model=<Instanz-Name>` aufrufen. Das Standard-Image fährt beide Modelle auf der CPU. `device=cuda` fällt auf CPU zurück, solange dieser sherpa-onnx-Build keinen CUDA-Provider enthält (das PyPI-Wheel hat keinen). Der Compute-Typ wird ignoriert. Optionale Umgebungsvariablen, keine davon ein Secret: `PARAKEET_ONNX_CHUNK_SECS` (Standard 30), `PARAKEET_ONNX_CHUNK_OVERLAP_SECS` (Standard 2), `PARAKEET_ONNX_NUM_THREADS`, `PARAKEET_ONNX_PROVIDER`.

Die Pins von WhisperX und NeMo bleiben unverändert.

---

## Versionshinweise 1.2.2

Die Modell-API (whisper-api) wurde umgebaut: **Port 8000 ist jetzt der einzige Einstiegspunkt**, das Modell wird über den `model`-Parameter gewählt (Instanz-Name = Alias). Details in der [Modell-API-Doku](whisper-api.md). Für bestehende Installationen bedeutet das:

1. **Instanz-Ports (8100–8120) sind nur noch intern.** Die Worker binden an localhost; von außen sind sie nicht mehr erreichbar. Clients, die bisher direkt einen Instanz-Port ansprachen, auf `http://<host>:8000` + `model=<Instanz-Name>` umstellen. Innerhalb desselben Pods/Compose-Netzwerks funktionieren die alten URLs übergangsweise weiter. Ein Port-Publishing der Range (z.B. `-p 8100-8120:8100-8120`) kann ersatzlos entfallen.
2. **Unbekannte `model`-Werte geben jetzt `404`** statt stillschweigend mit dem geladenen Modell zu transkribieren. Gültig bleiben `whisper-1` (Main-Engine), der Modellname der Main-Engine sowie alle Instanz-Namen. Externe Clients ggf. prüfen.
3. **Admin-DB wird automatisch migriert** (neue Spalten `timeout_secs`, `idle_unload_secs`, `last_used_at` in der Instanz-Tabelle). Bestehende Instanzen erhalten das Standard-Timeout von 600 s — das entspricht dem bisherigen Verhalten (gunicorn-Timeout). Die Web-App-Datenbank hat in 1.2.2 keine Schema-Änderungen.
4. **Empfohlene Nacharbeit:** Sprachmodell-Einträge in der Web-App, die auf Instanz-Ports zeigen (z.B. `http://localhost:8110/...`), auf `http://localhost:8000/v1/audio/transcriptions` mit `model_id` = Instanz-Name umstellen.
5. **Neu und ohne Migrationsbedarf:** Timeout + RAM-Freigabe pro Modell im Admin-UI, Wörterbuch-Korrektur auch für die Main-Engine (WhisperX) und NeMo ≥ 2.x, Ersetzungsregeln (`Quelle=Ziel`) im Wörterbuch, Modell „Parakeet Primeline (Deutsch)" im Katalog.

---

## Vor dem Update

1. **Deployment-Modus prüfen** — rootless (ohne `sudo`) oder rootful (mit `sudo`). Die Container-Engine hält für beide Modi **komplett getrennte** Storage-Bereiche; ein Update ohne `sudo` bei einer rootful-Installation aktualisiert eine andere Instanz und lässt die Produktion unverändert.
2. **Datenbank-Backup** (empfohlen):

   ```bash
   # Rootless
   docker run --rm -v transcribeops-db:/data -v "$(pwd)":/backup \
     alpine tar czf /backup/db-backup-$(date +%Y%m%d).tar.gz /data

   # Rootful — sudo voranstellen
   sudo docker run --rm -v transcribeops-db:/data -v "$(pwd)":/backup \
     alpine tar czf /backup/db-backup-$(date +%Y%m%d).tar.gz /data
   ```

   `docker` mit `podman` ersetzen, falls du Podman nutzt.
3. **Speicherplatz prüfen** — ein voller Rebuild mit `--no-cache` braucht temporär 5–10 GB extra.

---

## Variante 1 — Full Stack (Compose)

Deckt Option 1 und Option 2 aus der [Haupt-README](../../README.md#-deployment-options) ab: Web-App zusammen mit Worker, Redis und optional Whisper, alles via `docker compose` / `podman compose` gestartet.

### Docker (rootless)

```bash
cd /pfad/zu/TranscribeOps && \
git fetch origin && \
git reset --hard origin/main && \
docker compose build --pull --no-cache && \
docker compose up -d --force-recreate && \
docker image prune -f
```

### Docker (rootful)

```bash
cd /pfad/zu/TranscribeOps && \
sudo git fetch origin && \
sudo git reset --hard origin/main && \
sudo docker compose build --pull --no-cache && \
sudo docker compose up -d --force-recreate && \
sudo docker image prune -f
```

### Podman (rootless)

```bash
cd /pfad/zu/TranscribeOps && \
git fetch origin && \
git reset --hard origin/main && \
podman compose build --pull --no-cache && \
podman compose up -d --force-recreate && \
podman image prune -f
```

### Podman (rootful)

```bash
cd /pfad/zu/TranscribeOps && \
sudo git fetch origin && \
sudo git reset --hard origin/main && \
sudo podman compose build --pull --no-cache && \
sudo podman compose up -d --force-recreate && \
sudo podman image prune -f
```

### Was jeder Schritt macht

1. `git fetch origin` — lädt die neuesten Commits von GitHub.
2. `git reset --hard origin/main` — setzt die Working Copy auf den neuesten Commit. `docker-compose.yml` und `.env` sind gitignored und werden nicht angefasst. **Lokale Änderungen an versionierten Source-Dateien werden verworfen** — vorher in einen Branch oder Fork committen, falls du Anpassungen hast.
3. `compose build --pull --no-cache` — baut alle Images von Grund auf neu und pullt neue Base-Images.
4. `compose up -d --force-recreate` — recreated die Container mit den neuen Images, auch wenn Compose denkt es hat sich nichts geändert.
5. `image prune -f` — gibt Speicherplatz frei, indem die jetzt unbenutzten alten Images entfernt werden.

---

## Variante 2 — Nur Standalone Whisper API

Für Option 3 (Standalone Model API, gestartet mit `docker run` / `podman run` ohne Compose):

### Docker

```bash
cd /pfad/zu/TranscribeOps/whisper-api && \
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
cd /pfad/zu/TranscribeOps/whisper-api && \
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

Bei rootful-Deployment allen Befehlen `sudo` voranstellen. Die Argumente für `podman run` / `docker run` (Env-Variablen, Port-Mapping, Volume-Namen) so anpassen, dass sie mit den Flags deines ursprünglichen Deployments übereinstimmen — siehe [Option 3 in der Haupt-README](../../README.md#-option-3--model-api-only).

---

## Nach dem Update

1. **Container-Status prüfen** und ob sie auf dem neuen Image laufen:

   ```bash
   docker compose ps          # oder: podman compose ps  (sudo bei rootful)
   ```

2. **Versionsnummer in der UI prüfen** — die Version steht in der Navbar. Wenn nach einem erfolgreichen Update noch die alte Version angezeigt wird, ist das fast immer **Browser-Cache** — Hard-Refresh mit `Strg + Shift + R` (Linux/Windows) bzw. `Cmd + Shift + R` (macOS).

3. **Logs für die erste Minute beobachten**, um Migrations- oder Startup-Fehler zu erkennen:

   ```bash
   docker compose logs -f --tail=100 web worker
   ```

---

## Rollback

Falls die neue Version Probleme macht, Datenbank-Backup wiederherstellen und auf den vorherigen Commit zurückwechseln:

```bash
cd /pfad/zu/TranscribeOps && \
git log --oneline -10            # Commit-Hash für den Rollback finden
git reset --hard <commit-hash> && \
docker compose build --pull --no-cache && \
docker compose up -d --force-recreate
```

---

## Troubleshooting

**"Already up to date", aber die neue Version läuft nicht**
`git pull` war erfolgreich, aber die Container wurden nicht recreated. `compose build` *und* `compose up -d --force-recreate` müssen beide ausgeführt werden. `up -d` allein überspringt den Rebuild möglicherweise, wenn der Image-Tag gleich bleibt.

**Update lief durch, UI zeigt aber alte Version**
Mit hoher Wahrscheinlichkeit Browser-Cache — Hard-Refresh mit `Strg + Shift + R`. Die Version wird server-seitig aus der `VERSION`-Datei beim App-Start gerendert; wenn `/app/VERSION` im Container die neue Version zeigt, ist das Deployment korrekt.

**Mit `sudo` deployt, aber Update ohne `sudo` ausgeführt**
Die Container-Engine hält rootless und rootful komplett getrennt. Du hast gerade eine andere, parallele Instanz aktualisiert. Die gleichen Befehle nochmal mit `sudo` ausführen.

**`git reset --hard` schlägt mit Merge-Konflikten fehl**
Du hast lokale Änderungen an versionierten Dateien. Vorher stashen (`git stash`) oder in einen Branch committen. Dateien in `.gitignore` (z.B. `docker-compose.yml` und `.env`) sind von `git reset` nicht betroffen.

**Speicherplatz voll während Build**
`docker image prune -af` (oder `podman image prune -af`) entfernt alle dangling und unused Images. Danach erneut versuchen.
