"""NVIDIA's Nemotron 3 Diarization weights through transformers, to check the MLX conversion against.

Not an engine of open-scribe. benchmark_local.py runs it through `uv run --with transformers==VERSION --with torch`.
Downloads nvidia/Nemotron-3-Diarization on first use.
"""
import json
import sys
import time
import wave

import numpy as np
import torch
from transformers import AutoModelForAudioFrameClassification, AutoProcessor

request = json.load(open(sys.argv[1], encoding='utf-8'))
with wave.open(request['audio'], 'rb') as audio:
    samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768
started = time.monotonic()
processor = AutoProcessor.from_pretrained(request['checkpoint'], revision=request['revision'])
model = AutoModelForAudioFrameClassification.from_pretrained(request['checkpoint'], revision=request['revision'])
device = 'mps' if torch.backends.mps.is_available() else 'cpu'
model.to(device).eval()
inputs = processor(samples, sampling_rate=16000).to(device, dtype=model.dtype)
with torch.inference_mode():
    probabilities = model(**inputs).logits[0].float().cpu().numpy()
# The card's snippet names these logits; they are probabilities already if they stay within [0, 1].
if probabilities.min() < 0 or probabilities.max() > 1:
    probabilities = 1 / (1 + np.exp(-probabilities))
active = probabilities > 0.5


def turns(active):
    result = []
    for speaker in range(active.shape[1]):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], active[:, speaker].astype(np.int8), [0]))))
        result += [{'start': round(float(start) * 0.01, 3), 'end': round(float(end) * 0.01, 3),
                    'speaker': f'SPEAKER_{speaker:02d}'} for start, end in zip(edges[::2], edges[1::2])]
    return sorted(result, key=lambda turn: turn['start'])


exclusive = active & (np.arange(active.shape[1])[None, :] == probabilities.argmax(axis=1)[:, None])
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'turns': turns(exclusive), 'overlapping_turns': turns(active), 'frames': int(active.shape[0]),
               'seconds': time.monotonic() - started}, stream)
