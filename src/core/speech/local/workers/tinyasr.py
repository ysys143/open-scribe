"""TinyASR through its C API. Needs only the standard library."""
import array
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import wave

request = json.load(open(sys.argv[1], encoding='utf-8'))
setup = request['setup']
models = Path(setup['models'])
# Kept in step with engines.tinyasr_pack; the worker cannot import the project.
installed = {}
for path in sorted(models.glob('*.tzf')):
    for code in path.stem.split('-'):
        if code not in installed or (code in ('ru', 'uk') and path.stem == 'en-ru-uk'):
            installed[code] = path

audio = wave.open(request['audio'], 'rb')
total = audio.getnframes()


def block(offset, count):
    """count samples from offset as C floats; only this much of the recording is held."""
    audio.setpos(offset)
    pcm = array.array('h', audio.readframes(count))
    values = array.array('f', (value / 32768 for value in pcm))
    return (ctypes.c_float * len(values)).from_buffer(values)


library = ctypes.CDLL(setup['library'])


def declare(name, restype, *argtypes):
    function = getattr(library, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


P, S, Z = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
floats = ctypes.POINTER(ctypes.c_float)
started = time.monotonic()
vad = (models / 'silero_vad.onnx').read_bytes()
language = request['language']
warning = None
if language is None:
    lid_bytes = (models / 'tinylid.bin').read_bytes()
    lid = declare('tinylid_load', P, S, Z)(lid_bytes, len(lid_bytes))
    declare('tinylid_set_vad', ctypes.c_int, P, S, Z)(lid, vad, len(vad))
    detect = declare('tinylid_detect', ctypes.c_int32, P, floats, Z, S, S, Z, floats)
    # One minute at the start, the middle and the end: the recogniser takes one language for the whole recording.
    window = min(total, 16000 * 60)
    scores = {}
    for offset in sorted({0, (total - window) // 2, total - window}):
        samples = block(offset, window)
        found = ctypes.create_string_buffer(32)
        probability = ctypes.c_float()
        if detect(lid, samples, len(samples), None, found, len(found), ctypes.byref(probability)) == 1:
            code = found.value.decode().split('-')[0]
            scores[code] = scores.get(code, 0) + probability.value
    if not scores:
        sys.exit('could not detect the language; pass --language')
    language = max(scores, key=scores.get)
    warning = 'mixed' if len(scores) > 1 else None
    print(f'detected language: {language}')
if language not in installed:
    sys.exit(f'TinyASR model for {language} is not installed. '
             f'Run: scr local setup tinyasr --language {language}')

error = ctypes.create_string_buffer(512)
loaded = declare('tinyasr_load_file', P, S, S, S, Z)(
    str(installed[language]).encode(), str(models / 'silero_vad.onnx').encode(), error, len(error))
if not loaded:
    sys.exit('tinyasr: ' + error.value.decode('utf-8', 'replace'))
try:
    cores = int(subprocess.check_output(['sysctl', '-n', 'hw.perflevel0.physicalcpu'], text=True))
except (OSError, ValueError, subprocess.CalledProcessError):
    cores = min(4, os.cpu_count() or 1)
declare('tinyasr_set_threads', None, P, ctypes.c_uint32)(loaded, cores)
handle = declare('tinyasr_file_new', P, P, S, ctypes.c_uint32, S, Z)(
    loaded, language.encode(), 0, error, len(error))
if not handle:
    sys.exit('tinyasr: ' + error.value.decode('utf-8', 'replace'))
push = declare('tinyasr_file_push', None, P, floats, Z)
finish = declare('tinyasr_file_finish', None, P)
next_piece = declare('tinyasr_file_next', S, P)
pieces = []


def drain():
    while True:
        value = next_piece(handle)
        if value is None:
            return
        pieces.extend(json.loads(value))


CHUNK = 16000 * 10
for offset in range(0, total, CHUNK):
    samples = block(offset, min(CHUNK, total - offset))
    push(handle, samples, len(samples))
    drain()
finish(handle)
drain()

text = ''
words = []
for piece in pieces:
    if not piece['text'].strip():
        continue
    text += ('' if not text or piece.get('join') else ' ') + piece['text'].strip()
    words.append({'word': piece['text'], 'start': piece['start'], 'end': piece['end']})
with open(request['output'], 'w', encoding='utf-8') as stream:
    json.dump({'text': text, 'words': words, 'language': language, 'language_warning': warning, 'seconds': time.monotonic() - started},
              stream, ensure_ascii=False)
