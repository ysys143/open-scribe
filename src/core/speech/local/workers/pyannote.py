"""pyannote community-1 speaker turns for one 16 kHz mono PCM16 file."""
import json
import sys
import time
import wave

import numpy as np
import torch
from pyannote.audio import Pipeline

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
pipeline.to(torch.device(request['device']))
hints = {key: request[key] for key in ('num_speakers', 'min_speakers', 'max_speakers') if request.get(key)}
output = pipeline({'waveform': torch.from_numpy(samples)[None], 'sample_rate': rate}, **hints)


def turns(annotation):
    return [{'start': round(segment.start, 3), 'end': round(segment.end, 3), 'speaker': str(label)}
            for segment, _, label in annotation.itertracks(yield_label=True)]


# The exclusive view never gives two speakers the same instant, which is what words need.
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'turns': turns(output.exclusive_speaker_diarization),
               'overlapping_turns': turns(output.speaker_diarization),
               'seconds': time.monotonic() - started}, stream)
