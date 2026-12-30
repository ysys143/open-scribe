"""Whisper on MLX with word times from its cross-attention alignment."""
import json
import sys
import time

import mlx_whisper
from huggingface_hub import snapshot_download

request = json.load(open(sys.argv[1], encoding='utf-8'))
model = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
result = mlx_whisper.transcribe(request['audio'], path_or_hf_repo=model, language=request['language'],
                                word_timestamps=True, condition_on_previous_text=False, verbose=None)
words = [{'word': word['word'], 'start': float(word['start']), 'end': float(word['end'])}
         for segment in result['segments'] for word in segment.get('words', [])]
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': result['text'], 'words': words, 'language': result.get('language'),
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
