"""Whisper on MLX with word times from its cross-attention alignment, one piece of the recording at a time."""
import importlib.util
import json
from pathlib import Path
import sys
import time
import wave

from huggingface_hub import snapshot_download
import mlx.core as mx
import mlx_whisper
from mlx_whisper.audio import N_FRAMES, N_SAMPLES, log_mel_spectrogram, pad_or_trim
from mlx_whisper.transcribe import ModelHolder
import numpy as np

def _pure():
    """The sibling module, without putting this directory (which has a pyannote.py) on the import path."""
    spec = importlib.util.spec_from_file_location('_pure', Path(__file__).with_name('_pure.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


request = json.load(open(sys.argv[1], encoding='utf-8'))
model = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
with wave.open(request['audio'], 'rb') as audio:
    samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768
started = time.monotonic()
pieces = []
for start, end in request['chunks']:
    piece = samples[int(start * 16000):int(end * 16000)]
    # Whisper invents text for digital silence.
    if piece.size and np.abs(piece).max() >= 1e-3:
        pieces.append((start, end - start, piece))


def detect(piece):
    whisper = ModelHolder.get_model(model, mx.float16)
    mel = log_mel_spectrogram(piece, n_mels=whisper.dims.n_mels, padding=N_SAMPLES)
    _, probabilities = whisper.detect_language(pad_or_trim(mel, N_FRAMES, axis=-2).astype(mx.float16))
    code = max(probabilities, key=probabilities.get)
    return code, probabilities[code]


# Told apart piece by piece: the first piece must not decide for the whole recording.
if request['language']:
    chosen, language, warning = [request['language']] * len(pieces), request['language'], None
else:
    chosen, language, warning = _pure().pick_languages([(seconds, *detect(piece)) for _, seconds, piece in pieces])
texts, words, failed, broke = [], [], [], None
for (start, seconds, piece), spoken in zip(pieces, chosen):
    try:
        result = mlx_whisper.transcribe(piece, path_or_hf_repo=model, language=spoken, word_timestamps=True,
                                        condition_on_previous_text=False, verbose=None)
    except Exception as error:
        # One piece must not lose the others: leave a marked gap over exactly its time.
        print(f'transcription failed for the piece at {start:.1f}s: {type(error).__name__}: {error}', flush=True)
        broke = error
        gap = ' [전사 실패 구간: 확인 필요]'
        texts.append(gap)
        words.append({'word': gap, 'start': start, 'end': start + seconds})
        failed.append({'start': start, 'end': start + seconds, 'kind': 'not_transcribed'})
        continue
    if not result['text'].strip():
        continue
    texts.append(result['text'])
    words += [{'word': word['word'], 'start': start + float(word['start']), 'end': start + float(word['end'])}
              for segment in result['segments'] for word in segment.get('words', [])]
# Every piece failing is not a bad piece: the engine does not work.
if failed and len(failed) == len(texts):
    raise broke
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': ''.join(texts), 'words': words, 'language': language, 'language_warning': warning, 'failed_segments': failed,
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
