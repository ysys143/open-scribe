"""Local speaker separation on its own: for the local engines and for any engine that returns word times.

A hosted engine uses it like this:

    check_diarization(options)                  # before anything is uploaded; raises with the setup command
    ... transcribe, and save the paid response ...
    found = add_speakers(audio, words, options)  # words: [{'text', 'start', 'end'}], seconds
    data = {'text': text, 'words': found['words'], 'overlaps': found['overlaps'],
            'speaker_limit_reached': found['speaker_limit_reached'], ...}

and passes `data` to adapters.assemble, which writes the speakers and the [겹침] markers.
Call it once on the whole recording: speaker ids are only stable within one call.
The diarizer's result is saved per audio and setting, so a rerun costs nothing.

options is the ASR options dictionary; the settings are under provider_options.local.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from src.core.config.document import load_settings
from src.core.speech.checkpoint import file_sha, write_json
from src.core.speech.local import guard, runtime
from src.core.speech.local.engines import (DIARIZATION_REVISION, NEMOTRON_CHECKPOINT, NEMOTRON_REVISION,
                                           check_local_settings)
from src.core.speech.local.merge import assign_speakers
from src.core.speech.overlap import overlap_intervals

# Measured choices; see docs/local-engines.md. stages.asr.options.provider_options.local overrides them.
DEFAULTS = {'diarizer': 'community-1', 'overlap_min_seconds': 2.0, 'overlap_merge_gap': 0.5,
            # Used by community-1 only. See docs/local-engines.md for why it is the default.
            'device': 'mps', 'segmentation_step': 0.2, 'segmentation_batch_size': 8, 'embedding_batch_size': 8}
SPEAKER_HINTS = ('num_speakers', 'min_speakers', 'max_speakers')
# Diarizer name: (runtime that `local setup` prepares, worker file, revision, settings that reach the worker).
DIARIZERS = {
    'nemotron-3': (runtime.NEMOTRON, 'nemotron.py', NEMOTRON_REVISION, ()),
    'community-1': (runtime.DIARIZE, 'pyannote.py', DIARIZATION_REVISION,
                    ('device', 'segmentation_step', 'segmentation_batch_size', 'embedding_batch_size')
                    + SPEAKER_HINTS),
}


def diarization_options(options):
    chosen = dict(((options or {}).get('provider_options') or {}).get('local') or {})
    check_local_settings(chosen)
    result = {**DEFAULTS, **chosen}
    if result['diarizer'] == 'nemotron-3' and any(chosen.get(hint) for hint in SPEAKER_HINTS):
        raise ValueError('nemotron-3 takes no speaker-count hint; use the community-1 diarizer for that')
    return result


def check_diarization(options=None):
    """Raise before any work, naming the command that installs what is missing. Reads one small file."""
    chosen = diarization_options(options)
    if not shutil.which('ffmpeg'):
        raise runtime.LocalRuntimeError('ffmpeg is required for local diarization')
    try:
        runtime.ready(DIARIZERS[chosen['diarizer']][0])
    except runtime.LocalRuntimeError as error:
        if chosen['diarizer'] != DEFAULTS['diarizer']:
            raise
        # Both ways out: nothing switches to the other diarizer on its own.
        raise runtime.LocalRuntimeError(
            f'{error} (community-1, the default, is gated on Hugging Face), or set '
            'stages.asr.options.provider_options.local.diarizer to nemotron-3 '
            f'({runtime.setup_command(runtime.NEMOTRON)}; at most 8 speakers)') from None
    return chosen


def decode_audio(source, target):
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', str(source), '-vn', '-ar', '16000', '-ac', '1',
                    '-c:a', 'pcm_s16le', str(target)], check=True, capture_output=True)


def _chosen_by_user(options):
    return ((options or {}).get('provider_options') or {}).get('local') or {}


def cache_settings(chosen, options, diarizer):
    """The settings that decide the result. A batch size picked for the free memory is not one of them."""
    keys = DIARIZERS[diarizer][3]
    return {key: chosen[key] for key in keys
            if key in chosen and (key not in guard.BATCH_KEYS or key in _chosen_by_user(options))}


def _worker_result(audio, chosen, options):
    name, script, _, keys = DIARIZERS[chosen['diarizer']]
    record = runtime.ready(name)
    request = {key: chosen[key] for key in keys if key in chosen}
    if chosen['diarizer'] == 'nemotron-3':
        request.update(checkpoint=NEMOTRON_CHECKPOINT, revision=NEMOTRON_REVISION)
    else:
        request['model'] = record['model']
        request['fixed_batches'] = [key for key in guard.BATCH_KEYS if key in _chosen_by_user(options)]
    with tempfile.TemporaryDirectory(prefix='scribe-diarize-') as temporary:
        decoded = Path(temporary) / 'audio.wav'
        decode_audio(Path(audio), decoded)
        return runtime.run_worker(name, runtime.command(name, script), {**request, 'audio': str(decoded)},
                                  timeout=runtime.worker_limit(options or {}, decoded))


def check_result(result):
    """A diarizer result that can be used, or the failure of the local step."""
    def turns(value):
        return isinstance(value, list) and all(
            isinstance(turn, dict) and 'speaker' in turn
            and all(isinstance(turn.get(key), (int, float)) for key in ('start', 'end')) for turn in value)
    if not (isinstance(result, dict) and turns(result.get('turns')) and turns(result.get('overlapping_turns') or [])):
        raise runtime.LocalRuntimeError('The diarizer returned no readable speaker turns')
    return result


def diarize(audio, options=None, cache_dir=None, refresh=False):
    """The diarizer's turns for a whole recording, saved under cache_dir for the next run."""
    chosen = check_diarization(options)
    if chosen['diarizer'] == 'nemotron-3':
        print('[WARN] nemotron-3 separates at most 8 speakers and merges any others into these; choose it only for '
              'recordings known to have few.', flush=True)
    name, _, revision, _ = DIARIZERS[chosen['diarizer']]
    identity = {'audio_sha256': file_sha(audio), 'diarizer': chosen['diarizer'], 'revision': revision,
                'settings': cache_settings(chosen, options, chosen['diarizer']),
                'runtime': runtime.result_fingerprint(name)}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    folder = Path(cache_dir) if cache_dir else Path(load_settings()['paths']['transcript']) / '.diarization-cache'
    saved = folder / (key + '.json')
    if saved.is_file() and not refresh:
        try:
            return check_result(json.loads(saved.read_text(encoding='utf-8')))
        except (ValueError, runtime.LocalRuntimeError):
            pass  # made again below
    result = check_result(_worker_result(audio, chosen, options))
    write_json(saved, result)
    return result


def add_speakers(audio, words, options=None, cache_dir=None, refresh=False):
    """{'words', 'overlaps', 'speaker_turns', 'speaker_limit_reached'} for words with start/end seconds.

    Every word gets one speaker_id (None only when the diarizer heard nobody). overlaps are the intervals with
    two or more speakers, taken from the view that keeps simultaneous speech.
    """
    chosen = diarization_options(options)
    result = diarize(audio, options, cache_dir, refresh)
    spoken = [{**{key: value for key, value in word.items() if key != 'speaker'}, 'speaker_id': word['speaker']}
              for word in assign_speakers(words, result['turns'])]
    full = 'channels' in result and result.get('channels_used', 0) >= result['channels']
    if full:
        print(f'[WARN] {chosen["diarizer"]} used all {result["channels"]} speaker channels. Speakers beyond that are '
              'merged into these; use the community-1 diarizer for this recording.', flush=True)
    return {'words': spoken, 'speaker_turns': result['turns'], 'speaker_limit_reached': full,
            'overlaps': overlap_intervals(result.get('overlapping_turns') or [], chosen['overlap_min_seconds'],
                                          chosen['overlap_merge_gap'])}
