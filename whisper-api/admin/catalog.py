"""Curated model catalog for the admin UI.

Each entry describes a model that can be downloaded from HuggingFace and
used by a whisper-api instance. `kind` drives the color grouping on the
dashboard: 'whisper' / 'parakeet' / 'cohere' = transcription, 'diarize' = diarization,
'align' = alignment.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogEntry:
    id: str              # short ID used in forms (matches engine .model)
    repo_id: str         # HuggingFace repo
    kind: str            # key in KIND_LABELS
    engine: str          # key in the engine registry
    display_name: str
    description: str
    size_hint: str       # human-readable rough size
    requires_hf_token: bool = False


CATALOG: list[CatalogEntry] = [
    # ----- faster-whisper / WhisperX transcription models -----
    CatalogEntry("tiny", "Systran/faster-whisper-tiny", "whisper", "whisperx",
                 "Whisper Tiny", "Sehr klein, schnellstes Modell — gut für Tests.",
                 "~75 MB"),
    CatalogEntry("base", "Systran/faster-whisper-base", "whisper", "whisperx",
                 "Whisper Base", "Klein, CPU-freundlich.", "~145 MB"),
    CatalogEntry("small", "Systran/faster-whisper-small", "whisper", "whisperx",
                 "Whisper Small", "Gute Balance zwischen Geschwindigkeit und Qualität.", "~465 MB"),
    CatalogEntry("medium", "Systran/faster-whisper-medium", "whisper", "whisperx",
                 "Whisper Medium", "Standard-Empfehlung für die meisten Fälle.", "~1.5 GB"),
    CatalogEntry("large-v3", "Systran/faster-whisper-large-v3", "whisper", "whisperx",
                 "Whisper Large v3", "Beste Whisper-Qualität, deutlich langsamer.", "~3 GB"),
    CatalogEntry("large-v3-turbo", "Systran/faster-whisper-large-v3-turbo", "whisper", "whisperx",
                 "Whisper Large v3 Turbo", "Large v3 beschleunigt; Qualität fast identisch.", "~1.5 GB"),

    # ----- Parakeet (NeMo) -----
    CatalogEntry("parakeet-tdt-0.6b-v3", "nvidia/parakeet-tdt-0.6b-v3", "parakeet", "nemo",
                 "Parakeet TDT 0.6B v3", "NVIDIA Parakeet TDT, schnelles ASR, Englisch.", "~1.2 GB"),
    CatalogEntry("parakeet-tdt-0.6b-v2", "nvidia/parakeet-tdt-0.6b-v2", "parakeet", "nemo",
                 "Parakeet TDT 0.6B v2", "Ältere Parakeet-Variante.", "~1.2 GB"),
    CatalogEntry("parakeet-tdt-1.1b", "nvidia/parakeet-tdt-1.1b", "parakeet", "nemo",
                 "Parakeet TDT 1.1B", "Größeres Parakeet-Modell.", "~2.2 GB"),
    CatalogEntry("parakeet-primeline", "primeline/parakeet-primeline", "parakeet", "nemo",
                 "Parakeet Primeline (Deutsch)",
                 "Deutsch-optimiertes Parakeet-TDT-Finetune (600M, CC-BY-4.0) — "
                 "sehr präzise deutsche Transkription (2,95% WER auf Tuda-De).",
                 "~2.5 GB"),

    # ----- Parakeet Ultra / Redux (sherpa-onnx, not Photon) -----
    # Download sizes are the ONNX bundles the engine actually loads.
    # Ultra's Moondream weights are often quoted near 632 MB; Redux's
    # ternary Photon file is 178 MB. The admin UI shows the download.
    CatalogEntry(
        "parakeet-ultra",
        "erponce/sherpa-onnx-parakeet-ultra-tdt-0.6b-v3-int8",
        "parakeet",
        "parakeet_onnx",
        "Parakeet Ultra (DE+EN, 25 EU-Sprachen)",
        "Moondream Parakeet Ultra (CC-BY-4.0), Nachtraining von NVIDIA Parakeet TDT 0.6B v3 — "
        "höhere DE/EN-Genauigkeit als das NVIDIA-Original, dieselben 25 europäischen Sprachen. "
        "sherpa-onnx-int8-Export (~653 MB, CPU im Standard-Image). "
        "Quelle: moondream/parakeet-ultra.",
        "~653 MB",
    ),
    CatalogEntry(
        "parakeet-redux",
        "cohearo/sherpa-onnx-nemo-parakeet-redux",
        "parakeet",
        "parakeet_onnx",
        "Parakeet Redux (CPU, 25 EU-Sprachen)",
        "Moondream Parakeet Redux (CC-BY-4.0), ternäre Gewichte von NVIDIA Parakeet TDT 0.6B v3. "
        "Photon-Datei ~178 MB; dieser sherpa-onnx-Export (MatMulNBits-Encoder) ist ~397 MB "
        "und läuft auf der CPU. Dieselben 25 europäischen Sprachen inklusive Deutsch. "
        "Quelle: moondream/parakeet-redux.",
        "~397 MB",
    ),

    # ----- Cohere ASR v2 (Transformers) -----
    CatalogEntry(
        "cohere-transcribe-2.0", "CohereLabs/cohere-transcribe-2.0", "cohere", "cohere",
        "Cohere Transcribe 2 (2B)",
        "14 Sprachen einschließlich Deutsch, automatische Spracherkennung und "
        "integrierte Wortzeitstempel. Apache 2.0.",
        "~4.3 GB",
    ),
    CatalogEntry(
        "cohere-transcribe-2.0-nano", "CohereLabs/cohere-transcribe-2.0-nano", "cohere", "cohere",
        "Cohere Transcribe 2 Nano (450M)",
        "Kompaktes Modell für Geräte mit weniger Speicher. Dieselben 14 Sprachen "
        "und integrierten Wortzeitstempel wie Transcribe 2. Apache 2.0.",
        "~912 MB",
    ),

    # NOTE: Alignment (wav2vec2) and Diarization (pyannote) are intentionally
    # NOT listed here. Alignment bundles (en/fr/de/es/it) are baked into the
    # image via prefetch_torch_align.py; pyannote is fetched on first boot by
    # admin.downloads.ensure_pyannote_models(). Neither is user-configurable.
    # Admins who need an exotic alignment model can still enter its repo_id
    # manually via the "Eigenes HuggingFace-Repo"-Formular on /admin/models.
]


def by_repo_id(repo_id: str) -> CatalogEntry | None:
    for e in CATALOG:
        if e.repo_id == repo_id:
            return e
    return None


def by_id(id_: str) -> CatalogEntry | None:
    for e in CATALOG:
        if e.id == id_:
            return e
    return None


def by_kind(kind: str) -> list[CatalogEntry]:
    return [e for e in CATALOG if e.kind == kind]


TRANSCRIPTION_KINDS = ("whisper", "parakeet", "cohere")


def transcription_entries() -> list[CatalogEntry]:
    return [e for e in CATALOG if e.kind in TRANSCRIPTION_KINDS]


KIND_LABELS = {
    "whisper": "Transkription (Whisper)",
    "parakeet": "Transkription (Parakeet)",
    "cohere": "Transkription (Cohere)",
    "diarize": "Sprechererkennung",
    "align": "Wort-Alignment",
}

KIND_COLORS = {
    "whisper": "blue",
    "parakeet": "teal",
    "cohere": "purple",
    "diarize": "green",
    "align": "purple",
}
