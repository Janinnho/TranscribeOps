"""Cohere Transcribe 2 and Nano via an isolated Transformers 5 process."""
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import weakref

from .base import Engine, InvalidTranscriptionRequest, TranscriptionResult
from .dictionary import apply_dictionary, parse_prompt
from .nemo_engine import _diarize_words, _segments_from_words, _to_mono_wav

logger = logging.getLogger("whisper-api.engine.cohere")
_LANGUAGES = frozenset("ar de el en es fr it ja ko nl pl pt vi zh".split())
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")


def _language(value: str | None) -> str | None:
    code = (value or "").strip().lower().replace("_", "-").split("-")[0]
    if code in ("", "auto"):
        return None
    if code not in _LANGUAGES:
        raise InvalidTranscriptionRequest(
            "Cohere unterstützt diese Sprache nicht. Erlaubt sind auto und " + ", ".join(sorted(_LANGUAGES)) + "."
        )
    return code


def _snapshot(model: str, token: str) -> str:
    if os.path.isdir(model):
        return os.path.abspath(model)

    from admin.catalog import by_id, by_repo_id
    from admin.downloads import HF_CACHE_DIR, cached_snapshot

    entry = by_id(model) or by_repo_id(model)
    if entry is None or entry.engine != "cohere":
        raise ValueError(f"Unbekanntes Cohere-Modell '{model}'.")
    snapshot = cached_snapshot(entry.repo_id)
    if snapshot:
        return str(snapshot)
    from huggingface_hub import snapshot_download
    return snapshot_download(entry.repo_id, cache_dir=HF_CACHE_DIR, token=token or None)


def _stop_process(proc: subprocess.Popen) -> None:
    # The main engine proxy drops its last reference on reload/idle unload.
    # A worker exiting also closes stdin, so the child sees EOF.
    try:
        proc.stdin.close()
    except BrokenPipeError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    proc.stdout.close()


def _prepare_row(row: dict, dictionary: list) -> tuple[str, list[dict], str]:
    """Keep the original transcript even if CTC could only time part of it."""
    text = row["text"].strip()
    words = []
    cursor = 0
    for chunk in row["chunks"]:
        # Standalone punctuation has no CTC label. Keep it attached to
        # the adjacent timed token, including Japanese/Chinese full stops.
        piece = chunk["text"].lstrip("▁").strip()
        if not piece:
            continue
        pos = text.find(piece, cursor)
        if pos < 0:
            words = []
            break
        gap = text[cursor:pos]
        cursor = pos + len(piece)
        if words:
            words[-1]["word"] += gap.rstrip()
        else:
            piece = gap + piece
        start, end = chunk["timestamp"]
        words.append({
            "word": piece,
            "start": row["start"] + start, "end": row["start"] + end,
        })
    if words:
        words[-1]["word"] += text[cursor:]
    # Chinese and Japanese timestamps are per token.
    separator = "" if "".join(w["word"] for w in words) == text else " "
    if row["unaligned_words"] or separator.join(w["word"] for w in words) != text:
        words = []
    if dictionary:
        tokens = words or [{"word": word} for word in text.split()]
        if apply_dictionary(tokens, dictionary):
            text = separator.join(w["word"] for w in tokens if w["word"])
            words = [w for w in words if w["word"]]
    return text, words, separator


