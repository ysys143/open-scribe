"""Nemotron 3 Diarization on MLX (mlx-audio) for one 16 kHz mono file, with its offline (30.4 s) buffer.

The model has eight output channels in order of first appearance. A ninth speaker does not get an error:
their speech lands on one of the eight, which is why the number of channels in use is reported.
"""
import json
import sys
import time

from huggingface_hub import snapshot_download
import mlx.core as mx
import numpy as np
from mlx_audio.vad import load

request = json.load(open(sys.argv[1], encoding='utf-8'))
path = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
model = load(path, strict=True)
model.set_streaming_config('offline')
probabilities = np.array(model.generate(request['audio']).speaker_probs.astype(mx.float32))
FRAME = 0.01
THRESHOLD = 0.5


def turns(active):
    """active: frames x speakers booleans."""
    result = []
    for speaker in range(active.shape[1]):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], active[:, speaker].astype(np.int8), [0]))))
        result += [{'start': round(float(start) * FRAME, 3), 'end': round(float(end) * FRAME, 3),
                    'speaker': f'SPEAKER_{speaker:02d}'} for start, end in zip(edges[::2], edges[1::2])]
    return sorted(result, key=lambda turn: turn['start'])


active = probabilities > THRESHOLD
# The exclusive view never gives two speakers the same instant, which is what words need.
exclusive = active & (np.arange(active.shape[1])[None, :] == probabilities.argmax(axis=1)[:, None])
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'turns': turns(exclusive), 'overlapping_turns': turns(active),
               'channels': int(active.shape[1]), 'channels_used': int(active.any(axis=0).sum()),
               'seconds': time.monotonic() - started}, stream)
