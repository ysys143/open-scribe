"""Cohere Transcribe 2 on MLX (mlx-audio), with the model's own word times.

mlx-audio aligns each segment of at most 35 s as it decodes it, and raises when the text cannot be placed on the audio:
a repetition or invented text longer than the segment has frames for, or none at all. That error would discard the whole
recording, so it is caught here and only that segment goes without word times.
"""
import json
import sys
import time

from huggingface_hub import snapshot_download
from mlx_audio.stt import load
from mlx_audio.stt.models.cohere_asr_v2 import alignment

MARK = '[확인 필요: 단어 시각 없음]'

align = alignment.WordAligner.align


def align_or_give_up(self, text, language, logits, boundary_logits, length, offset=0.0):
    try:
        return align(self, text, language, logits, boundary_logits, length, offset)
    except ValueError as error:
        print(f'word alignment failed for the segment at {offset:.1f}s: {error}', flush=True)
        return None


alignment.WordAligner.align = align_or_give_up

request = json.load(open(sys.argv[1], encoding='utf-8'))
path = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
model = load(path)
result = model.generate(request['audio'], language=request['language'], transcript_mode='verbatim',
                        word_timestamps=True)
texts, words, failed = [], [], []
for segment in result.segments:
    text = segment.get('text', '')
    found = segment.get('words', [])
    if found is None:
        # One unit over the whole segment: that the text belongs there is known, where each word falls is not.
        text = f'{MARK} {text}'
        found = [{'word': text, 'start': segment['start'], 'end': segment['end']}]
        failed.append({'start': float(segment['start']), 'end': float(segment['end']), 'kind': 'unaligned'})
    texts.append(text)
    words += [{'word': word['word'], 'start': float(word['start']), 'end': float(word['end'])} for word in found]
# Joined as the library joins them.
text = ('' if request['language'] in ('ja', 'zh') else ' ').join(texts) if failed else result.text
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': text, 'words': words, 'language': request['language'], 'failed_segments': failed,
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
