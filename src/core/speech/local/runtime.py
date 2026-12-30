"""Prepare and call the worker environments. Only `local setup` installs or downloads anything."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import httpx

from src.core.config.document import load_settings
from src.core.speech.checkpoint import ASRResponseError, write_json
from src.core.speech.local.engines import (DIARIZATION_CHECKPOINT, DIARIZATION_REVISION, ENGINES,
                                           NEMOTRON_CHECKPOINT, NEMOTRON_REVISION, tinyasr_pack)

HERE = Path(__file__).resolve().parent
PYTHON_VERSION = '3.12'
DIARIZE = 'diarize'                          # the default diarizer (Nemotron 3); no ASR model
PYANNOTE = 'diarize-community-1'             # the other diarizer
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
    if name == DIARIZE:
        return 'mlx-audio'
    return 'pyannote' if name == PYANNOTE else ENGINES['local/' + name].runtime


def fingerprint(name):
    """Changes when the pinned packages, checkpoint or compiled source change."""
    runtime = _runtime_of(name)
    parts = [runtime]
    if runtime in PYTHON_RUNTIMES:
        parts.append((HERE / 'requirements' / (runtime + '.txt')).read_text(encoding='utf-8'))
    if runtime == 'apple':
        parts.append((HERE / 'workers/apple.swift').read_text(encoding='utf-8'))
    if name == DIARIZE:
        parts.append(NEMOTRON_REVISION)
    elif name == PYANNOTE:
        parts.append(DIARIZATION_REVISION)
    else:
        engine = ENGINES['local/' + name]
        parts += [str(engine.checkpoint), str(engine.revision), json.dumps(engine.options, sort_keys=True)]
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()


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


def run_worker(name, argv, request):
    """Run one worker on one request and return the JSON it wrote."""
    with tempfile.TemporaryDirectory(prefix='scribe-local-') as temporary:
        folder = Path(temporary)
        output = folder / 'result.json'
        request_path = folder / 'request.json'
        write_json(request_path, {**request, 'output': str(output)})
        with (folder / 'worker.log').open('w+b') as log:
            done = subprocess.run([*argv, str(request_path)], stdout=log, stderr=subprocess.STDOUT,
                                  env=worker_environment())
            if done.returncode != 0 or not output.is_file():
                log.seek(0)
                tail = log.read().decode('utf-8', 'replace').strip().splitlines()[-12:]
                raise LocalRuntimeError(f'Local {name} worker failed (exit {done.returncode}):\n' + '\n'.join(tail))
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
    _run([uv, 'pip', 'install', '--python', python, '-r', HERE / 'requirements' / (runtime + '.txt')])
    return python


def _snapshot(python, repository, revision):
    _run([python, '-I', HERE / 'workers/fetch.py', repository, revision, hub()], env=worker_environment(offline=False))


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
    for name in ['silero_vad.onnx', 'tinylid.bin', 'tinypar.tpar'] + [pack + '.tzf' for pack in packs]:
        target = models / name
        if target.is_file():
            continue
        url = f'https://huggingface.co/{engine.checkpoint}/resolve/{engine.revision}/models/{name}.gz'
        print('Downloading ' + url, flush=True)
        partial = target.with_name(target.name + '.part')
        with httpx.stream('GET', url, follow_redirects=True, timeout=300) as response:
            response.raise_for_status()
            with partial.with_suffix('.gz').open('wb') as stream:
                for block in response.iter_bytes():
                    stream.write(block)
        with gzip.open(partial.with_suffix('.gz'), 'rb') as packed, partial.open('wb') as stream:
            shutil.copyfileobj(packed, stream)
        partial.with_suffix('.gz').unlink()
        partial.replace(target)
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


def _setup_diarize(source_directory):
    python = _python_environment('pyannote')
    if source_directory:
        source = Path(source_directory).expanduser().resolve()
        if not (source / 'config.yaml').is_file():
            raise LocalRuntimeError(f'No config.yaml in {source}')
        target = root() / 'pyannote' / 'model'
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target, ignore=shutil.ignore_patterns('.cache'))
        return {'model': str(target)}
    try:
        _snapshot(python, DIARIZATION_CHECKPOINT, DIARIZATION_REVISION)
    except subprocess.CalledProcessError:
        raise LocalRuntimeError(
            f'Could not download {DIARIZATION_CHECKPOINT}. It is gated: accept its terms on Hugging Face and set '
            'HF_TOKEN for this command, or pass --from <directory> with a copy you already have.') from None
    return {'model': str(hub() / ('models--' + DIARIZATION_CHECKPOINT.replace('/', '--'))
                         / 'snapshots' / DIARIZATION_REVISION)}


def setup(name, languages=(), source_directory=None):
    if name == PYANNOTE:
        record = _setup_diarize(source_directory)
    elif name == DIARIZE:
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
