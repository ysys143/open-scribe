"""Frame probabilities of Nemotron 3 Diarization, for analyze_diarization.py.

  <local>/mlx-audio/venv/bin/python scripts/dump_nemotron_probabilities.py mlx SNAPSHOT OUT PRESET GAIN wav...
  uv run --no-project --with transformers==5.27.1 --with torch python scripts/dump_nemotron_probabilities.py source OUT wav...

PRESET is offline or low; GAIN is none, peak or a number of decibels.
"""
import sys
from pathlib import Path
import wave

import numpy as np


def samples_of(path):
    with wave.open(path) as audio:
        return np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768


def mlx(snapshot, out, preset, gain, *paths):
    import mlx.core as mx
    from mlx_audio.vad import load
    model = load(snapshot, strict=True)
    model.set_streaming_config(preset)
    for path in paths:
        x = samples_of(path)
        if gain == 'peak':
            x = x / max(1e-6, np.abs(x).max()) * 0.95
        elif gain != 'none':
            x = np.clip(x * 10 ** (float(gain) / 20), -1, 1)
        np.save(Path(out) / (Path(path).stem + '.npy'), np.array(model.generate(x).speaker_probs.astype(mx.float32)))


def source(out, *paths):
    import torch
    from transformers import AutoModelForAudioFrameClassification, AutoProcessor
    checkpoint, revision = 'nvidia/Nemotron-3-Diarization', '52a432672732425e4c19765b9fec9b5810e6f4ba'
    processor = AutoProcessor.from_pretrained(checkpoint, revision=revision)
    model = AutoModelForAudioFrameClassification.from_pretrained(checkpoint, revision=revision).to('mps').eval()
    for path in paths:
        inputs = processor(samples_of(path), sampling_rate=16000).to('mps', dtype=model.dtype)
        with torch.inference_mode():
            values = model(**inputs).logits[0].float().cpu().numpy()
        if values.min() < 0 or values.max() > 1:
            values = 1 / (1 + np.exp(-values))
        np.save(Path(out) / (Path(path).stem + '.npy'), values)


if __name__ == '__main__':
    kind, rest = sys.argv[1], sys.argv[2:]
    Path(rest[1] if kind == 'mlx' else rest[0]).mkdir(parents=True, exist_ok=True)
    {'mlx': mlx, 'source': source}[kind](*rest)
