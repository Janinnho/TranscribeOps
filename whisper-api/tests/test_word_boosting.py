"""Parakeet boosts are request-scoped and leave replacement rules intact."""
import io
import time
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest
from flask import Flask

from engines import TranscriptionResult, get_engine
from engines.boosting import boost_phrases
from engines.dictionary import parse_prompt
from engines.parakeet_onnx_engine import _bpe_vocab
from transcription_core import register_routes


def test_only_plain_terms_can_be_boosted():
    parsed = parse_prompt("Jannik  Baader, IuK, MFG=mit freundlichen Grüßen, "
                          "Doppelpunkt=:, entry:42, a/b, ${x}, <unk>, company#7, IuK")
    assert boost_phrases(parsed) == ["Jannik Baader", "IuK"]
    assert len(boost_phrases([(f"Name{i}", None) for i in range(300)])) == 200
    assert len(boost_phrases([("A" * 100, None)] * 100)) == 40


def test_bpe_vocab_rank_fallback_and_cleanup(tmp_path):
    tokens = tmp_path / "tokens.txt"
    tokens.write_text("<unk> 0\n▁Ö 1\nffi 2\n<blk> 3\n", encoding="utf-8")
    with _bpe_vocab(tokens) as path:
        assert Path(path).read_text(encoding="utf-8") == "<unk>\t0.0\n▁Ö\t-1.0\nffi\t-2.0\n"
    assert not Path(path).exists()
    (tmp_path / "bpe.vocab").touch()
    with _bpe_vocab(tokens) as path:
        assert Path(path) == tmp_path / "bpe.vocab"


@pytest.mark.parametrize("engine_name", ["nemo", "parakeet_onnx"])
@pytest.mark.parametrize("enabled,strength,expected,background", [
    (None, None, None, False), ("false", None, None, False),
    ("true", None, "medium", True), ("true", "high", "high", False),
    ("true", "low", "low", True),
])
def test_api_options(engine_name, enabled, strength, expected, background):
    engine = get_engine(engine_name)("test", "cpu", "float32")
    engine.transcribe = Mock(return_value=TranscriptionResult("ok", "de"))
    app = Flask(__name__)
    register_routes(app, engine, lambda: True, timeout_fn=lambda: 5)
    client = app.test_client()
    url = "/v1/audio/transcriptions"
    data = {"file": (io.BytesIO(b"audio"), "test.wav"), "prompt": "Müller", "async": str(background)}
    if enabled is not None:
        data["word_boosting"] = enabled
    if strength is not None:
        data["boosting_strength"] = strength
    response = client.post(url, data=data)
    if background:
        assert response.status_code == 202
        for _ in range(100):
            task = client.get(url + "/" + response.json["task_id"]).json
            if task["status"] != "processing":
                break
            time.sleep(0.01)
        assert task["status"] == "completed"
    else:
        assert response.status_code == 200
    options = engine.transcribe.call_args.kwargs
    assert options["prompt"] == "Müller"
    assert options.get("boosting_strength") == expected


@pytest.mark.parametrize("engine,options", [
    ("nemo", {"word_boosting": "maybe"}),
    ("nemo", {"word_boosting": "true", "boosting_strength": "extreme"}),
    ("nemo", {"word_boosting": "false", "boosting_strength": "medium"}),
    ("parakeet_onnx", {"boosting_strength": "low"}),
    ("whisperx", {"word_boosting": "true"}),
    ("cohere", {"word_boosting": "true"}),
])
def test_bad_options_rejected_before_enqueue(engine, options):
    app = Flask(__name__)
    register_routes(app, get_engine(engine)("test", "cpu", "float32"), lambda: True)
    with patch("transcription_core.tempfile.NamedTemporaryFile") as save:
        response = app.test_client().post("/v1/audio/transcriptions", data={
            "file": (io.BytesIO(b"audio"), "test.wav"), "async": "true", **options,
        })
        assert response.status_code == 400
        save.assert_not_called()


def test_onnx_only_streams_contain_user_data(monkeypatch):
    from engines import parakeet_onnx_engine as mod

    engine = get_engine("parakeet_onnx")("test", "cpu", "int8")
    greedy, beam = Mock(), Mock()
    engine._recognizer = greedy
    engine._build_recognizer = Mock(return_value=beam)
    for recognizer in (greedy, beam):
        result = recognizer.create_stream.return_value.result
        result.text = "MFG"
        result.tokens = ["▁MFG"]
        result.timestamps = [0.1]
    monkeypatch.setattr(mod, "_to_mono_wav", lambda path: (path, False))
    monkeypatch.setattr(mod, "_read_f32", lambda path: (16000, np.zeros(16000 * 12)))
    monkeypatch.setenv("PARAKEET_ONNX_CHUNK_SECS", "5")
    monkeypatch.setenv("PARAKEET_ONNX_CHUNK_OVERLAP_SECS", "0")
    for term in ("Sabine Müller", "Daniel Weber"):
        result = engine.transcribe("file.wav", prompt=term + ", MFG=Gruß", boosting_strength="medium")
        assert "Gruß" in result.text
    engine._build_recognizer.assert_called_once_with("cpu", "medium")
    assert [c.kwargs["hotwords"] for c in beam.create_stream.call_args_list] == (
        ["Sabine Müller"] * 3 + ["Daniel Weber"] * 3
    )
    for prompt, strength in [("MFG=Gruß", "high"), ("", "low"), ("Müller", None)]:
        engine.transcribe("file.wav", prompt=prompt, boosting_strength=strength)
    assert greedy.create_stream.call_count == 9
    for call in greedy.create_stream.call_args_list:
        assert not call.kwargs


def test_nemo_restores_config_even_after_decode_error():
    omega = pytest.importorskip("omegaconf").OmegaConf
    engine = get_engine("nemo")("test", "cpu", "float32")
    model = engine._model = Mock()
    original = model.cfg.decoding = omega.create({"strategy": "greedy_batch", "durations": [0, 1, 2]})
    omega.set_struct(original, True)
    with pytest.raises(RuntimeError, match="audio failed"):
        with engine._boost_decoder(["München"], "medium"):
            config = model.change_decoding_strategy.call_args.args[0]
            assert config.greedy.boosting_tree.key_phrases_list == ["München"]
            assert config.greedy.boosting_tree_alpha > 0
            assert config.durations == original.durations
            raise RuntimeError("audio failed")
    assert model.change_decoding_strategy.call_args.args[0] == original
    assert "München" not in str(original)
    model.change_decoding_strategy.side_effect = [None, RuntimeError("restore failed")]
    with pytest.raises(RuntimeError, match="restore failed"):
        with engine._boost_decoder(["Daniel"], "low"):
            pass
    assert engine._model is None
