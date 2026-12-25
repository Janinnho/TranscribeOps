"""Offline catalog, inference protocol and API tests for both Cohere checkpoints."""
import io
import json
import sys
import time
import wave
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest
from flask import Flask
from flask_babel import Babel

from admin import create_admin_blueprint, db, downloads
from admin.catalog import by_id, transcription_entries
from admin.engines_list import engines_choices
from engines import cohere_runtime, get_engine
from engines.cohere_engine import CohereEngine, _snapshot
from transcription_core import register_routes

MODELS = ("cohere-transcribe-2.0", "cohere-transcribe-2.0-nano")


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "HF_HOME_DIR", str(tmp_path))
    monkeypatch.setattr(downloads, "HF_CACHE_DIR", str(tmp_path / "hub"))
    return tmp_path / "hub"


def _snapshot_dir(cache, model):
    path = cache / f"models--CohereLabs--{model}" / "snapshots" / "test"
    (path / "alignment_tokenizer").mkdir(parents=True)
    for name in ("config.json", "tokenizer.json", "alignment_tokenizer/tokenizer.json"):
        (path / name).touch()
    return path


@pytest.mark.parametrize("model", MODELS)
def test_catalog_cache_and_loading(cache, model):
    entry = by_id(model)
    assert entry in transcription_entries()
    assert entry.repo_id == f"CohereLabs/{model}"
    assert entry.engine == entry.kind == "cohere"
    assert get_engine(entry.engine) is CohereEngine
    assert "cohere" in {e["id"] for e in engines_choices()}
    assert not entry.requires_hf_token
    path = _snapshot_dir(cache, model)
    assert not downloads.is_downloaded(entry.repo_id)
    with patch("huggingface_hub.snapshot_download", return_value=str(path)) as download:
        assert _snapshot(model, "token") == str(path)
        download.assert_called_once_with(entry.repo_id, cache_dir=str(cache), token="token")
        (path / "model.safetensors").touch()
        assert downloads.is_downloaded(entry.repo_id)
        assert _snapshot(entry.repo_id, "") == str(path)
        assert _snapshot(model, "") == str(path)
        assert _snapshot(str(path), "") == str(path)
        assert download.call_count == 1
    assert downloads.remove_cached_repo(entry.repo_id)
    assert not path.exists()


def test_admin_only_offers_downloaded_models_for_main_and_worker(cache, tmp_path):
    db_path = str(tmp_path / "admin.db")
    db.init_db(db_path)
    app = Flask(__name__)
    app.secret_key = "test"
    Babel(app)
    app.add_url_rule("/lang/<code>", endpoint="set_language", build_only=True)
    app.register_blueprint(create_admin_blueprint(
        db_path=db_path, admin_password="test", hf_token="", default_device="cpu",
        default_compute_type="int8", port_range="8100-8120",
    ), url_prefix="/admin")
    app.context_processor(lambda: {"client_i18n": {}})
    client = app.test_client()
    with client.session_transaction() as session:
        session["admin"] = True
    for page in ("/admin/", "/admin/models"):
        html = client.get(page).get_data(as_text=True)
        assert f'href="/lang/de?next={page}"' in html
        for model in MODELS:
            assert by_id(model).display_name in html
    assert 'data-engine="cohere"' not in client.get("/admin/instances").get_data(as_text=True)
    for model in MODELS:
        (_snapshot_dir(cache, model) / "model.safetensors").touch()
    html = client.get("/admin/instances").get_data(as_text=True)
    for model in MODELS:
        assert html.count(f'value="{model}" data-engine="cohere"') == 2


def test_incomplete_sharded_download_is_retryable(cache):
    entry = by_id(MODELS[0])
    path = _snapshot_dir(cache, entry.id)
    index = {"weight_map": {"a": "one.safetensors", "b": "two.safetensors"}}
    (path / "model.safetensors.index.json").write_text(json.dumps(index))
    (path / "one.safetensors").touch()
    assert not downloads.is_downloaded(entry.repo_id)
    (path / "two.safetensors").touch()
    assert downloads.cached_snapshot(entry.repo_id) == path


