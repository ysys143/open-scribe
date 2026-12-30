"""Prepare and call the worker environments. Only `local setup` installs or downloads anything."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave

import httpx

from src.core.config.document import load_settings
from src.core.speech.checkpoint import ASRResponseError, write_json
from src.core.speech.local import guard
from src.core.speech.local.engines import (DIARIZATION_CHECKPOINT, DIARIZATION_REVISION, ENGINES,
                                           NEMOTRON_CHECKPOINT, NEMOTRON_REVISION, TINYASR_SHA256, tinyasr_pack)

HERE = Path(__file__).resolve().parent
PYTHON_VERSION = '3.12'
DIARIZE = 'diarize'                          # the default diarizer (pyannote community-1); no ASR model
NEMOTRON = 'diarize-nemotron-3'              # the other diarizer: fast, at most eight speakers
GUARDED = (DIARIZE, NEMOTRON)              # a fallback exists for these, so they are held back when memory is short
# Environments that hold Python packages; tinyasr is a Rust library and apple a Swift program.
PYTHON_RUNTIMES = ('whisper', 'mlx-audio', 'pyannote')


class LocalRuntimeError(ASRResponseError):
    pass


def root():
    return Path(os.getenv('OPEN_SCRIBE_LOCAL_HOME') or Path(load_settings()['paths']['data']) / 'local')


def hub():
    return root() / 'hub'


def setup_command(name):
    return 'scr local setup ' + name


def _runtime_of(name):
    if name == NEMOTRON:
        return 'mlx-audio'
    return 'pyannote' if name == DIARIZE else ENGINES['local/' + name].runtime


def fingerprint(name):
    """Changes when the pinned packages, checkpoint or compiled source change."""
    runtime = _runtime_of(name)
    parts = [runtime]
    if runtime in PYTHON_RUNTIMES:
        parts.append((HERE / 'requirements' / (runtime + '.txt')).read_text(encoding='utf-8'))
    if runtime == 'apple':
        parts.append((HERE / 'workers/apple.swift').read_text(encoding='utf-8'))
    if name == NEMOTRON:
        parts.append(NEMOTRON_REVISION)
    elif name == DIARIZE:
        parts.append(DIARIZATION_REVISION)
        # A copied model (--from) is told apart by its content.
        copied = root() / 'pyannote' / 'model.sha256'
        if copied.is_file():
            parts.append(copied.read_text(encoding='utf-8'))
    else:
        engine = ENGINES['local/' + name]
        parts += [str(engine.checkpoint), str(engine.revision), json.dumps(engine.options, sort_keys=True)]
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()


def worker_sources(name):
    """The code that turns audio into a result."""
    if name == NEMOTRON:
        script = 'nemotron.py'
    elif name == DIARIZE:
        script = 'pyannote.py'
    else:
        script = ENGINES['local/' + name].worker
    files = [script, '_pure.py'] + (['../chunks.py'] if script == 'cohere.py' else [])
    files += ['_batches.py'] if script == 'pyannote.py' else []
    return ''.join((HERE / 'workers' / file).read_text(encoding='utf-8') for file in files)


def result_fingerprint(name):
    """For cache keys: the installation and the worker code. A code change needs no new setup."""
    return hashlib.sha256((fingerprint(name) + worker_sources(name)).encode()).hexdigest()


def marker(name):
    return root() / _runtime_of(name) / (name + '.ready.json')


def ready(name):
    """The setup record, or a message naming the command that creates it."""
    try:
        record = json.loads(marker(name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        record = None
    if not record or record.get('fingerprint') != fingerprint(name):
        state = 'not installed' if record is None else 'out of date'
        raise LocalRuntimeError(f'Local runtime for {name} is {state}. Run: {setup_command(name)}')
    return record


def venv_python(runtime):
    return root() / runtime / 'venv/bin/python'


def worker_environment(offline=True):
    env = dict(os.environ, HF_HUB_CACHE=str(hub()), PYTHONUNBUFFERED='1', HF_HUB_DISABLE_TELEMETRY='1',
               PYANNOTE_METRICS_ENABLED='0')
    if offline:
        env.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    return env


def command(name, script):
    runtime = _runtime_of(name)
    python = str(venv_python(runtime)) if runtime in PYTHON_RUNTIMES else sys.executable
    return [python, '-I', str(HERE / 'workers' / script)]


def _audio_seconds(audio):
    try:
        with wave.open(str(audio), 'rb') as stream:
            return stream.getnframes() / stream.getframerate()
    except (OSError, EOFError, wave.Error):
        return 0  # the worker will report the unreadable file itself


def worker_limit(options, audio):
    """Seconds a worker may take: the configured wait, plus twice the recording's length.

    The slowest engine measured runs several times faster than real time, so only a stuck worker reaches it.
    """
    return int((options.get('request_timeout_seconds') or 1800) + 2 * _audio_seconds(audio))


def _lower_priority(child):
    try:
        os.setpriority(os.PRIO_PROCESS, child.pid, guard.NICE)
    except (AttributeError, OSError):
        pass  # no such call here, or the worker is already gone


def _wait(child, name, timeout):
    """Wait for the worker, and take it down with us if we are stopped or it takes too long."""
    previous = {}
    # Signal handlers can be set on the main thread only. Off it (parallel playlist runs), a SIGTERM or SIGHUP sent
    # to this process alone leaves the worker running until it finishes; Ctrl-C reaches the whole process group.

    def stopped(signum, frame):
        raise SystemExit(128 + signum)

    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(signum) == signal.SIG_DFL:
                previous[signum] = signal.signal(signum, stopped)
    try:
        deadline = None if timeout is None else time.monotonic() + timeout
        critical = 0
        while True:
            left = None if deadline is None else max(0, deadline - time.monotonic())
            step = left
            if name in GUARDED:  # wake up to read the memory pressure
                step = guard.POLL_SECONDS if left is None else min(guard.POLL_SECONDS, left)
            try:
                return child.wait(step)
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    raise LocalRuntimeError(f'Local {name} worker was stopped after {timeout}s; raise '
                                            'stages.asr.options.request_timeout_seconds if the recording needs '
                                            'longer') from None
            level = guard.pressure_level()
            critical = critical + 1 if level is not None and level >= guard.CRITICAL else 0
            if critical >= guard.CRITICAL_SAMPLES:
                raise LocalRuntimeError(f'Local {name} worker was stopped: memory pressure stayed critical')
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def run_worker(name, argv, request, timeout=None):
    """Run one worker on one request and return the JSON it wrote.

    A diarizer waits its turn and is not started on a machine short of memory; see guard.py.
    """
    if name not in GUARDED:
        return _run_worker(name, argv, request, timeout)
    with guard.one_at_a_time(root()) as held:
        if not held:
            raise LocalRuntimeError(f'Another local diarization was still running after {guard.LOCK_WAIT_SECONDS}s')
        seconds = _audio_seconds(request.get('audio'))
        fixed = request.get('fixed_batches') or []
        given = [key for key in guard.BATCH_KEYS if key in request]
        automatic = [key for key in given if key not in fixed]
        if automatic:
            batch, problem = guard.start_batch(name, seconds, [request[key] for key in fixed])
        else:
            batch = max((request[key] for key in given), default=guard.BATCHES[0])
            problem = guard.memory_problem(name, seconds, batch)
        if problem:
            raise LocalRuntimeError(problem)
        request = {**request, **{key: min(batch, request[key]) for key in automatic}}
        if request.get('device') == 'mps':
            largest = max((request[key] for key in given), default=guard.BATCHES[0])
            request['gpu_memory_bytes'] = guard.gpu_limit_bytes(name, seconds, largest)
        result = _run_worker(name, argv, request, timeout, () if held is True else (held,))
        used = {key: (result.get('batch_sizes') or request)[key] for key in automatic}
        if any(size < guard.BATCHES[0] for size in used.values()):
            print('[INFO] Local diarization lowered its batch size to fit the memory: '
                  + ', '.join(f'{key.split("_")[0]} {size}' for key, size in used.items()), flush=True)
        return result


def _run_worker(name, argv, request, timeout, inherited=()):
    with tempfile.TemporaryDirectory(prefix='scribe-local-') as temporary:
        folder = Path(temporary)
        output = folder / 'result.json'
        request_path = folder / 'request.json'
        write_json(request_path, {**request, 'output': str(output)})
        with (folder / 'worker.log').open('w+b') as log:
            child = subprocess.Popen([*argv, str(request_path)], stdout=log, stderr=subprocess.STDOUT,
                                     env=worker_environment(), pass_fds=inherited)
            if name in GUARDED:
                _lower_priority(child)
            code = _wait(child, name, timeout)
            if code == -signal.SIGINT:  # Ctrl-C reaches the whole process group; the child may be seen first
                raise KeyboardInterrupt
            if code != 0 or not output.is_file():
                log.seek(0)
                tail = log.read().decode('utf-8', 'replace').strip().splitlines()[-12:]
                raise LocalRuntimeError(f'Local {name} worker failed (exit {code}):\n' + '\n'.join(tail))
        return json.loads(output.read_text(encoding='utf-8'))


# Setup --------------------------------------------------------------------------------------------

def _run(argv, **options):
    print('$ ' + ' '.join(str(a) for a in argv), flush=True)
    subprocess.run([str(a) for a in argv], check=True, **options)


def _require(tool, why):
    path = shutil.which(tool)
    if not path:
        raise LocalRuntimeError(f'{tool} is required {why}; install it and run setup again')
    return path


def _python_environment(runtime):
    uv = _require('uv', 'to create the isolated Python environment (https://docs.astral.sh/uv/)')
    python = venv_python(runtime)
    if not python.is_file():
        _run([uv, 'venv', '--python', PYTHON_VERSION, python.parents[1]])
    _run([uv, 'pip', 'install', '--require-hashes', '--python', python, '-r', HERE / 'requirements' / (runtime + '.txt')])
    return python


def _snapshot(python, repository, revision):
    _run([python, '-I', HERE / 'workers/fetch.py', repository, revision, hub()], env=worker_environment(offline=False))


def _download_tinyasr(checkpoint, revision, name, target):
    """One model file, kept only if it is the published one."""
    url = f'https://huggingface.co/{checkpoint}/resolve/{revision}/models/{name}.gz'
    print('Downloading ' + url, flush=True)
    packed = target.with_name(target.name + '.gz.part')
    partial = target.with_name(target.name + '.part')
    digest = hashlib.sha256()
    try:
        with httpx.stream('GET', url, follow_redirects=True, timeout=300) as response:
            response.raise_for_status()
            with packed.open('wb') as stream:
                for block in response.iter_bytes():
                    digest.update(block)
                    stream.write(block)
        if digest.hexdigest() != TINYASR_SHA256[name]:
            raise LocalRuntimeError(f'{name} does not match its published checksum; nothing was installed')
        with gzip.open(packed, 'rb') as source, partial.open('wb') as stream:
            shutil.copyfileobj(source, stream)
        partial.replace(target)
    finally:
        packed.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)


def _setup_tinyasr(engine, languages):
    packs = []
    for language in languages:
        pack = tinyasr_pack(language)
        if pack is None:
            raise LocalRuntimeError(f'TinyASR has no model for language {language}')
        packs.append(pack)
    folder = root() / 'tinyasr'
    source = folder / 'source'
    library = folder / ('libtinyasr.dylib' if sys.platform == 'darwin' else 'libtinyasr.so')
    commit = engine.options['commit']
    stamp = folder / 'library.commit'
    if not library.is_file() or not stamp.is_file() or stamp.read_text() != commit:
        git = _require('git', 'to fetch the TinyASR source')
        cargo = _require('cargo', 'to build TinyASR (https://rustup.rs/)')
        source.mkdir(parents=True, exist_ok=True)
        if not (source / '.git').is_dir():
            _run([git, 'init', '-q'], cwd=source)
            _run([git, 'remote', 'add', 'origin', engine.options['source']], cwd=source)
        # The repository carries every model; fetch the code only.
        _run([git, 'sparse-checkout', 'set', '--no-cone', '/*', '!/models/', '!/web/'], cwd=source)
        _run([git, 'fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', commit], cwd=source)
        _run([git, 'checkout', '-q', commit], cwd=source)
        _run([cargo, 'rustc', '--release', '--lib', '--features', 'c-api', '--crate-type', 'cdylib'],
             cwd=source, env=dict(os.environ, CARGO_TARGET_DIR=str(folder / 'target')))
        shutil.copy2(folder / 'target/release' / library.name, library)
        stamp.write_text(commit)
    models = folder / 'models' / engine.revision
    models.mkdir(parents=True, exist_ok=True)
    for name in ['silero_vad.onnx', 'tinylid.bin'] + [pack + '.tzf' for pack in packs]:
        if not (models / name).is_file():
            _download_tinyasr(engine.checkpoint, engine.revision, name, models / name)
    installed = sorted(path.stem for path in models.glob('*.tzf'))
    return {'library': str(library), 'models': str(models), 'packs': installed}


def _setup_apple(languages):
    if sys.platform != 'darwin':
        raise LocalRuntimeError('Apple Speech needs macOS 26 or newer')
    swiftc = _require('swiftc', 'to build the Apple Speech helper (install Xcode or its command line tools)')
    folder = root() / 'apple'
    folder.mkdir(parents=True, exist_ok=True)
    binary = folder / 'apple-speech'
    _run([swiftc, '-O', '-parse-as-library', HERE / 'workers/apple.swift', '-o', binary])
    for language in languages:
        _run([binary, 'install', language])
    return {'binary': str(binary)}


def _tree_sha256(folder):
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob('*') if p.is_file()):
        digest.update(str(path.relative_to(folder)).encode() + b'\0')
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
    return digest.hexdigest()


def _setup_diarize(source_directory):
    python = _python_environment('pyannote')
    folder = root() / 'pyannote'
    target, stamp = folder / 'model', folder / 'model.sha256'
    if source_directory:
        source = Path(source_directory).expanduser().resolve()
        if not (source / 'config.yaml').is_file():
            raise LocalRuntimeError(f'No config.yaml in {source}')
        # Copy aside first: a failed copy leaves the installed model and its record as they were.
        folder.mkdir(parents=True, exist_ok=True)
        staged = folder / 'model.new'
        shutil.rmtree(staged, ignore_errors=True)
        try:
            shutil.copytree(source, staged, ignore=shutil.ignore_patterns('.cache'))
            content = _tree_sha256(staged)
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        marker(DIARIZE).unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)
        staged.rename(target)
        stamp.write_text(content, encoding='utf-8')
        return {'model': str(target)}
    try:
        _snapshot(python, DIARIZATION_CHECKPOINT, DIARIZATION_REVISION)
    except subprocess.CalledProcessError:
        raise LocalRuntimeError(
            f'Could not download {DIARIZATION_CHECKPOINT} (the error is above); nothing was marked ready.\n'
            'The model is gated. Once:\n'
            f'  1. Sign in at https://huggingface.co/{DIARIZATION_CHECKPOINT} and accept its terms.\n'
            '  2. Create a read token at https://huggingface.co/settings/tokens.\n'
            f'  3. With that token in the environment variable HF_TOKEN, run: {setup_command(DIARIZE)}\n'
            f'With a copy of the model already on disk: {setup_command(DIARIZE)} --from <directory>\n'
            f'Or use Nemotron 3 (at most 8 speakers): {setup_command(NEMOTRON)}, and set '
            'stages.asr.options.provider_options.local.diarizer to nemotron-3.') from None
    # Only now: a failed download leaves a copied model and its record as they were.
    stamp.unlink(missing_ok=True)
    return {'model': str(hub() / ('models--' + DIARIZATION_CHECKPOINT.replace('/', '--'))
                         / 'snapshots' / DIARIZATION_REVISION)}


def setup(name, languages=(), source_directory=None):
    if name == DIARIZE:
        record = _setup_diarize(source_directory)
    elif name == NEMOTRON:
        _snapshot(_python_environment(_runtime_of(name)), NEMOTRON_CHECKPOINT, NEMOTRON_REVISION)
        record = {}
    else:
        engine = ENGINES['local/' + name]
        if engine.runtime == 'tinyasr':
            record = _setup_tinyasr(engine, languages or ('en', 'ko'))
        elif engine.runtime == 'apple':
            record = _setup_apple(languages or ('en', 'ko'))
        else:
            python = _python_environment(engine.runtime)
            _snapshot(python, engine.checkpoint, engine.revision)
            record = {}
    write_json(marker(name), {**record, 'fingerprint': fingerprint(name)})
    print(f'[OK] {name} is ready under {root()}', flush=True)
