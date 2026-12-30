#!/usr/bin/env python3
"""Run every local diarizer and recogniser once on one recording, one at a time, and measure each.

The workers come from a checkout that has the local engines (--code); their runtimes must already be
installed (`scr local setup`) under OPEN_SCRIBE_LOCAL_HOME or the data directory. Nothing is installed here.

  python3 scripts/run_local_models.py AUDIO.wav OUT --code PATH [--language ko]

AUDIO must be 16 kHz mono PCM16. OUT gets one <name>.json per model, as its worker wrote it, and
results.jsonl with wall time and the worker's peak memory. A name that already has a row is not run again.
The run stops if swap grows by more than --swap-gb, free disk falls under --disk-gb, or one model takes
longer than --minutes.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

DIARIZERS = ('nemotron-3', 'community-1')
RECOGNISERS = ('cohere-transcribe-2', 'cohere-transcribe-2-nano', 'apple-speech', 'tinyasr',
               'whisper-large-v3-turbo')


def swap_used_gb():
    text = subprocess.check_output(['sysctl', '-n', 'vm.swapusage'], text=True)
    value, unit = re.search(r'used = ([\d.]+)([MG])', text).groups()
    return float(value) / (1024 if unit == 'M' else 1)


def parse_peak_gb(report):
    """The larger of the two figures `/usr/bin/time -l` prints for the process, in GB."""
    found = [int(match.group(1)) for pattern in (r'(\d+)\s+peak memory footprint',
                                                 r'(\d+)\s+maximum resident set size')
             if (match := re.search(pattern, report))]
    return round(max(found) / 1e9, 2) if found else None


def breach(swap_growth, disk_free, seconds, limits):
    """Why the running model has to be stopped, or None."""
    if swap_growth > limits['swap_gb']:
        return f'swap grew by {swap_growth:.1f} GB'
    if disk_free < limits['disk_gb']:
        return f'only {disk_free:.1f} GB of disk left'
    if seconds > limits['minutes'] * 60:
        return f'ran longer than {limits["minutes"]} minutes'
    return None


def measure(argv, environment, folder, limits, baseline):
    """(exit code, stop reason, cost) of one worker process."""
    swap_peak = 0.0
    with open(folder / 'worker.log', 'w+b') as log:
        started = time.monotonic()
        child = subprocess.Popen(['/usr/bin/time', '-l', *argv], stdout=log, stderr=subprocess.STDOUT,
                                 env=environment, start_new_session=True)
        reason = None
        try:
            while child.poll() is None:
                growth = swap_used_gb() - baseline
                swap_peak = max(swap_peak, growth)
                reason = breach(growth, shutil.disk_usage(folder).free / 1e9, time.monotonic() - started, limits)
                if reason:
                    break
                time.sleep(2)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        wall = time.monotonic() - started
        log.seek(0)
        report = log.read().decode('utf-8', 'replace')
    return child.returncode, reason, {'wall_seconds': round(wall, 1), 'peak_gb': parse_peak_gb(report),
                                      'swap_growth_gb': round(swap_peak, 2),
                                      'disk_free_gb': round(shutil.disk_usage(folder).free / 1e9, 1)}


def jobs(audio, language, names):
    """(name, argv, request) for each model, built the way the application builds them."""
    from src.core.speech.local import chunks, diarization, runtime
    from src.core.speech.local.adapter import LocalAdapter
    from src.core.speech.local.engines import ENGINES, NEMOTRON_CHECKPOINT, NEMOTRON_REVISION, check_language
    adapter = LocalAdapter.__new__(LocalAdapter)
    for name in names:
        if name in DIARIZERS:
            key, script, _, settings = diarization.DIARIZERS[name]
            record = runtime.ready(key)
            chosen = diarization.DEFAULTS
            request = {item: chosen[item] for item in settings if item in chosen}
            if name == 'nemotron-3':
                request.update(checkpoint=NEMOTRON_CHECKPOINT, revision=NEMOTRON_REVISION)
            else:
                request['model'] = record['model']
            yield name, runtime.command(key, script), {**request, 'audio': str(audio)}
        else:
            engine = ENGINES['local/' + name]
            record = runtime.ready(engine.name)
            request = {'audio': str(audio), 'language': check_language(engine, language),
                       'checkpoint': engine.checkpoint, 'revision': engine.revision, 'setup': record}
            if engine.runtime == 'whisper':
                request['chunks'] = chunks.quiet_chunks(audio)
            yield name, adapter.worker_command(engine, record), request


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('audio', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--code', type=Path, required=True, help='checkout that has src/core/speech/local')
    parser.add_argument('--language', default='ko')
    parser.add_argument('--only', nargs='+', choices=DIARIZERS + RECOGNISERS)
    parser.add_argument('--swap-gb', type=float, default=4)
    parser.add_argument('--disk-gb', type=float, default=8)
    parser.add_argument('--minutes', type=float, default=15)
    args = parser.parse_args(argv)
    sys.path.insert(0, str(args.code.resolve()))
    from src.core.speech.local.runtime import worker_environment
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    results = out / 'results.jsonl'
    done = {json.loads(line)['name'] for line in results.read_text().splitlines()} if results.is_file() else set()
    names = [name for name in (args.only or DIARIZERS + RECOGNISERS) if name not in done]
    limits = {'swap_gb': args.swap_gb, 'disk_gb': args.disk_gb, 'minutes': args.minutes}
    baseline = swap_used_gb()
    print(f'swap in use before the first run: {baseline:.1f} GB', flush=True)
    for name, command, request in jobs(args.audio.resolve(), args.language, names):
        why = breach(swap_used_gb() - baseline, shutil.disk_usage(out).free / 1e9, 0, limits)
        if why:
            raise SystemExit(f'Stopped before {name}: {why}')
        output = out / (name + '.json')
        with tempfile.TemporaryDirectory(prefix='scribe-measure-') as temporary:
            folder = Path(temporary)
            request_path = folder / 'request.json'
            request_path.write_text(json.dumps({**request, 'output': str(output)}))
            print(f'[{name}] started', flush=True)
            code, reason, cost = measure([*command, str(request_path)], worker_environment(), folder, limits, baseline)
            tail = (folder / 'worker.log').read_text(errors='replace').splitlines()[-40:]
        ok = code == 0 and not reason and output.is_file()
        with results.open('a') as stream:
            stream.write(json.dumps({'name': name, 'ok': ok, 'stopped': reason, **cost}) + '\n')
        print(f'[{name}] {"ok" if ok else "FAILED"} {cost}', flush=True)
        if reason:
            raise SystemExit(f'Stopped at {name}: {reason}')
        if not ok:
            (out / (name + '.log')).write_text('\n'.join(tail))


if __name__ == '__main__':
    main()
