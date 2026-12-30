"""Cohere Transcribe 2 on MLX (mlx-audio), with the model's own word times, a few minutes of audio at a time.

mlx-audio aligns each segment of at most 35 s as it decodes it, and raises when the text cannot be placed on the audio:
a repetition or invented text longer than the segment has frames for, or none at all. In one call over a whole recording
that error discards everything. Here the recording is read piece by piece, a piece that raises it is cut near its middle
and done again, and only what still fails at the smallest size is left out, as a marked gap.
"""
import array
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import wave

from huggingface_hub import snapshot_download
import mlx.core as mx
from mlx_audio.stt import load
from mlx_audio.stt.models.cohere_asr_v2 import alignment

GAP = ' [전사 실패 구간: 확인 필요]'
# Only these are about one stretch of audio or its text; anything else is raised as it is.
ABOUT_THE_AUDIO = ('Not enough audio frames', 'No feasible word boundary alignment', 'Piece outside CTC vocabulary')
RATE = 16000


class Unplaceable(Exception):
    pass


def _chunks():
    """The quiet-point cutter, loaded by file path: the worker cannot import the project."""
    spec = importlib.util.spec_from_file_location('chunks', Path(__file__).parents[1] / 'chunks.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


align = alignment.WordAligner.align


def align_or_name_the_error(*args, **kwargs):
    try:
        return align(*args, **kwargs)
    except ValueError as error:
        if str(error).startswith(ABOUT_THE_AUDIO):
            raise Unplaceable(str(error)) from None
        raise


alignment.WordAligner.align = align_or_name_the_error

request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
path = snapshot_download(request['checkpoint'], revision=request['revision'], local_files_only=True)
started = time.monotonic()
model = load(path)
chunks = _chunks()
texts, words, failed, done, last_error = [], [], [], 0, None

with wave.open(request['audio'], 'rb') as audio, tempfile.TemporaryDirectory(prefix='scribe-cohere-') as temporary:
    piece = Path(temporary) / 'piece.wav'

    def transcribe(first, end):
        """Samples first to end; only this much of the recording is held."""
        global done, last_error
        audio.setpos(first)
        data = audio.readframes(end - first)
        with wave.open(str(piece), 'wb') as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(data)
        offset = first / RATE
        try:
            result = model.generate(str(piece), language=request['language'], transcript_mode='verbatim',
                                    word_timestamps=True)
        except Unplaceable as error:
            result, last_error = None, error
            print(f'word alignment failed between {offset:.1f}s and {end / RATE:.1f}s: {error}', flush=True)
        finally:
            mx.clear_cache()
        if result is not None:
            done += 1
            if result.text.strip():
                texts.append(result.text)
            words.extend({'word': word['word'], 'start': offset + float(word['start']),
                          'end': offset + float(word['end'])}
                         for segment in result.segments for word in segment.get('words', []))
        elif end - first > 2 * request['smallest'] * RATE:
            samples = array.array('h', data)
            if sys.byteorder == 'big':
                samples.byteswap()
            middle = first + chunks.middle_cut(samples)
            transcribe(first, middle)
            transcribe(middle, end)
        else:
            texts.append(GAP.strip())
            words.append({'word': GAP.strip(), 'start': offset, 'end': end / RATE})
            failed.append({'start': offset, 'end': end / RATE, 'kind': 'not_transcribed'})

    for start, stop in request['chunks']:
        transcribe(round(start * RATE), round(stop * RATE))

if failed and not done:
    raise RuntimeError(f'no piece of the recording could be transcribed: {last_error}')
# Joined as the library joins its own segments.
text = ('' if request['language'] in ('ja', 'zh') else ' ').join(texts)
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': text, 'words': words, 'language': request['language'], 'failed_segments': failed,
               'seconds': time.monotonic() - started}, stream, ensure_ascii=False)
