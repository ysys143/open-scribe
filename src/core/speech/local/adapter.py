"""Run an on-device engine and, on request, the local diarizer over the same audio."""
from pathlib import Path
import tempfile

from src.core.speech.adapters import SpeechAdapter
from src.core.speech.local import chunks, diarization, runtime
from src.core.speech.local.engines import ENGINES, check_language
from src.core.speech.local.merge import assign_speakers, spaced_words


SEGMENT_CODES = {'not_transcribed': 'untranscribed_segment'}


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f'{minutes:02d}:{seconds:02d}'


def warning_text(model, issue):
    if issue['code'] == 'untranscribed_segment':
        where = f'{_clock(issue["start"])}-{_clock(issue["end"])}'
        return (f'{where} could not be transcribed; the gap is marked in the transcript. '
                '--force transcribes the recording again.')
    if issue['code'] == 'untimed_text':
        return (f'{issue["pieces"]} pieces of the transcript had no word time; they take the time and speaker of the '
                'word before them.')
    reason = ('more than one language was heard' if issue['code'] == 'language_mixed'
              else 'the language could not be told with confidence')
    return f'{model}: {reason}; check the transcript, or pass --language to fix one language.'


class LocalAdapter(SpeechAdapter):
    def normalize(self, data):
        """The recogniser's result, with the separately saved speakers put on its words."""
        local = data.get('local_speakers') if isinstance(data, dict) else None
        if local:
            # A marked gap has no speaker.
            gaps = {(segment['start'], segment['end']) for segment in data.get('failed_segments') or []}
            words = [{**word, 'speaker_id': '?' if (word['start'], word['end']) in gaps else spoken['speaker']}
                     for word, spoken in zip(data['words'], assign_speakers(data['words'], local['turns']))]
            data = {**data, 'words': words, 'speaker_turns': local['turns'], 'overlaps': local['overlaps']}
            if local['speaker_limit_reached']:
                data['speaker_limit_reached'] = True
        return super().normalize(data)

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

    def identity(self, model, options):
        """What, besides the audio and language, decides the recognised words; part of the cache key."""
        engine = ENGINES[model]
        value = {'checkpoint': engine.checkpoint, 'revision': engine.revision,
                 'runtime': runtime.result_fingerprint(engine.name)}
        if engine.runtime == 'whisper':
            value['chunk_seconds'] = [chunks.MIN_SECONDS, chunks.MAX_SECONDS]
        elif engine.worker == 'cohere.py':
            value['chunk_seconds'] = [chunks.PIECE_MIN_SECONDS, chunks.PIECE_MAX_SECONDS, chunks.SMALLEST_SECONDS]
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
        failed = data.get('failed_segments') or []
        doubts += [{'code': SEGMENT_CODES[segment['kind']], 'start': segment['start'], 'end': segment['end']}
                   for segment in failed]
        return {'text': text, 'words': words, 'verbatim_spacing': True,
                'language': data.get('language') or language, 'speaker_turns': [], 'warnings': doubts,
                'failed_segments': failed}

    def worker_request(self, engine, record, audio, language):
        request = {'audio': str(audio), 'language': language, 'checkpoint': engine.checkpoint,
                   'revision': engine.revision, 'setup': record}
        if engine.runtime == 'whisper':
            request['chunks'] = chunks.quiet_chunks(audio)
        elif engine.worker == 'cohere.py':
            pieces = chunks.quiet_chunks(audio, chunks.PIECE_MIN_SECONDS, chunks.PIECE_MAX_SECONDS)
            request.update(chunks=chunks.join_tail(pieces, chunks.SHORTEST_TAIL_SECONDS),
                           smallest=chunks.SMALLEST_SECONDS)
        return request

    def worker_command(self, engine, record):
        if engine.runtime == 'apple':
            return [record['binary'], 'transcribe']
        return runtime.command(engine.name, engine.worker)
