"""Cohere Transcribe 2 on MLX (mlx-audio), with the model's own word times."""
import json
import sys
import time

from huggingface_hub import snapshot_download
from mlx_audio.stt import load

request = json.load(open(sys.argv[1], encoding='utf-8'))
path = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
model = load(path)
result = model.generate(request['audio'], language=request['language'], transcript_mode='verbatim',
                        word_timestamps=True)
words = [{'word': word['word'], 'start': float(word['start']), 'end': float(word['end'])}
         for segment in result.segments for word in segment.get('words', [])]
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': result.text, 'words': words, 'language': request['language'],
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
