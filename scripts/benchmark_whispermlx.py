"""WhisperX-on-MLX (whispermlx) worker, used only to compare it with calling mlx-whisper directly.

Not an engine of open-scribe. benchmark_local.py runs it through `uv run --with whispermlx==VERSION`.
It downloads VAD and wav2vec2 alignment models on first use.
"""
import json
import sys
import time

import whispermlx

request = json.load(open(sys.argv[1], encoding='utf-8'))
started = time.monotonic()
model = whispermlx.load_model(request['model'], device='cpu', language=request['language'])
audio = whispermlx.load_audio(request['audio'])
result = model.transcribe(audio)
aligner, metadata = whispermlx.load_align_model(language_code=request['language'], device='cpu')
aligned = whispermlx.align(result['segments'], aligner, metadata, audio, device='cpu')
words = [word for segment in aligned['segments'] for word in segment.get('words', [])]
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': ' '.join(segment['text'].strip() for segment in result['segments']),
               'words': [word for word in words if 'start' in word], 'words_total': len(words),
               'align_model': str(metadata.get('type')), 'seconds': time.monotonic() - started},
              stream, ensure_ascii=False)
