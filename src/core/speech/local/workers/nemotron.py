"""Nemotron 3 Diarization on MLX (mlx-audio) for one 16 kHz mono file, with its offline (30.4 s) buffer.

The model has eight output channels in order of first appearance. A ninth speaker does not get an error:
their speech lands on one of the eight, which is why the number of channels in use is reported.
"""
import importlib.util
import json
from pathlib import Path
import sys
import time

from huggingface_hub import snapshot_download
import mlx.core as mx
import numpy as np
from mlx_audio.vad import load

def _pure():
    """The sibling module, without putting this directory (which has a pyannote.py) on the import path."""
    spec = importlib.util.spec_from_file_location('_pure', Path(__file__).with_name('_pure.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


request = json.load(open(sys.argv[1], encoding='utf-8'))
path = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
model = load(path, strict=True)
model.set_streaming_config('offline')
probabilities = np.array(model.generate(request['audio']).speaker_probs.astype(mx.float32))
FRAME = 0.01
THRESHOLD = 0.5


single, everyone, used = _pure().timelines(probabilities.tolist(), THRESHOLD, FRAME)
# The one-speaker view never gives two speakers the same instant, which is what words need.
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'turns': single, 'overlapping_turns': everyone,
               'channels': len(probabilities.tolist()[0]), 'channels_used': used,
               'seconds': time.monotonic() - started}, stream)
