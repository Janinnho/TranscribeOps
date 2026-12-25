from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional, Callable

from hardware import resolve_device


class InvalidTranscriptionRequest(ValueError):
    """Request parameter rejected by the engine. Details stay server-side."""


class EngineUnavailable(RuntimeError):
    """Engine is temporarily unavailable (e.g. mid-reload).

    Routes catch this and return HTTP 503 with a Retry-After hint so clients
    can distinguish a transient unavailability from a real server error.
    """


class EngineBusy(RuntimeError):
    """A reload is already in progress and cannot accept a new config.

    The admin API maps this to HTTP 409 Conflict so the UI can surface
    \"Reload läuft — bitte warten\" without a 500-style error.
    """


@dataclass
class TranscriptionResult:
    text: str
    language: str
    segments: list[dict] = field(default_factory=list)


class Engine(ABC):
    name: str = "abstract"
    supports_alignment: bool = False
    supports_diarization: bool = False
    # Engines declaring modes accept the transcript_mode keyword on transcribe().
    transcript_modes: tuple[str, ...] = ()
    supports_word_boosting = False

    def __init__(self, model: str, device: str, compute_type: str, hf_token: str = "", batch_size: int = 16):
        self.model = model
        # `requested_device` keeps what the admin configured (possibly "auto");
        # `device` is the concrete torch device the engine actually targets.
        self.requested_device = device
        self.device = resolve_device(device)
        self.compute_type = compute_type
        self.hf_token = hf_token
        self.batch_size = batch_size
        # Set by an engine that could not honour the requested device and fell
        # back. Surfaced through /health so the admin UI can say so out loud
        # instead of leaving a "GPU" instance silently crawling on CPU.
        self.device_note: Optional[str] = None

    @abstractmethod
    def load(self) -> None:
        """Load model(s) into memory. Called once at startup."""

    @abstractmethod
    def transcribe(
        self,
        audio_path: str,
        language: Optional[str] = None,
        enable_diarize: bool = False,
        prompt: Optional[str] = None,
        progress_cb: Optional[Callable[[int, str], None]] = None,
    ) -> TranscriptionResult:
        """Run transcription. progress_cb(percent, step) is optional.
        `prompt` is a comma-separated list of dictionary terms; engines that
        don't support prompting may ignore it."""
