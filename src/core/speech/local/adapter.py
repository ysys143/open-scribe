"""Run an on-device engine and, on request, the local diarizer over the same audio."""
from pathlib import Path
import tempfile

from src.core.speech.adapters import SpeechAdapter
from src.core.speech.local import chunks, diarization, runtime
from src.core.speech.local.engines import ENGINES, check_language
from src.core.speech.local.merge import spaced_words


def warning_text(model, issue):
    if issue['code'] == 'untimed_text':
        return (f'{issue["pieces"]} pieces of the transcript had no word time; they take the time and speaker of the '
                'word before them.')
    reason = ('more than one language was heard' if issue['code'] == 'language_mixed'
              else 'the language could not be told with confidence')
    return f'{model}: {reason}; check the transcript, or pass --language to fix one language.'


class LocalAdapter(SpeechAdapter):
    refresh = False  # --force: separate speakers again, too

    def issues(self, raw):
        return list(raw.get('warnings') or [])

    def preflight(self, model, options, diarize):
        """Fail before any work: unsupported language, unknown setting, missing runtime."""
        engine = ENGINES[model]
        language = check_language(engine, options.get('language'))
        record = runtime.ready(engine.name)
        if diarize:
            try:
                diarization.check_diarization(options)
            except runtime.LocalRuntimeError as error:
                raise runtime.LocalRuntimeError(
                    f'{error} (or set stages.asr.options.diarize to false)') from None
        return engine, language, record

    def identity(self, model, options, diarize):
        """What, besides the audio, decides a result; part of the cache key."""
        engine = ENGINES[model]
        value = {'checkpoint': engine.checkpoint, 'revision': engine.revision,
                 'runtime': runtime.result_fingerprint(engine.name)}
        if engine.runtime == 'whisper':
            value['chunk_seconds'] = [chunks.MIN_SECONDS, chunks.MAX_SECONDS]
        if diarize:
            value['diarization'] = diarization.result_identity(diarization.diarization_options(options))
        return value

    def request(self, path, model, options, diarize):
        engine, language, record = self.preflight(model, options, diarize)
        with tempfile.TemporaryDirectory(prefix='scribe-local-audio-') as temporary:
            audio = Path(temporary) / 'audio.wav'
            diarization.decode_audio(Path(path), audio)
            print(f'[{model}] transcribing on this machine', flush=True)
            data = runtime.run_worker(engine.name, self.worker_command(engine, record),
                                      self.worker_request(engine, record, audio, language),
                                      timeout=runtime.worker_limit(options, audio))
        words = data.get('words') or []
        if data.get('text', '').strip() and not words:
            raise runtime.LocalRuntimeError(f'{model} returned text without word times')
        text, words = spaced_words(data.get('text', ''), words)
        untimed = sum(1 for unit in words if unit.pop('untimed', False))
        doubts = []
        doubt = data.get('language_warning')
        if doubt:
            doubts.append({'code': 'language_mixed' if doubt == 'mixed' else 'language_uncertain'})
        if untimed:
            doubts.append({'code': 'untimed_text', 'pieces': untimed})
        result = {'text': text, 'words': words, 'verbatim_spacing': True,
                  'language': data.get('language') or language, 'speaker_turns': [], 'warnings': doubts}
        if diarize and words:
            print(f'[{model}] separating speakers', flush=True)
            found = diarization.add_speakers(path, words, options, refresh=self.refresh)
            result.update(words=found['words'], speaker_turns=found['speaker_turns'], overlaps=found['overlaps'])
            if found['speaker_limit_reached']:
                result['speaker_limit_reached'] = True
        return result

    def worker_request(self, engine, record, audio, language):
        request = {'audio': str(audio), 'language': language, 'checkpoint': engine.checkpoint,
                   'revision': engine.revision, 'setup': record}
        if engine.runtime == 'whisper':
            request['chunks'] = chunks.quiet_chunks(audio)
        return request

    def worker_command(self, engine, record):
        if engine.runtime == 'apple':
            return [record['binary'], 'transcribe']
        return runtime.command(engine.name, engine.worker)