def test_runtime_batches_resume_at_quiet_boundary(tmp_path, monkeypatch):
    # Stand in for torch and the model so this test runs in the main venv.
    class Tensor(np.ndarray):
        def div_(self, divisor):
            self /= divisor
            return self

        def numpy(self):
            return np.asarray(self)

    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        from_numpy=lambda x: x.view(Tensor), inference_mode=nullcontext,
    ))
    path = tmp_path / "test.wav"
    pcm = np.arange(40000, dtype="<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(pcm.tobytes())

    processor = Mock()
    processor.feature_extractor.max_audio_clip_s = 1
    processor.feature_extractor.hop_length = 160
    processor.feature_extractor._split_audio_chunks_energy.side_effect = (
        lambda audio: [audio[i:i+14000] for i in range(0, len(audio), 14000)]
    )
    clips = []
    model = Mock()

    def prepare(audio, language, transcript_mode):
        assert language == "de" and transcript_mode == "clean"
        clips.extend(audio)
        inputs = Mock()
        inputs.to.return_value = {"attention_mask": "mask", "audio_chunk_index": list(range(len(audio)))}
        return inputs

    processor.apply_transcription_request.side_effect = prepare
    processor.align_word_timestamps.side_effect = lambda *args, **kw: [
        {"alignment_error": None} for _ in kw["audio_chunk_index"]
    ]
    batches = list(cohere_runtime.transcribe(processor, model, str(path), "de", 2, transcript_mode="clean"))
    assert [batch["progress"] for batch in batches] == [0.7, 1]
    assert [r["start"] for b in batches for r in b["rows"]] == [0, 0.875, 1.75]
    assert batches[-1]["rows"][0]["end"] == 2.5
    np.testing.assert_array_equal(np.concatenate(clips), pcm.astype(np.float32) / 32768)
    assert all(c.kwargs["return_alignment_logits"] for c in model.generate.call_args_list)
    processor.decode.assert_called_with(model.generate.return_value.sequences, skip_special_tokens=True)


def _engine(device="cpu", compute_type="int8"):
    return CohereEngine(MODELS[1], device, compute_type, batch_size=2)


def _row(text, words, start=0):
    return {
        "text": text, "start": start, "end": start + 5, "unaligned_words": [],
        "chunks": [{"text": word, "timestamp": [i, i + 0.75]} for i, word in enumerate(words)],
    }


def test_protocol_reuses_process_and_offsets_native_word_times(tmp_path):
    first = _row("Guten Morgen.", ["Guten", "Morgen."])
    second = _row("Hallo Welt!", ["Hallo", "Welt!"], start=30.5)
    replies = [{"ready": True}, {"rows": [first], "progress": 0.5},
               {"rows": [second], "progress": 1}, {"done": True}, {"done": True}]
    proc = Mock(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(r) + "\n" for r in replies)))
    proc.poll.return_value = None
    engine = _engine()
    events = []
    with patch("engines.cohere_engine._snapshot", return_value=str(tmp_path)), \
         patch("engines.cohere_engine._to_mono_wav", return_value=("audio.wav", False)), \
         patch("subprocess.Popen", return_value=proc) as popen:
        engine.load()
        result = engine.transcribe("file.mp3", language="de-DE", prompt="Morgen=Abend", transcript_mode="clean",
                                   progress_cb=lambda p, step: events.append(p))
        assert result.text == "Guten Abend. Hallo Welt!"
        assert result.language == "de"
        assert result.segments[0]["words"][1] == {"word": "Abend.", "start": 1, "end": 1.75}
        assert result.segments[1]["id"] == 1
        assert result.segments[1]["start"] == 30.5
        assert result.segments[1]["end"] == 32.25
        assert events == sorted(events) and events[-1] == 100
        assert engine.transcribe("file.mp3", language="auto").text == ""
        assert popen.call_count == 1
        config, req1, req2 = map(json.loads, proc.stdin.getvalue().splitlines())
        assert config == {"snapshot": str(tmp_path), "device": "cpu", "dtype": "float32"}
        assert req1 == {"path": "audio.wav", "language": "de", "batch_size": 2, "transcript_mode": "clean"}
        assert req2["transcript_mode"] == "verbatim"
        assert req2["language"] is None
        engine._close()
        assert proc.stdin.closed and proc.stdout.closed
        proc.wait.assert_called_once()


