"""pyannote community-1 speaker turns for one 16 kHz mono PCM16 file."""
import importlib.util
import json
from pathlib import Path
import sys
import time
import wave

import numpy as np
import torch
from pyannote.audio import Pipeline

def _batches():
    """The sibling module, without putting this directory (which has a pyannote.py) on the import path."""
    spec = importlib.util.spec_from_file_location('_batches', Path(__file__).with_name('_batches.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


request = json.load(open(sys.argv[1], encoding='utf-8'))
with wave.open(request['audio'], 'rb') as audio:
    rate = audio.getframerate()
    # Divided in place, and the PCM bytes are dropped with the conversion: one copy of the recording, not three.
    samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32)
samples /= 32768
started = time.monotonic()
pipeline = Pipeline.from_pretrained(request['model'])
pipeline.segmentation_batch_size = request['segmentation_batch_size']
pipeline.embedding_batch_size = request['embedding_batch_size']
segmentation = pipeline._segmentation
segmentation.step = request['segmentation_step'] * segmentation.duration
if request['device'] == 'mps' and request.get('gpu_memory_bytes'):
    # Past this the allocator raises and the worker fails, instead of the machine swapping. 1.7 is its default.
    fraction = request['gpu_memory_bytes'] / torch.mps.recommended_max_memory()
    torch.mps.set_per_process_memory_fraction(min(1.7, fraction))
pipeline.to(torch.device(request['device']))
free = torch.mps.empty_cache if request['device'] == 'mps' else lambda: None
for stage, key in (('get_segmentations', 'segmentation_batch_size'), ('get_embeddings', 'embedding_batch_size')):
    fixed = key in (request.get('fixed_batches') or [])
    setattr(pipeline, stage, _batches().smaller_batches(getattr(pipeline, stage), pipeline, key, fixed, free))
hints = {key: request[key] for key in ('num_speakers', 'min_speakers', 'max_speakers') if request.get(key)}
output = pipeline({'waveform': torch.from_numpy(samples)[None], 'sample_rate': rate}, **hints)


def turns(annotation):
    return [{'start': round(segment.start, 3), 'end': round(segment.end, 3), 'speaker': str(label)}
            for segment, _, label in annotation.itertracks(yield_label=True)]


# The exclusive view never gives two speakers the same instant, which is what words need.
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'turns': turns(output.exclusive_speaker_diarization),
               'overlapping_turns': turns(output.speaker_diarization),
               'seconds': time.monotonic() - started,
               'batch_sizes': {key: getattr(pipeline, key)
                               for key in ('segmentation_batch_size', 'embedding_batch_size')}}, stream)
