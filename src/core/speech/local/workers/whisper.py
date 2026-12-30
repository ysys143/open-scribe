"""Whisper on MLX with word times from its cross-attention alignment, one piece of the recording at a time."""
import json
import sys
import time
import wave

from huggingface_hub import snapshot_download
import mlx_whisper
import numpy as np

request = json.load(open(sys.argv[1], encoding='utf-8'))
model = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
with wave.open(request['audio'], 'rb') as audio:
    samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype(np.float32) / 32768
started = time.monotonic()
language = request['language']
texts, words = [], []
for start, end in request['chunks']:
    piece = samples[int(start * 16000):int(end * 16000)]
    # Whisper invents text for digital silence.
    if not piece.size or np.abs(piece).max() < 1e-3:
        continue
    result = mlx_whisper.transcribe(piece, path_or_hf_repo=model, language=language, word_timestamps=True,
                                    condition_on_previous_text=False, verbose=None)
    if not result['text'].strip():
        continue
    # One language for the whole recording: a short piece is easy to misdetect.
    language = language or result.get('language')
    texts.append(result['text'])
    words += [{'word': word['word'], 'start': start + float(word['start']), 'end': start + float(word['end'])}
              for segment in result['segments'] for word in segment.get('words', [])]
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': ''.join(texts), 'words': words, 'language': language,
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
