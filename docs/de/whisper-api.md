# TranscribeOps Modell API (Whisper API Service)

Der eigenständige Flask-Server stellt eine **OpenAI-kompatible** Transkriptions-API bereit. Über das **Admin-UI** auf Port 8000 lassen sich WhisperX, NeMo, Parakeet ONNX und Cohere Transcribe 2 parallel betreiben.

## Inhaltsverzeichnis

- [Übersicht](#übersicht)
- [Architektur: Main-Engine und Instanzen](#architektur-main-engine-und-instanzen)
- [Modell-Routing über den model-Parameter](#modell-routing-über-den-model-parameter)
- [Admin-UI](#admin-ui)
- [API-Endpunkte](#api-endpunkte)
- [Wörterbuch und Ersetzungsregeln (prompt)](#wörterbuch-und-ersetzungsregeln-prompt)
- [Timeout und RAM-Freigabe](#timeout-und-ram-freigabe)
- [Modellkatalog](#modellkatalog)
- [Konfiguration](#konfiguration)
- [Authentifizierung](#authentifizierung)
- [Integration mit TranscribeOps](#integration-mit-transcribeops)

---

## Übersicht

| Eigenschaft | Wert |
|------------|------|
| **Framework** | Flask + Gunicorn (Hauptprozess), Werkzeug (Instanz-Worker) |
| **Engines** | WhisperX (faster-whisper + Alignment + Diarization), NeMo (Parakeet TDT), Parakeet ONNX (sherpa-onnx, Ultra/Redux, CPU im Standard-Image), Cohere (Transcribe 2 / Nano) |
| **API-Kompatibilität** | OpenAI Whisper API (`/v1/audio/transcriptions`) |
| **Externer Port** | 8000 — einziger Einstiegspunkt für API **und** Admin-UI |
| **Admin-UI** | `http://<host>:8000/admin` |
| **Standard-Modell** | `medium` (WhisperX), per Admin-UI änderbar |

---

## Architektur: Main-Engine und Instanzen

Der Service besteht aus einem **Hauptprozess** und optionalen **Instanz-Workern**:

- **Hauptprozess (Port 8000):** Lädt die Main-Engine (Alias `whisper-1`), beherbergt das Admin-UI und den **Model-Router**, der Anfragen anhand des `model`-Parameters verteilt.
- **Instanz-Worker:** Eigenständige Prozesse, die je ein weiteres Modell laden (z.B. ein schnelles `tiny` für Diktate und ein deutsches Parakeet für Meetings). Sie werden im Admin-UI angelegt und vom Hauptprozess verwaltet (Start/Stop/Respawn). Ihre internen Ports (Standard 8100–8120) binden **nur an localhost** — von außen läuft alles über Port 8000.

Prozess-Trennung bedeutet: Ein Absturz oder Speicherproblem einer Instanz reißt weder den Hauptprozess noch andere Modelle mit, und Instanzen können einzeln gestartet, gestoppt oder aus dem RAM entladen werden.

---

## Modell-Routing über den `model`-Parameter

Der `model`-Parameter der API entscheidet, welcher Prozess die Anfrage bearbeitet:

| `model`-Wert | Ziel |
|--------------|------|
| leer oder `whisper-1` | Main-Engine (empfohlen für den Standardfall) |
| Name der Main-Engine (z.B. `medium`) | Main-Engine |
| Instanz-Name (z.B. `express`) | Die entsprechende Instanz |
| unbekannter Wert | `404` mit Liste der verfügbaren Modelle |

Der **Instanz-Name ist der Alias**: Eine Instanz namens `diktat-schnell` wird mit `model=diktat-schnell` angesprochen. `GET /v1/models` listet alle verfügbaren Aliase — Clients können die Modelle also automatisch entdecken.

Schlafende Instanzen (siehe [RAM-Freigabe](#timeout-und-ram-freigabe)) werden bei einer Anfrage automatisch gestartet; die Anfrage wartet dann auf das Laden des Modells. Explizit gestoppte Instanzen werden **nicht** automatisch gestartet.

---

## Admin-UI

Erreichbar unter `http://<host>:8000/admin` (Passwort: `ADMIN_PASSWORD`). Drei Bereiche:

1. **Modelle** — Kuratierter Katalog zum Herunterladen (Whisper-Größen, Cohere Transcribe 2 und Nano, NeMo-Parakeet-Varianten, Parakeet Primeline sowie Moondream Parakeet Ultra / Redux über die Engine Parakeet ONNX). Zusätzlich lassen sich **eigene HuggingFace-Repos** per `repo_id` laden; NeMo-Modelle funktionieren auch als einzelne `.nemo`-Checkpoint-Datei (Community-Finetunes). Ultra und Redux müssen die sherpa-onnx-Pakete aus dem Katalog sein (encoder/decoder/joiner + `tokens.txt`), nicht die Photon-/safetensors-Repos.
2. **Instanzen** — Instanzen anlegen (Name = API-Alias, Engine, Modell, Device, Compute-Type, Timeout, RAM-Freigabe), starten/stoppen, Einstellungen ändern. Die Main-Engine erscheint als erste Zeile und kann hier umkonfiguriert werden (löst einen Reload aus; reine Timeout-/RAM-Änderungen nicht).
3. **API-Keys** — Bearer-Keys erzeugen und widerrufen (gehasht gespeichert).

---

## API-Endpunkte

### `POST /v1/audio/transcriptions`

**Content-Type:** `multipart/form-data`

| Parameter | Typ | Pflicht | Beschreibung | Standard |
|-----------|-----|---------|-------------|----------|
| `file` | File | Ja | Audiodatei (beliebiges Format, ffmpeg-lesbar) | — |
| `model` | String | Nein | Modell-Alias, siehe [Routing](#modell-routing-über-den-model-parameter) | `whisper-1` |
| `language` | String | Nein | Sprach-Code (ISO 639-1), z.B. `de` | Auto-Erkennung |
| `transcript_mode` | String | Nein | Nur Cohere Transcribe 2 und Nano. `verbatim` behält Füllwörter und Wiederholungen bei, `clean` entfernt sie. | `verbatim` |
| `word_boosting` | Boolean | Nein | Parakeet priorisiert einfache Begriffe aus `prompt` während der Erkennung. | `false` |
| `boosting_strength` | String | Nein | `low`, `medium` oder `high` nur mit `word_boosting=true` | `medium` |
| `prompt` | String | Nein | Wörterbuch + Ersetzungsregeln, siehe [unten](#wörterbuch-und-ersetzungsregeln-prompt) | — |
| `response_format` | String | Nein | `json`, `verbose_json`, `text`, `srt`, `vtt` | `json` |
| `diarize` | Bool | Nein | Sprechererkennung (benötigt `HF_TOKEN`) | `false` |
| `async` | Bool | Nein | Asynchroner Modus: sofort `202` + `task_id` | `false` |

**Beispiel:**

```bash
curl -X POST http://localhost:8000/v1/audio/transcriptions \
  -H "Authorization: Bearer wsk_..." \
  -F "file=@meeting.mp3" \
  -F "model=express2" \
  -F "language=de" \
  -F "prompt=Jannik Baader, IuK" \
  -F "diarize=true" \
  -F "response_format=verbose_json"
```

**Fehlercodes:** `400` (keine Datei), `401` (ungültiger Key), `404` (unbekanntes Modell), `500` (Transkriptionsfehler), `503` (Engine lädt gerade / Instanz nicht startbar, mit `Retry-After`), `504` (Timeout überschritten).

### `GET /v1/audio/transcriptions/<task_id>`

Status-Polling für asynchrone Tasks. Antwort enthält `status` (`processing` / `completed` / `failed`), `progress` (0–100), `progress_step` und bei Abschluss `result` bzw. `error`. Ergebnisse werden nach Abholung bzw. nach 1 Stunde verworfen. Der Hauptprozess leitet Polls automatisch an die zuständige Instanz weiter.

### `GET /v1/models`

Listet alle nutzbaren Modelle: `whisper-1` + Modell der Main-Engine + alle Instanz-Aliase (laufend oder schlafend), mit `description` = Engine/Modell.

### `GET /health`

Ohne Authentifizierung. Liefert Engine, Modell, Device, Compute-Type, `main_engine_loaded`, `active_requests` sowie Diarization-/Alignment-Fähigkeiten.

---

## Wörterbuch und Ersetzungsregeln (`prompt`)

Der `prompt`-Parameter transportiert ein kommagetrenntes Wörterbuch. Die lokalen Engines wenden es als Nachkorrektur auf Wortebene an (Timestamps bleiben erhalten):

- **`Eigenname`** — ähnlich klingende Wörter im Transkript werden auf die exakte Schreibweise gezogen (fuzzy): `Janik Bader` → `Jannik Baader`. Auch Mehrwort-Einträge und Bindestrich-Komposita (`IOK-Abteilung` → `IuK-Abteilung`) werden korrigiert. Kurze Einträge (2–3 Zeichen, z.B. Akronyme wie `IuK`) matchen streng: exakt oder mit maximal einem Buchstaben Unterschied bei gleichem Anfangs-/Endbuchstaben.
- **`Quelle=Ziel`** — Ersetzungsregel: Wird die Quelle erkannt (auch fuzzy), wird sie komplett durch das Ziel ersetzt, z.B. `Doppelpunkt=:` oder `mfg=mit freundlichen Grüßen`. Besteht das Ziel nur aus Satzzeichen, wird es diktat-typisch an das vorherige Wort angehängt („ist denn Doppelpunkt“ → „ist denn:“). Ein Komma kann bauartbedingt nicht als Ziel dienen (Kommas trennen die Einträge).

```
prompt=Jannik Baader, IuK, Erika Mustermann, Doppelpunkt=:, mfg=mit freundlichen Grüßen
```

### [Word Boosting mit Parakeet](api-reference.md#word-boosting-mit-parakeet)

Die Gewichtung funktioniert auch auf CPU. Parakeet TDT nutzt den Boosting Tree von NeMo. Parakeet ONNX (Ultra und Redux) nutzt die Hotwords von sherpa-onnx mit `modified_beam_search`. Die erste gewichtete Anfrage lädt einen zusätzlichen Decoder, der für eine Stärke im Speicher bleibt. Wörterlisten gelten jeweils für einen Auftrag. Eine hohe Gewichtung kann zu falschen Treffern führen.

Pro Auftrag werden höchstens 200 einfache Begriffe mit jeweils bis zu 100 Zeichen und insgesamt bis zu 4096 Zeichen gewichtet. Regeln, Einträge mit Steuerzeichen oder reservierten Zeichen wie `/`, `:`, `#`, `<`, `>` und `$` sowie überzählige Begriffe bleiben der Nachkorrektur vorbehalten.

---

## Timeout und RAM-Freigabe

Beides pro Modell im Admin-UI einstellbar (Instanz-Einstellungen bzw. Main-Engine-Dialog), Änderungen gelten sofort ohne Neustart:

- **Timeout** (Standard: 600s, `0` = unbegrenzt): Maximale Verarbeitungszeit pro Anfrage. Synchrone Anfragen erhalten nach Ablauf `504`, asynchrone Tasks werden beim Polling als `failed` markiert.
- **RAM-Freigabe / Idle-Unload** (Standard: aus, `0` = dauerhaft geladen): Nach X Sekunden ohne Anfrage wird das Modell entladen — bei Instanzen wird der ganze Worker-Prozess gestoppt (Status „Schläft“), bei der Main-Engine das Modell im Prozess freigegeben. Die nächste Anfrage lädt automatisch nach und wartet solange. Laufende Transkriptionen verhindern die Entladung.

---

## Modellkatalog

| Modell | Engine | Größe | Beschreibung |
|--------|--------|-------|-------------|
| `tiny` / `base` / `small` | WhisperX | 75 MB – 465 MB | Schnell, CPU-freundlich |
| `medium` | WhisperX | ~1,5 GB | Standard-Empfehlung |
| `large-v3` / `large-v3-turbo` | WhisperX | ~3 GB / ~1,5 GB | Beste Whisper-Qualität |
| `parakeet-tdt-0.6b-v2/v3`, `parakeet-tdt-1.1b` | NeMo | 1,2 – 2,2 GB | NVIDIA Parakeet, sehr schnelles ASR |
| `parakeet-primeline` | NeMo | ~2,5 GB | **Deutsch-optimiertes** Parakeet-Finetune (CC-BY-4.0) |
| `parakeet-ultra` | Parakeet ONNX | ~653 MB | Moondream **Parakeet Ultra** (CC-BY-4.0), sherpa-onnx int8. Stärker in DE/EN als NVIDIA TDT 0.6B v3. 25 europäische Sprachen. CPU im Standard-Image. |
| `parakeet-redux` | Parakeet ONNX | ~397 MB | Moondream **Parakeet Redux** (CC-BY-4.0). Photon-Gewichte ~178 MB; der Katalog lädt den sherpa-onnx-CPU-Export. Dieselben 25 Sprachen. |
| [`cohere-transcribe-2.0`](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) | Cohere | ~4,3 GB | Cohere Transcribe 2 (2B, Apache 2.0) |
| [`cohere-transcribe-2.0-nano`](https://huggingface.co/CohereLabs/cohere-transcribe-2.0-nano) | Cohere | ~912 MB | Cohere Transcribe 2 Nano (450M, Apache 2.0) |

Parakeet ONNX ignoriert den Compute-Typ: die ONNX-Graphen sind bereits quantisiert (Ultra int8, Redux ternärer Encoder). Das Standard-Image nutzt den CPU-Build von sherpa-onnx. `device=cuda` oder `mps` fällt auf CPU zurück und meldet das über `/health`, außer das Wheel wurde mit `-DSHERPA_ONNX_ENABLE_GPU=ON` gebaut (in diesem Image nicht). Diarization läuft weiter über pyannote, wenn die Anfrage sie verlangt und `HF_TOKEN` gesetzt ist; Wort-Timestamps kommen von sherpa. Lange Dateien werden in 30-s-Fenster mit 2 s Überlappung geschnitten (`PARAKEET_ONNX_CHUNK_SECS`, `PARAKEET_ONNX_CHUNK_OVERLAP_SECS`), nicht in NeMos 300-s-Scheiben.

Alignment-Modelle (wav2vec2 für en/fr/de/es/it) sind ins Image eingebacken; pyannote-Diarization wird beim ersten Start mit `HF_TOKEN` automatisch geladen. Alle Modelle und die Admin-Datenbank liegen im Volume unter `/root/.cache` und überleben Container-Neustarts.

### Cohere Transcribe 2 und Nano

1. Nach dem Update den Dienst mit `docker compose up -d --build whisper` neu bauen. Unter **Admin → Modelle** das gewünschte Cohere-Modell herunterladen.
2. Unter **Instanzen** die Haupt-Engine ändern oder eine Instanz mit der Engine **Cohere Transcribe 2 / Nano** anlegen. Bei wenig RAM empfiehlt sich Nano. Die CPU nutzt `float32`, die GPU unterstützt `float16` und `float32`. Die Integer-Einstellungen von WhisperX werden auf CPU zu `float32` und auf GPU zu `float16`. `/health` zeigt den aktiven Datentyp.
3. Für eine Instanz namens `cohere-nano` den Parameter `model=cohere-nano` an `/v1/audio/transcriptions` senden. Die Haupt-Engine bleibt über `model=whisper-1` erreichbar.

[Aufrufbeispiele für beide APIs](api-reference.md#transkriptionsmodus) zeigen, wie du den Modus pro Anfrage wählst. Bei anderen Engines lässt du das Feld weg. Ungültige oder nicht unterstützte Modi liefern HTTP 400.

Beide Modelle unterstützen `ar`, `de`, `el`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `nl`, `pl`, `pt`, `vi` und `zh`. Für kurze Diktate möglichst `language=de` oder die passende Sprache angeben. Ohne Vorgabe erkennt Cohere die Sprache selbst, gibt den erkannten Code aber nicht zurück. Die API meldet dann `auto`.

Mit `response_format=verbose_json` liefert die Engine eigene Wortzeitstempel, für Chinesisch und Japanisch Zeitstempel pro Token. Sie teilt lange Aufnahmen an leisen Stellen in Abschnitte von höchstens 35 Sekunden und verarbeitet bis zu `WHISPER_BATCH_SIZE` Abschnitte gleichzeitig. Bei knappem Speicher diesen Wert reduzieren. Das Wörterbuch (`prompt`) und die optionale Sprechertrennung (`diarize=true`, pyannote mit `HF_TOKEN`) funktionieren wie bei Parakeet.

Die Engine `cohere` lädt die offiziellen Modelle aus dem gemeinsamen Hugging-Face-Cache. Cohere läuft als eigener Prozess und verwendet dieselbe Python-Umgebung wie WhisperX und NeMo. Optional kann `COHERE_PYTHON` auf einen separaten Interpreter mit kompatiblem PyTorch, torchaudio und `requirements-cohere.txt` zeigen.

---

## Konfiguration

| Variable | Beschreibung | Standard |
|----------|-------------|----------|
| `WHISPER_API_KEY` | Statischer API-Key (zusätzlich zu Admin-UI-Keys) | `""` |
| `WHISPER_MODEL` | Initiales Main-Engine-Modell | `medium` |
| `WHISPER_DEVICE` | `cpu`, `auto`, `cuda` (NVIDIA/ROCm) oder `mps` | `cpu` |
| `WHISPER_COMPUTE_TYPE` | `int8`, `int16`, `float16`, `float32` | `int8` |
| `WHISPER_BATCH_SIZE` | Batch-Größe der Transkription | `16` |
| `HF_TOKEN` | HuggingFace-Token (nötig für Diarization/pyannote) | `""` |
| `ADMIN_PASSWORD` | Admin-UI-Passwort (leer = Admin-UI deaktiviert) | `""` |
| `ADMIN_SESSION_SECRET` | Session-Secret des Admin-UI | abgeleitet |
| `ADMIN_DB_PATH` | Pfad der Admin-SQLite-DB | `/root/.cache/transcribeops/admin.db` |
| `INSTANCE_PORT_RANGE` | Interne Portrange der Instanz-Worker | `8100-8120` |
| `DISABLE_MAIN_ENGINE` | `1` = Hauptprozess lädt kein Modell (nur Router + Admin) | `0` |
| `PARAKEET_ONNX_CHUNK_SECS` | Fensterlänge von Parakeet ONNX bei langen Audios | `30` |
| `PARAKEET_ONNX_CHUNK_OVERLAP_SECS` | Überlappung dieser Fenster | `2` |
| `PARAKEET_ONNX_NUM_THREADS` | sherpa-onnx-Threads. Nicht gesetzt: die Hälfte der für den Prozess sichtbaren CPUs (Affinity, sonst `cpu_count`), mindestens 1 und höchstens 8. Ein gesetzter Wert überschreibt das, auch über 8. | Hälfte der sichtbaren CPUs, max. 8 |
| `PARAKEET_ONNX_PROVIDER` | `cpu` oder `cuda`. `cuda` nutzt die GPU nur, wenn dieser sherpa-Build den CUDA-Provider hat | nicht gesetzt (CPU) |
| `ROUTER_READ_TIMEOUT` | Proxy-Timeout ohne Modell-Timeout (Sekunden) | `3600` |
| `ROUTER_STARTUP_TIMEOUT` | Max. Wartezeit beim Auto-Start schlafender Instanzen | `300` |

Engine-/Modell-Änderungen über das Admin-UI werden in der Admin-DB persistiert und überschreiben die Env-Defaults. Schema-Migrationen der Admin-DB laufen automatisch beim Start.

---

## Authentifizierung

Bearer-Token im `Authorization`-Header. Gültig sind der statische `WHISPER_API_KEY` (falls gesetzt) und alle aktiven, im Admin-UI erzeugten Keys. Sind weder Env-Key noch DB-Keys konfiguriert, ist die API offen — nur sinnvoll in isolierten Netzwerken.

---

## Integration mit TranscribeOps

Jedes Modell wird in der Web-App als eigenes **Sprachmodell** mit Provider `whisper_local` angelegt — alle mit derselben Endpunkt-URL, unterschieden nur durch die Modell-ID:

```
Provider:      whisper_local
Endpunkt-URL:  http://localhost:8000/v1/audio/transcriptions   (Pod/Compose-intern)
API-Schlüssel: <Key aus dem Admin-UI>
Modell-ID:     whisper-1        (Main-Engine)  bzw.  <Instanz-Name>
```

Ein neues Modell anbieten heißt also nur: Modell im Admin-UI herunterladen → Instanz anlegen → Sprachmodell-Eintrag in der Web-App mit `model_id` = Instanz-Name. Kein neuer Port, kein neuer Container.