def test_diarization_and_unaligned_text_are_preserved(monkeypatch, tmp_path):
    engine = _engine()
    wav = tmp_path / "audio.wav"
    wav.touch()
    rows = [_row("Hallo Welt!", ["Hallo", "Welt!"]), _row("Mehr Text", ["Mehr"], start=31)]
    rows[-1]["unaligned_words"] = [{"text": "Text", "index": 1}]
    monkeypatch.setattr("engines.cohere_engine._to_mono_wav", lambda _: (str(wav), True))
    monkeypatch.setattr(engine, "_recognize", lambda *_: rows)

    def diarize(path, words):
        assert Path(path).exists()
        for i, word in enumerate(words):
            word["speaker"] = f"S{i}"
        return True

    monkeypatch.setattr(engine, "_diarize", diarize)
    result = engine.transcribe("a", enable_diarize=True)
    assert not wav.exists()
    assert result.text == "Hallo Welt! Mehr Text"
    assert [s.get("speaker") for s in result.segments] == ["S0", "S1", None]
    assert result.segments[2] == {"id": 2, "text": "Mehr Text", "start": 31, "end": 36}


def test_health_language_validation_and_cjk(monkeypatch):
    engine = _engine()
    app = Flask(__name__)
    register_routes(app, engine, lambda: True)
    client = app.test_client()
    health = client.get("/health").get_json()
    assert health["engine"] == "cohere" and health["compute_type"] == "float32"
    assert health["supports_alignment"] and not health["supports_diarization"]
    assert _engine("cuda:1").compute_type == "float16"
    assert _engine("cuda", "float32").compute_type == "float32"
    res = client.post("/v1/audio/transcriptions", data={
        "file": (io.BytesIO(b""), "test.wav"), "language": "xx",
    })
    assert res.status_code == 400
    assert res.get_json()["error"]["type"] == "invalid_request"
    monkeypatch.setattr("engines.cohere_engine._to_mono_wav", lambda path: (path, False))
    monkeypatch.setattr(engine, "_recognize", lambda *_: [
        _row("你好。", ["你", "好"]), _row("世界", ["世", "界"], 32),
    ])
    res = client.post("/v1/audio/transcriptions", data={
        "file": (io.BytesIO(b""), "test.wav"), "response_format": "verbose_json",
    })
    assert res.status_code == 200
    data = res.get_json()
    assert data["text"] == "你好。世界" and data["language"] == "auto"
    assert data["segments"][0]["text"] == "你好。"
    assert data["segments"][0]["words"][-1]["word"] == "好。"


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("mode,async_mode,timeout", [(None, False, 0), ("clean", False, 5),
                                                     ("verbatim", True, 0), ("clean", True, 0)])
def test_api_transcript_mode(monkeypatch, model, mode, async_mode, timeout):
    engine = CohereEngine(model, "cpu", "float32")
    monkeypatch.setattr("engines.cohere_engine._to_mono_wav", lambda path: (path, False))
    recognize = Mock(return_value=[])
    monkeypatch.setattr(engine, "_recognize", recognize)
    app = Flask(__name__)
    register_routes(app, engine, lambda: True, timeout_fn=lambda: timeout)
    client = app.test_client()
    data = {"file": (io.BytesIO(b"audio"), "test.wav"), "async": str(async_mode)}
    if mode is not None:
        data["transcript_mode"] = mode
    url = "/v1/audio/transcriptions"
    result = client.post(url, data=data)
    if async_mode:
        assert result.status_code == 202
        task_url = f"{url}/{result.json['task_id']}"
        for _ in range(100):
            status = client.get(task_url).json["status"]
            if status != "processing":
                break
            time.sleep(0.01)
        assert status == "completed"
    else:
        assert result.status_code == 200
    assert recognize.call_args.args[-1] == (mode or "verbatim")


@pytest.mark.parametrize("engine,mode", [(_engine(), "summary"), (_engine(), ""),
                                          (get_engine("parakeet_onnx")("parakeet-ultra", "cpu", "int8"), "clean")])
def test_bad_transcript_mode_rejected_before_enqueue(engine, mode):
    app = Flask(__name__)
    register_routes(app, engine, lambda: True)
    res = app.test_client().post("/v1/audio/transcriptions", data={
        "file": (io.BytesIO(b"audio"), "test.wav"), "async": "true", "transcript_mode": mode,
    })
    assert res.status_code == 400
    assert res.json["error"]["type"] == "invalid_request"
    assert "transcript_mode" in res.json["error"]["message"]
