"""Cohere ASR v2 inference, run by cohere_engine in the Transformers 5 venv.

Only local snapshot paths and mono PCM WAV paths cross the pipe. Keep the
model resident between requests, and reserve stdout for JSON replies.
"""
import json
import logging
import sys
import wave

import numpy as np


def _batches(wav, extractor, batch_size):
    """Use Cohere's quiet-point splitter *before* allocating mel features.

    The processor normally pads and transforms the entire recording in one
    batch. Read one extra sample so even the last full window is split at
    a quiet point when more audio follows. Resume at the exact sample.
    """
    import torch

    rate = wav.getframerate()
    limit = round(rate * extractor.max_audio_clip_s) * batch_size
    while wav.tell() < wav.getnframes():
        start = wav.tell()
        pcm = np.frombuffer(wav.readframes(limit + 1), dtype="<i2")
        # A single feature frame cannot be variance-normalized.
        if len(pcm) < 2 * extractor.hop_length:
            break
        samples = torch.from_numpy(pcm.astype(np.float32)).div_(32768)
        chunks = extractor._split_audio_chunks_energy(samples)[:batch_size]
        wav.setpos(start + sum(len(chunk) for chunk in chunks))
        yield start, [chunk.numpy() for chunk in chunks]


def _decode(processor, model, audio, language, transcript_mode):
    import torch

    with torch.inference_mode():
        inputs = processor.apply_transcription_request(
            audio, language=language, transcript_mode=transcript_mode,
        )
        inputs = inputs.to(model.device, dtype=model.dtype)
        outputs = model.generate(**inputs, return_alignment_logits=True)
        texts = processor.decode(outputs.sequences, skip_special_tokens=True)
        return processor.align_word_timestamps(
            texts, outputs.alignment_logits, inputs["attention_mask"],
            language=language, audio_chunk_index=inputs["audio_chunk_index"],
        )


def transcribe(processor, model, path, language, batch_size, transcript_mode="verbatim"):
    with wave.open(path, "rb") as wav:
        rate = wav.getframerate()
        if (rate, wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Cohere requires 16 kHz mono PCM16")
        for start, audio in _batches(wav, processor.feature_extractor, batch_size):
            rows = _decode(processor, model, audio, language, transcript_mode)
            for row, samples in zip(rows, audio, strict=True):
                row["start"] = start / rate
                start += len(samples)
                row["end"] = start / rate
                if row["alignment_error"]:
                    logging.warning("Cohere alignment: %s", row["alignment_error"])
            yield {"rows": rows, "progress": wav.tell() / wav.getnframes()}


def main():
    output = sys.stdout
    sys.stdout = sys.stderr

    def send(message):
        print(json.dumps(message, allow_nan=False), file=output, flush=True)

    try:
        from transformers import CohereAsrV2ForConditionalGeneration, CohereAsrV2Processor

        config = json.loads(sys.stdin.readline())
        path = config["snapshot"]
        processor = CohereAsrV2Processor.from_pretrained(path, local_files_only=True)
        model = CohereAsrV2ForConditionalGeneration.from_pretrained(
            path, dtype=config["dtype"], local_files_only=True, use_safetensors=True,
        ).to(config["device"]).eval()
    except Exception as exc:
        logging.exception("Cohere model load failed")
        send({"error": str(exc)})
        return

    send({"ready": True})
    for line in sys.stdin:
        try:
            request = json.loads(line)
            for batch in transcribe(processor, model, **request):
                send(batch)
            send({"done": True})
        except Exception as exc:
            logging.exception("Cohere transcription failed")
            send({"error": str(exc)})


if __name__ == "__main__":
    main()