class CohereEngine(Engine):
    name = "cohere"
    transcript_modes = ("verbatim", "clean")
    supports_alignment = True
    supports_diarization = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The global int8 default is a CTranslate2 setting, not a torch dtype.
        if self.device == "cpu" or self.compute_type == "float32":
            self.compute_type = "float32"
        else:
            self.compute_type = "float16"
        self._process = None
        self._diarize_pipeline = None

    def _send(self, message):
        self._process.stdin.write(json.dumps(message) + "\n")
        self._process.stdin.flush()

    def _receive(self):
        line = self._process.stdout.readline()
        if not line:
            raise RuntimeError("Cohere-Prozess unerwartet beendet. Siehe Server-Log.")
        message = json.loads(line)
        if "error" in message:
            raise RuntimeError(f"Cohere: {message['error']}")
        return message

    def load(self) -> None:
        if self._process is not None:
            if self._process.poll() is None:
                return
            self._close()
        snapshot = _snapshot(self.model, self.hf_token)
        python = os.environ.get("COHERE_PYTHON") or sys.executable
        logger.info("Loading %s on %s (%s)", self.model, self.device, self.compute_type)
        self._process = subprocess.Popen(
            [python, str(Path(__file__).with_name("cohere_runtime.py"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )
        self._close = weakref.finalize(self, _stop_process, self._process)
        try:
            self._send({"snapshot": snapshot, "device": self.device, "dtype": self.compute_type})
            if not self._receive().get("ready"):
                raise RuntimeError("Cohere-Prozess ist nicht bereit.")
        except Exception:
            self._close()
            raise

    def _recognize(self, path, language, progress, transcript_mode) -> list[dict]:
        self.load()
        # transcription_core serializes calls per engine. If a reply is
        # interrupted, discard this pipe before accepting another request.
        try:
            self._send({"path": path, "language": language, "transcript_mode": transcript_mode,
                        "batch_size": max(1, self.batch_size)})
            rows = []
            while True:
                message = self._receive()
                if message.get("done"):
                    return rows
                rows.extend(message["rows"])
                progress(5 + int(65 * message["progress"]), "transcribe")
        except Exception:
            self._close()
            raise

    def _diarize(self, path: str, words: list[dict]) -> bool:
        if not self.hf_token:
            logger.warning("Diarization requested without HF_TOKEN, skipping.")
            return False
        try:
            import whisperx
            from whisperx.diarize import DiarizationPipeline
            if self._diarize_pipeline is None:
                self._diarize_pipeline = DiarizationPipeline(
                    model_name="pyannote/speaker-diarization-3.1", token=self.hf_token, device=self.device,
                )
            _diarize_words(words, self._diarize_pipeline(whisperx.load_audio(path)))
            return True
        except Exception as exc:
            logger.warning("Diarization failed (continuing without): %s", exc)
            return False

    def transcribe(self, audio_path, language=None, enable_diarize=False, prompt=None,
                   progress_cb=None, *, transcript_mode="verbatim") -> TranscriptionResult:
        if transcript_mode not in self.transcript_modes:
            raise InvalidTranscriptionRequest("transcript_mode must be 'verbatim' or 'clean'.")
        language = _language(language)
        progress = progress_cb or (lambda percent, step: None)
        progress(5, "transcribe")
        path, temporary = _to_mono_wav(audio_path)
        try:
            rows = self._recognize(path, language, progress, transcript_mode)
            progress(75, "postprocess")
            dictionary = parse_prompt(prompt)
            prepared = [_prepare_row(row, dictionary) for row in rows]
            with_speaker = False
            if enable_diarize:
                words = [word for _, timed, _ in prepared for word in timed]
                if words:
                    progress(80, "diarize")
                    with_speaker = self._diarize(path, words)
        finally:
            if temporary:
                Path(path).unlink(missing_ok=True)

        segments = []
        texts = []
        for row, (text, words, separator) in zip(rows, prepared):
            if not text:
                continue
            texts.append(text)
            if words:
                for segment in _segments_from_words(words, with_speaker, separator=separator):
                    segment["id"] = len(segments)
                    segments.append(segment)
            else:
                segments.append({"id": len(segments), "start": row["start"], "end": row["end"], "text": text})
        no_space = language in ("zh", "ja")
        if language is None:
            # Match the processor's majority rule when joining separate batches.
            letters = [c for text in texts for c in text if c.isalpha()]
            no_space = sum(bool(_CJK.match(c)) for c in letters) > len(letters) / 2
        progress(100, None)
        return TranscriptionResult(
            text=("" if no_space else " ").join(texts), language=language or "auto", segments=segments,
        )
