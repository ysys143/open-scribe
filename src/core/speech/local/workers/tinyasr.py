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

with wave.open(request['audio'], 'rb') as audio:
    pcm = array.array('h', audio.readframes(audio.getnframes()))
samples = (ctypes.c_float * len(pcm))(*(value / 32768 for value in pcm))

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
if language is None:
    lid_bytes = (models / 'tinylid.bin').read_bytes()
    lid = declare('tinylid_load', P, S, Z)(lid_bytes, len(lid_bytes))
    declare('tinylid_set_vad', ctypes.c_int, P, S, Z)(lid, vad, len(vad))
    found = ctypes.create_string_buffer(32)
    probability = ctypes.c_float()
    status = declare('tinylid_detect', ctypes.c_int32, P, floats, Z, S, S, Z, floats)(
        lid, samples, len(pcm), None, found, len(found), ctypes.byref(probability))
    if status != 1:
        sys.exit('could not detect the language; pass --language')
    language = found.value.decode().split('-')[0]
    print(f'detected language: {language} (p={probability.value:.2f})')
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
for offset in range(0, len(pcm), CHUNK):
    count = min(CHUNK, len(pcm) - offset)
    push(handle, ctypes.cast(ctypes.byref(samples, offset * 4), floats), count)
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
    json.dump({'text': text, 'words': words, 'language': language, 'seconds': time.monotonic() - started},
              stream, ensure_ascii=False)
