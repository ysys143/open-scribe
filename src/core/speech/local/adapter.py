"""Run an on-device engine and, on request, the local diarizer over the same audio."""
from pathlib import Path
import subprocess
import tempfile

from src.core.speech.adapters import SpeechAdapter
from src.core.speech.local import runtime
from src.core.speech.local.engines import DIARIZATION_REVISION, ENGINES, check_language
from src.core.speech.local.merge import assign_speakers, spaced_words

# Measured choices; see docs/local-engines.md. stages.asr.options.provider_options.local overrides them.
DIARIZATION_DEFAULTS = {'device': 'mps', 'segmentation_step': 0.1, 'segmentation_batch_size': 32,
                        'embedding_batch_size': 32}
SPEAKER_HINTS = ('num_speakers', 'min_speakers', 'max_speakers')


def diarization_options(options):
    chosen = dict((options.get('provider_options') or {}).get('local') or {})
    unknown = set(chosen) - set(DIARIZATION_DEFAULTS) - set(SPEAKER_HINTS)
    if unknown:
        raise ValueError('unknown provider_options.local setting: ' + ', '.join(sorted(unknown)))
    return {**DIARIZATION_DEFAULTS, **chosen}


def decode_audio(source, target):
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', str(source), '-vn', '-ar', '16000', '-ac', '1',
                    '-c:a', 'pcm_s16le', str(target)], check=True, capture_output=True)


class LocalAdapter(SpeechAdapter):
    def preflight(self, model, options, diarize):
        """Fail before any work: unsupported language, unknown setting, missing runtime."""
        engine = ENGINES[model]
        language = check_language(engine, options.get('language'))
        record = runtime.ready(engine.name)
        diarizer = None
        if diarize:
            diarizer = diarization_options(options)
            try:
                diarizer['model'] = runtime.ready(runtime.DIARIZE)['model']
            except runtime.LocalRuntimeError as error:
                raise runtime.LocalRuntimeError(
                    f'{error} (or set stages.asr.options.diarize to false)') from None
        return engine, language, record, diarizer

    def identity(self, model, options, diarize):
        """What, besides the audio, decides a result; part of the cache key."""
        engine = ENGINES[model]
        value = {'checkpoint': engine.checkpoint, 'revision': engine.revision,
                 'runtime': runtime.fingerprint(engine.name)}
        if diarize:
            value['diarization'] = {**diarization_options(options), 'revision': DIARIZATION_REVISION}
        return value

    def request(self, path, model, options, diarize):
        engine, language, record, diarizer = self.preflight(model, options, diarize)
        with tempfile.TemporaryDirectory(prefix='scribe-local-audio-') as temporary:
            audio = Path(temporary) / 'audio.wav'
            decode_audio(Path(path), audio)
            print(f'[{model}] transcribing on this machine', flush=True)
            data = runtime.run_worker(
                engine.name, self.worker_command(engine, record),
                {'audio': str(audio), 'language': language, 'checkpoint': engine.checkpoint,
                 'revision': engine.revision, 'setup': record})
            words = data.get('words') or []
            if data.get('text', '').strip() and not words:
                raise runtime.LocalRuntimeError(f'{model} returned text without word times')
            text, words = spaced_words(data.get('text', ''), words)
            turns = []
            if diarize and words:
                print(f'[{model}] separating speakers', flush=True)
                turns = runtime.run_worker(
                    runtime.DIARIZE, runtime.command(runtime.DIARIZE, 'diarize.py'),
                    {'audio': str(audio), **diarizer})['turns']
                words = assign_speakers(words, turns)
        return {'text': text, 'words': words, 'verbatim_spacing': True, 'language': data.get('language') or language,
                'speaker_turns': turns}

    def worker_command(self, engine, record):
        if engine.runtime == 'apple':
            return [record['binary'], 'transcribe']
        return runtime.command(engine.name, engine.worker)
