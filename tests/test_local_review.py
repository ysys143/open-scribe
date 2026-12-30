"""Defects found in review of the local engines; each test failed before its fix."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch
import wave

from src.core.config.document import validate
from src.core.speech import overlap
from src.core.speech.adapters import SpeechAdapter, assemble, single_request
from src.core.speech.local import adapter as local_adapter, chunks, diarization, runtime
from src.core.speech.local.engines import ENGINES, TINYASR_SHA256, TINYASR_PACKS, check_language
from src.core.speech.local.merge import assign_speakers, spaced_words

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / 'src/core/speech/local'
WHISPER = 'local/whisper-large-v3-turbo'


def word(text, start, end):
    return {'word': text, 'start': start, 'end': end}


def turn(speaker, start, end):
    return {'speaker': speaker, 'start': start, 'end': end}


def write_wav(path, seconds):
    with wave.open(str(path), 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\x10\x00' * int(16000 * seconds))


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


def run_script(script, request, modules):
    """Run a worker file in this process with its third-party modules replaced."""
    path = Path(request['output']).with_name('request.json')
    path.write_text(json.dumps(request))
    with patch.dict(sys.modules, modules), patch.object(sys, 'argv', [str(script), str(path)]), \
         contextlib.redirect_stdout(io.StringIO()) as said:
        runpy.run_path(str(script), run_name='__main__')
    return json.loads(Path(request['output']).read_text(encoding='utf-8')), said.getvalue()


class WhisperLanguageTests(Folder):
    """One language per piece; a short piece that cannot be told follows the recording."""

    def run_worker(self, detections, language=None):
        write_wav(self.root / 'a.wav', 1)
        heard = []
        numpy = MagicMock()
        numpy.abs.return_value.max.return_value = 1.0
        whisper = MagicMock()

        def transcribe(piece, **options):
            heard.append(options['language'])
            return {'text': f' w{len(heard)}', 'language': options['language'],
                    'segments': [{'words': [{'word': f' w{len(heard)}', 'start': 0.5, 'end': 1.0}]}]}
        whisper.transcribe.side_effect = transcribe
        model = whisper.transcribe_module.ModelHolder.get_model.return_value
        model.detect_language.side_effect = [(None, probabilities) for probabilities in detections]
        modules = {'numpy': numpy, 'mlx': MagicMock(), 'mlx.core': MagicMock(), 'mlx_whisper': whisper,
                   'mlx_whisper.transcribe': whisper.transcribe_module, 'mlx_whisper.audio': MagicMock(),
                   'huggingface_hub': MagicMock()}
        request = {'audio': str(self.root / 'a.wav'), 'language': language, 'checkpoint': 'c', 'revision': 'r',
                   'chunks': [[10 * i, 10 * i + 10] for i in range(len(detections) or 2)],
                   'output': str(self.root / 'out.json')}
        data, said = run_script(LOCAL / 'workers/whisper.py', request, modules)
        return data, heard, said

    def test_a_first_piece_in_another_language_does_not_decide_the_rest(self):
        data, heard, said = self.run_worker([{'en': 0.99}, {'ko': 0.98}, {'ko': 0.97}, {'ko': 0.99}])
        self.assertEqual(heard, ['en', 'ko', 'ko', 'ko'])
        self.assertEqual(data['language'], 'ko')
        self.assertEqual(data['language_warning'], 'mixed')

    def test_an_unsure_piece_follows_the_recording_and_an_unsure_recording_is_reported(self):
        data, heard, _ = self.run_worker([{'ko': 0.95}, {'ja': 0.4, 'ko': 0.3}, {'ko': 0.9}])
        self.assertEqual(heard, ['ko', 'ko', 'ko'])
        self.assertIsNone(data['language_warning'])
        data, _, _ = self.run_worker([{'ja': 0.4}, {'ko': 0.45}])
        self.assertEqual(data['language_warning'], 'uncertain')

    def test_a_given_language_is_used_without_detection(self):
        data, heard, _ = self.run_worker([], language='ko')
        self.assertEqual(heard, ['ko', 'ko'])
        self.assertIsNone(data['language_warning'])

    def test_word_times_are_offset_by_their_piece(self):
        data, _, _ = self.run_worker([{'ko': 0.99}, {'ko': 0.99}])
        self.assertEqual([(w['start'], w['end']) for w in data['words']], [(0.5, 1.0), (10.5, 11.0)])


class HostedOptionsTests(Folder):
    OPTIONS = {'provider_options': {'local': {'diarizer': 'community-1'}}, 'language': 'ko'}
    PLAIN = {'provider_options': None, 'language': 'ko'}

    def identity(self, model, provider, options, adapter_name):
        source = self.root / 'input.m4a'
        source.write_bytes(b'fixture')
        config = type('Config', (), {'TRANSCRIPT_PATH': self.root / 'out'})
        seen = []

        def request(path, model, options, diarize):
            seen.append(options)
            return {'text': 'x', 'words': [{'text': 'x', 'start': 0, 'end': 1, 'speaker_id': '1'}]}
        adapter = MagicMock()
        adapter.normalize = SpeechAdapter().normalize
        adapter.request = request
        with patch(adapter_name, return_value=adapter), patch('src.core.speech.audio.get_audio_duration',
                                                              return_value=2), \
             contextlib.redirect_stdout(io.StringIO()):
            result = single_request(config, source, model, options, provider, True, False, refresh=True)
        return result.asr_cache, seen[0]

    def test_soniox_keeps_its_cache_and_never_sees_local_settings(self):
        name = 'src.core.speech.soniox.SonioxAdapter'
        plain = self.identity('soniox/stt-async-v6', 'soniox', dict(self.PLAIN), name)
        with_local = self.identity('soniox/stt-async-v6', 'soniox', dict(self.OPTIONS), name)
        self.assertEqual(with_local[0], plain[0])
        self.assertIsNone(with_local[1]['provider_options'])

    def test_elevenlabs_route_through_openrouter_gets_no_local_settings(self):
        name = 'src.core.speech.adapters.OpenRouterSTTAdapter'
        plain = self.identity('elevenlabs/scribe-v2', 'openrouter', dict(self.PLAIN), name)
        mixed = {'provider_options': {'local': {}, 'elevenlabs': {'no_verbatim': True}}, 'language': 'ko'}
        with_local = self.identity('elevenlabs/scribe-v2', 'openrouter', dict(self.OPTIONS), name)
        self.assertEqual(with_local[0], plain[0])
        sent = self.identity('elevenlabs/scribe-v2', 'openrouter', mixed, name)[1]
        self.assertEqual(sent['provider_options'], {'elevenlabs': {'no_verbatim': True}})

    def test_the_chunked_hosted_path_strips_them_too(self):
        from src.core.speech.transcribers import modern
        source = self.root / 'input.wav'
        write_wav(source, 1)
        config = type('Config', (), {'TRANSCRIPT_PATH': self.root / 'out'})
        bodies, caches = [], []
        for provider_options in (None, {'local': {'diarizer': 'community-1'}}):
            settings = {'options': {'provider_options': provider_options}, 'provider': 'openrouter'}
            posted = lambda provider, endpoint, **body: bodies.append(body) or {'text': 'hello'}
            with patch.object(modern, 'stage', return_value=settings), patch.object(modern, 'post', posted), \
                 patch.object(modern, 'get_audio_duration', return_value=1), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = modern.ModernTranscriber(config, 'openai/whisper-large-v3').transcribe(
                    str(source), refresh=True)
            caches.append(result.asr_cache)
        self.assertEqual(caches[0], caches[1])
        # Without provider options the request stays the plain multipart upload.
        self.assertNotIn('json_body', bodies[1])


class WorkerProcessTests(Folder):
    def setUp(self):
        super().setUp()
        environment = patch.dict(os.environ, {'OPEN_SCRIBE_LOCAL_HOME': str(self.root)})
        environment.start()
        self.addCleanup(environment.stop)

    def script(self, text):
        path = self.root / 'worker.py'
        path.write_text(text)
        return [sys.executable, str(path)]

    def test_a_worker_past_its_limit_is_stopped(self):
        started = time.monotonic()
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'request_timeout_seconds'):
            runtime.run_worker('tinyasr', self.script('import time\ntime.sleep(20)\n'), {}, timeout=1)
        self.assertLess(time.monotonic() - started, 10)

    def test_the_limit_grows_with_the_recording(self):
        write_wav(self.root / 'a.wav', 3)
        self.assertEqual(runtime.worker_limit({'request_timeout_seconds': 100}, self.root / 'a.wav'), 106)
        self.assertEqual(runtime.worker_limit({}, self.root / 'a.wav'), 1806)

    def test_terminating_the_parent_stops_the_worker(self):
        pid_file = self.root / 'pid'
        sleeper = self.script(f'import os,time\nopen({str(pid_file)!r},"w").write(str(os.getpid()))\ntime.sleep(40)\n')
        parent = subprocess.Popen([sys.executable, '-B', '-c',
                                   'import sys; sys.path.insert(0, sys.argv[1])\n'
                                   'from src.core.speech.local import runtime\n'
                                   f'runtime.run_worker("tinyasr", {sleeper!r}, {{}})\n', str(ROOT)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(parent.kill)
        for _ in range(200):
            if pid_file.is_file() and pid_file.read_text():
                break
            time.sleep(0.1)
        child = int(pid_file.read_text())
        parent.send_signal(signal.SIGTERM)
        parent.wait(timeout=10)
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(child, signal.SIGKILL)
        self.fail('the worker outlived its parent')

    def test_a_nonzero_exit_fails_even_with_a_result_file(self):
        argv = self.script('import json,sys\nr=json.load(open(sys.argv[1]))\n'
                           'json.dump({},open(r["output"],"w"))\nsys.exit(3)\n')
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'exit 3'):
            runtime.run_worker('tinyasr', argv, {})

    def test_a_clean_exit_without_a_result_fails(self):
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'exit 0'):
            runtime.run_worker('tinyasr', self.script('pass\n'), {})

    def test_workers_run_isolated_and_offline(self):
        self.assertEqual(runtime.command('diarize', 'nemotron.py')[1], '-I')
        env = runtime.worker_environment()
        self.assertEqual((env['HF_HUB_OFFLINE'], env['TRANSFORMERS_OFFLINE']), ('1', '1'))

    def test_setup_records_the_engine_it_installed(self):
        with patch.object(runtime, '_python_environment', return_value='py'), \
             patch.object(runtime, '_snapshot'), contextlib.redirect_stdout(io.StringIO()):
            runtime.setup('cohere-transcribe-2')
        self.assertIn('fingerprint', runtime.ready('cohere-transcribe-2'))

    def test_local_setup_runs_the_setup(self):
        from src.core.speech.local.cli import main
        with patch.object(runtime, 'setup') as setup:
            self.assertEqual(main(['setup', 'tinyasr', '--language', 'KO']), 0)
        setup.assert_called_once_with('tinyasr', ['ko'], None)


class LayoutTests(unittest.TestCase):
    def render(self, words, overlaps):
        data = {'text': ''.join(w['text'] for w in words), 'words': words, 'verbatim_spacing': True,
                'overlaps': [{'start': s, 'end': e, 'speakers': ['A', 'B']} for s, e in overlaps]}
        return str(assemble([(0, data)], WHISPER, SpeechAdapter(), True, True))

    def spoken(self, *items):
        return [{'text': text, 'start': s, 'end': e, 'speaker_id': 'A'} for text, s, e in items]

    def test_a_wordless_overlap_inside_a_paragraph_stays_in_order(self):
        self.assertEqual(self.render(self.spoken(('앞말', 0, 1), (' 뒷말', 12, 13)), [(5, 7)]),
                         '[00:00] chunk0/A: 앞말 [겹침] 뒷말')

    def test_two_markers_never_stack_on_one_word(self):
        self.assertEqual(self.render(self.spoken(('하나', 0, 4), (' 둘', 4, 5)), [(1, 2), (3, 3.5)]),
                         '[00:00] chunk0/A: [겹침] 하나 둘')

    def test_a_distant_word_before_does_not_pull_the_marker_to_its_line(self):
        words = self.spoken(('앞말.', 0, 1), (' 뒷말.', 70, 71))
        self.assertEqual(self.render(words, [(30, 32)]), '[00:00] chunk0/A: 앞말.\n[00:30] [겹침]\n[01:10] 뒷말.')

    def test_overlaps_of_a_later_chunk_are_saved_at_their_time_in_the_recording(self):
        words = self.spoken(('말', 0, 1))
        data = {'text': '말', 'words': words, 'overlaps': [{'start': 0, 'end': 1, 'speakers': ['A', 'B']}]}
        result = assemble([(1, data)], WHISPER, SpeechAdapter(), True, True)
        self.assertEqual(result.speaker_context['overlaps'][0]['start'], 30)


class SpacedWordsTests(unittest.TestCase):
    def assert_kept(self, text, words):
        rebuilt, units = spaced_words(text, words)
        self.assertEqual(''.join(rebuilt.split()), ''.join(text.split()))
        self.assertEqual(''.join(u['text'] for u in units), rebuilt)
        return units

    def test_text_after_the_last_word_is_kept(self):
        units = self.assert_kept('a b c d e f', [word('a', 0, 1), word('b', 1, 2)])
        self.assertEqual([u['text'] for u in units], ['a', ' b', ' c', ' d', ' e', ' f'])
        self.assertEqual((units[-1]['start'], units[-1]['end']), (2, 2))

    def test_text_between_words_and_without_any_word_is_kept(self):
        units = self.assert_kept('one two three', [word('one', 0, 1), word('three', 4, 5)])
        self.assertEqual([u['text'] for u in units], ['one', ' two', ' three'])
        self.assert_kept('completely other', [word('hello', 0, 1)])

    def test_punctuation_the_words_lack_stays_on_its_word(self):
        units = self.assert_kept('"Yes," she said.', [word('Yes', 0, 1), word('she', 1, 2), word('said', 2, 3)])
        self.assertEqual(len(units), 3)


class AssignTests(unittest.TestCase):
    def test_a_long_turn_far_behind_still_counts(self):
        turns = [turn('A', 0, 100), turn('B', 1, 2)]
        self.assertEqual(assign_speakers([word('x', 90, 91)], turns)[0]['speaker'], 'A')

    def test_short_turns_that_ended_long_ago_are_skipped_without_losing_the_nearest(self):
        turns = [turn('A', 0, 1), turn('B', 2, 3), turn('C', 100, 101)]
        self.assertEqual(assign_speakers([word('x', 60, 61)], turns)[0]['speaker'], 'C')
        self.assertEqual(assign_speakers([word('x', 4, 5), word('y', 100, 101)], turns)[1]['speaker'], 'C')


class SettingTypeTests(unittest.TestCase):
    BAD = ({'overlap_min_seconds': '0.5'}, {'overlap_merge_gap': -1}, {'segmentation_step': 0},
           {'segmentation_batch_size': 1.5}, {'num_speakers': '2'}, {'device': 'gpu'},
           {'diarizer': 3}, {'overlap_min_seconds': True}, {'min_speakers': 3, 'max_speakers': 2})

    def test_wrong_values_are_refused_before_any_work(self):
        for local in self.BAD:
            settings = {'stages': {'asr': {'options': {'provider_options': {'local': local}}}}}
            with self.assertRaises(ValueError, msg=local):
                validate(settings, Path('/nonexistent/settings.json'))
            with self.assertRaises(ValueError, msg=local):
                diarization.diarization_options({'provider_options': {'local': {'diarizer': 'community-1', **local}}})

    def test_settings_accept_the_local_provider(self):
        validate({'stages': {'asr': {'provider': 'local'}}}, Path('/nonexistent/settings.json'))


class ModelCopyTests(Folder):
    def setUp(self):
        super().setUp()
        for patcher in (patch.dict(os.environ, {'OPEN_SCRIBE_LOCAL_HOME': str(self.root / 'home')}),
                        patch.object(runtime, '_python_environment', return_value='py')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def install(self, text):
        source = self.root / text
        source.mkdir(exist_ok=True)
        (source / 'config.yaml').write_text(text)
        with contextlib.redirect_stdout(io.StringIO()):
            runtime.setup(runtime.PYANNOTE, source_directory=str(source))
        return runtime.ready(runtime.PYANNOTE)

    def test_another_model_is_another_fingerprint(self):
        first = self.install('A')['fingerprint']
        self.assertNotEqual(self.install('B')['fingerprint'], first)

    def test_a_failed_copy_leaves_the_previous_model_usable(self):
        self.install('A')

        def partial(source, target, **options):
            Path(target).mkdir(parents=True)
            raise OSError('disk full')
        with patch.object(runtime.shutil, 'copytree', partial), self.assertRaises(OSError):
            self.install('B')
        model = Path(runtime.ready(runtime.PYANNOTE)['model'])
        self.assertEqual((model / 'config.yaml').read_text(), 'A')


class TinyasrWorkerTests(Folder):
    def test_audio_is_read_and_pushed_in_blocks(self):
        import ctypes
        write_wav(self.root / 'a.wav', 35)
        models = self.root / 'models'
        models.mkdir()
        for name in ('ko.tzf', 'silero_vad.onnx'):
            (models / name).write_bytes(b'x')
        library = MagicMock()
        pushed, reads = [], []
        library.tinyasr_load_file.return_value = 1
        library.tinyasr_file_new.return_value = 1
        library.tinyasr_file_next.return_value = None
        library.tinyasr_file_push.side_effect = lambda handle, samples, count: pushed.append((count, samples[0]))
        real = wave.Wave_read.readframes

        def readframes(reader, count):
            reads.append(min(count, reader.getnframes()))
            return real(reader, count)
        request = {'audio': str(self.root / 'a.wav'), 'language': 'ko', 'output': str(self.root / 'out.json'),
                   'setup': {'library': 'lib', 'models': str(models)}}
        with patch.object(ctypes, 'CDLL', return_value=library), patch.object(wave.Wave_read, 'readframes',
                                                                              readframes):
            run_script(LOCAL / 'workers/tinyasr.py', request, {})
        self.assertLessEqual(max(reads), 160000)
        self.assertEqual(sum(count for count, _ in pushed), 35 * 16000)
        self.assertAlmostEqual(pushed[0][1], 16 / 32768)


class TinyasrLanguageTests(Folder):
    def test_windows_across_the_recording_decide_and_disagreement_is_reported(self):
        import ctypes
        write_wav(self.root / 'a.wav', 200)
        models = self.root / 'models'
        models.mkdir()
        for name in ('ko.tzf', 'en-es-it-pt.tzf', 'silero_vad.onnx', 'tinylid.bin'):
            (models / name).write_bytes(b'x')
        heard = iter([(b'en', 0.6), (b'ko', 0.9), (b'ko', 0.9)])
        library = MagicMock()
        library.tinyasr_load_file.return_value = 1
        library.tinyasr_file_new.return_value = 1
        library.tinyasr_file_next.return_value = None

        def detect(lid, samples, count, allowed, found, size, probability):
            code, value = next(heard)
            found.value = code
            probability._obj.value = value
            return 1
        library.tinylid_detect.side_effect = detect
        request = {'audio': str(self.root / 'a.wav'), 'language': None, 'output': str(self.root / 'out.json'),
                   'setup': {'library': 'lib', 'models': str(models)}}
        with patch.object(ctypes, 'CDLL', return_value=library):
            data, _ = run_script(LOCAL / 'workers/tinyasr.py', request, {})
        self.assertEqual((data['language'], data['language_warning']), ('ko', 'mixed'))


class DiarizerWorkerTests(Folder):
    def test_nemotron_keeps_both_timelines_apart(self):
        rows = [[0.9, 0.6] + [0.0] * 6] * 100 + [[0.0, 0.9] + [0.0] * 6] * 100
        numpy = MagicMock()
        numpy.array.return_value.tolist.return_value = rows
        modules = {'numpy': numpy, 'mlx': MagicMock(), 'mlx.core': MagicMock(), 'mlx_audio': MagicMock(),
                   'mlx_audio.vad': MagicMock(), 'huggingface_hub': MagicMock()}
        data, _ = run_script(LOCAL / 'workers/nemotron.py',
                             {'audio': 'a', 'checkpoint': 'c', 'revision': 'r',
                              'output': str(self.root / 'out.json')}, modules)
        self.assertEqual([(t['speaker'], t['start'], t['end']) for t in data['turns']],
                         [('SPEAKER_00', 0.0, 1.0), ('SPEAKER_01', 1.0, 2.0)])
        self.assertEqual([(t['speaker'], t['start'], t['end']) for t in data['overlapping_turns']],
                         [('SPEAKER_00', 0.0, 1.0), ('SPEAKER_01', 0.0, 2.0)])
        self.assertEqual((data['channels'], data['channels_used']), (8, 2))

    def test_pyannote_keeps_both_timelines_apart(self):
        def annotation(*turns):
            found = MagicMock()
            found.itertracks.return_value = [(MagicMock(start=s, end=e), None, label) for label, s, e in turns]
            return found
        output = MagicMock(exclusive_speaker_diarization=annotation(('A', 0, 1)),
                           speaker_diarization=annotation(('A', 0, 2)))
        pyannote = MagicMock()
        pyannote.Pipeline.from_pretrained.return_value.return_value = output
        write_wav(self.root / 'a.wav', 1)
        modules = {'numpy': MagicMock(), 'torch': MagicMock(), 'pyannote': MagicMock(), 'pyannote.audio': pyannote}
        data, _ = run_script(LOCAL / 'workers/pyannote.py',
                             {'audio': str(self.root / 'a.wav'), 'model': 'm', 'device': 'mps', 'segmentation_step': 0.2,
                              'segmentation_batch_size': 8, 'embedding_batch_size': 8,
                              'output': str(self.root / 'out.json')}, modules)
        self.assertEqual((data['turns'][0]['end'], data['overlapping_turns'][0]['end']), (1, 2))


class IdentityTests(Folder):
    def identity(self, model=WHISPER):
        return local_adapter.LocalAdapter().identity(model, {}, True)

    def test_revision_runtime_and_diarizer_are_part_of_the_cache_key(self):
        base = self.identity()
        engine = ENGINES[WHISPER]
        self.assertIn('diarization', base)
        self.assertEqual((base['checkpoint'], base['revision']), (engine.checkpoint, engine.revision))
        with patch.dict(ENGINES, {WHISPER: type(engine)(**{**engine.__dict__, 'revision': 'other'})}):
            self.assertNotEqual(self.identity(), base)
        with patch.object(runtime, 'result_fingerprint', return_value='changed'):
            changed = self.identity()
        self.assertEqual(changed['runtime'], 'changed')
        self.assertEqual(changed['diarization']['runtime'], 'changed')

    def test_worker_code_is_part_of_the_result_identity_but_not_of_the_install(self):
        installed, result = runtime.fingerprint('diarize'), runtime.result_fingerprint('diarize')
        with patch.object(runtime, 'worker_sources', return_value='new code'):
            self.assertEqual(runtime.fingerprint('diarize'), installed)
            self.assertNotEqual(runtime.result_fingerprint('diarize'), result)

    def test_text_without_word_times_is_an_error(self):
        source = self.root / 'a.wav'
        source.write_bytes(b'x')
        with patch.object(runtime, 'ready', return_value={}), patch.object(diarization, 'decode_audio'), \
             patch.object(chunks, 'quiet_chunks', return_value=[]), \
             patch.object(runtime, 'worker_limit', return_value=10), \
             patch.object(runtime, 'run_worker', return_value={'text': 'hello', 'words': []}), \
             contextlib.redirect_stdout(io.StringIO()), \
             self.assertRaisesRegex(runtime.LocalRuntimeError, 'without word times'):
            local_adapter.LocalAdapter().request(source, WHISPER, {}, False)


class RequestFlowTests(Folder):
    def setUp(self):
        super().setUp()
        self.source = self.root / 'input.m4a'
        self.source.write_bytes(b'fixture')
        self.calls = []

    def worker(self, name, argv, request, timeout=None):
        self.calls.append((name, timeout))
        if name == runtime.DIARIZE:
            return {'turns': [turn('A', 0, 2)], 'overlapping_turns': []}
        return {'text': ' hi', 'words': [word('hi', 0, 1)], 'language_warning': 'mixed', 'language': 'ko'}

    def request(self, **extra):
        config = type('Config', (), {'TRANSCRIPT_PATH': self.root / 'out'})
        with patch.object(runtime, 'ready', return_value={}), patch.object(runtime, 'run_worker', self.worker), \
             patch.object(diarization, 'decode_audio'), patch.object(chunks, 'quiet_chunks', return_value=[]), \
             patch.object(runtime, 'worker_limit', return_value=77), \
             patch.object(diarization, 'load_settings', return_value={'paths': {'transcript': str(self.root / 'o')}}), \
             patch('src.core.speech.audio.get_audio_duration', return_value=2), \
             contextlib.redirect_stdout(io.StringIO()) as said:
            single_request(config, self.source, WHISPER, {}, 'local', True, True, **extra)
        return said.getvalue()

    def test_force_separates_speakers_again(self):
        self.request()
        self.request(refresh=True)
        self.assertEqual([name for name, _ in self.calls].count(runtime.DIARIZE), 2)

    def test_both_workers_are_limited_and_a_doubtful_language_is_reported(self):
        said = self.request()
        self.assertEqual({timeout for _, timeout in self.calls}, {77})
        self.assertIn('[WARN]', said)
        self.assertIn('--language', said)


class LanguageTests(unittest.TestCase):
    def test_yue_is_accepted_where_documented(self):
        from src.core.presentation.cli import create_argument_parser
        args = create_argument_parser().parse_args(['a.wav', '--engine', 'local/tinyasr', '--language', 'yue'])
        self.assertEqual(args.language, 'yue')
        validate({'stages': {'asr': {'model': 'local/tinyasr', 'options': {'language': 'yue'}}}},
                 Path('/nonexistent/settings.json'))

    def test_a_code_whisper_does_not_know_is_refused_before_any_work(self):
        with self.assertRaisesRegex(ValueError, 'does not support language xx'):
            check_language(ENGINES[WHISPER], 'xx')
        self.assertEqual(check_language(ENGINES[WHISPER], 'ko'), 'ko')


class SavedTranscriptTests(Folder):
    def test_another_language_is_not_served_the_saved_transcript(self):
        from src.core.config.settings import Config
        from src.core.presentation.cli import create_argument_parser, process_single_video
        from src.core.providers import models
        from src.core.speech.checkpoint import ASRResult
        from src.core.speech.transcribers.modern import ModernTranscriber
        audio = self.root / 'talk.wav'
        write_wav(audio, 1)
        config = type('TestConfig', (Config,), {
            'DB_PATH': self.root / 'jobs.db', 'TRANSCRIPT_PATH': self.root / 'out', 'AUDIO_PATH': self.root / 'audio',
            'VIDEO_PATH': self.root / 'video', 'TEMP_PATH': self.root / 'tmp'})()
        config.TRANSCRIPT_PATH.mkdir()
        heard = []

        def transcribe(transcriber, path, **options):
            heard.append(options.get('language'))
            return ASRResult(f'text {len(heard)}')

        def run(*extra):
            args = create_argument_parser().parse_args(
                [str(audio), '--engine', WHISPER, '--no-summary', '--no-translate', '--no-downloads', *extra])
            self.assertTrue(process_single_video(args.input, args, config))
        with patch.object(ModernTranscriber, 'transcribe', transcribe), \
             patch.object(models, 'settings', return_value={}), \
             patch('src.core.presentation.cli.notion.is_configured', return_value=False), \
             contextlib.redirect_stdout(io.StringIO()):
            run('--language', 'en')
            run('--language', 'en')
            run('--language', 'ko')
            run()
        self.assertEqual(heard, ['en', 'ko'])
        self.assertEqual((config.TRANSCRIPT_PATH / 'talk.txt').read_text(), 'text 2')


class LanguageFlagTests(Folder):
    def test_the_flag_reaches_the_engine(self):
        from src.core.speech.transcribers import modern
        source = self.root / 'input.wav'
        write_wav(source, 1)
        seen = []
        config = type('Config', (), {'TRANSCRIPT_PATH': self.root / 'out'})
        with patch.object(modern, 'stage', return_value={'options': {}}), \
             patch.object(modern, 'get_audio_duration', return_value=1), \
             patch('src.core.speech.adapters.single_request',
                   side_effect=lambda *a, **k: seen.append(a[3]) or 'x'):
            modern.ModernTranscriber(config, WHISPER).transcribe(str(source), language='ko')
        self.assertEqual(seen[0]['language'], 'ko')

    def test_the_flag_is_refused_for_a_hosted_engine_before_any_work(self):
        from src.core.presentation.cli import create_argument_parser, process_single_video
        audio = self.root / 'a.wav'
        write_wav(audio, 1)
        args = create_argument_parser().parse_args(
            [str(audio), '--engine', 'openai/whisper-1', '--language', 'ko', '--no-downloads'])
        config = type('Config', (), {'DOWNLOADS_PATH': None, 'DB_PATH': self.root / 'jobs.db'})()
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertFalse(process_single_video(args.input, args, config))
        self.assertIn('--language requires a local engine', said.getvalue())
        self.assertFalse((self.root / 'jobs.db').exists())


class PinTests(unittest.TestCase):
    def test_requirements_are_hash_pinned(self):
        for path in (LOCAL / 'requirements').glob('*.txt'):
            text = path.read_text(encoding='utf-8')
            blocks = [b for b in text.replace('\\\n', ' ').splitlines() if b and not b.startswith('#')]
            self.assertTrue(all('--hash=sha256:' in line for line in blocks), path.name)

    def test_every_tinyasr_download_has_a_checksum_and_a_wrong_one_is_refused(self):
        names = ['silero_vad.onnx', 'tinylid.bin'] + [pack + '.tzf' for pack in TINYASR_PACKS]
        self.assertEqual(sorted(TINYASR_SHA256), sorted(names))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'ko.tzf'
            response = MagicMock()
            response.__enter__.return_value.iter_bytes.return_value = [b'tampered']
            with patch.object(runtime.httpx, 'stream', return_value=response), \
                 contextlib.redirect_stdout(io.StringIO()), \
                 self.assertRaisesRegex(runtime.LocalRuntimeError, 'checksum'):
                runtime._download_tinyasr('TelegramMessenger/TinyASR', 'rev', 'ko.tzf', target)
            self.assertEqual(list(Path(folder).iterdir()), [])


class BenchmarkTests(unittest.TestCase):
    def test_data_fetches_references_only_for_sets_that_have_them(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        import benchmark_local
        self.assertEqual(sorted(benchmark_local.SHARD), ['dev', 'test'])
        asked = []

        def stream(method, url, **options):
            asked.append(url)
            raise KeyboardInterrupt
        httpx = MagicMock()
        httpx.stream.side_effect = lambda method, url, **o: asked.append(url) or MagicMock()
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict(sys.modules, {'httpx': httpx, 'pyarrow': MagicMock(), 'pyarrow.parquet': MagicMock()}), \
             contextlib.suppress(Exception):
            benchmark_local.ami(Path(folder))
        self.assertFalse([url for url in asked if 'korean' in url or 'many' in url or 'long' in url])


if __name__ == '__main__':
    unittest.main()
