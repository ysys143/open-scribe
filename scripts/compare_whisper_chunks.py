"""How Whisper is given a long recording: whole, or cut at pauses (the table in docs/local-engines.md).

  <local>/whisper/venv/bin/python scripts/compare_whisper_chunks.py WORK SNAPSHOT

WORK is benchmark_local.py's work directory (fleurs/<language>/audio.wav and reference.txt).
"""
import json
from pathlib import Path
import sys
import wave

import mlx_whisper
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_local import error_rates  # noqa: E402
from src.core.speech.local import chunks  # noqa: E402

work, model = Path(sys.argv[1]), sys.argv[2]
for language in ('ko', 'en'):
    folder = work / 'fleurs' / language
    with wave.open(str(folder / 'audio.wav')) as audio:
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768
    reference = (folder / 'reference.txt').read_text(encoding='utf-8')
    for name, bounds, previous in (('whole', None, False), ('whole, previous text', None, True),
                                   ('pauses 20-30 s', (20, 30), False), ('pauses 8-15 s', (8, 15), False)):
        common = dict(path_or_hf_repo=model, language=language, word_timestamps=True, verbose=None,
                      condition_on_previous_text=previous)
        if bounds is None:
            text = mlx_whisper.transcribe(samples, **common)['text']
        else:
            chunks.MIN_SECONDS, chunks.MAX_SECONDS = bounds
            text = ''.join(mlx_whisper.transcribe(samples[int(a * 16000):int(b * 16000)], **common)['text']
                           for a, b in chunks.quiet_chunks(folder / 'audio.wav'))
        rates = error_rates(reference, text)
        print(json.dumps({'language': language, 'input': name, 'cer': rates['cer'], 'wer': rates['wer']}), flush=True)
