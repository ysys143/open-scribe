"""On-device engines, without MLX, torch or Swift: workers are replaced by small stand-ins."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from src.core.providers.models import ASR_MODELS
from src.core.speech.adapters import ASRResponseError, policy, single_request
from src.core.speech.local import chunks, diarization, runtime
from src.core.speech.local.engines import ENGINES, TINYASR_PACKS, check_language, tinyasr_pack
from src.core.speech.local.merge import assign_speakers, spaced_words

WHISPER = 'local/whisper-large-v3-turbo'
COHERE = 'local/cohere-transcribe-2'


def word(text, start, end):
    return {'word': text, 'start': start, 'end': end}


def turn(speaker, start, end):
    return {'speaker': speaker, 'start': start, 'end': end}


class MergeTests(unittest.TestCase):
    def test_longest_overlap_wins_and_a_gap_goes_to_the_nearest_turn(self):
        turns = [turn('A', 0.0, 1.0), turn('B', 1.0, 3.0), turn('A', 6.0, 8.0)]
        words = [word('one', 0.8, 1.6), word('two', 3.1, 3.3), word('three', 5.6, 5.9)]
        self.assertEqual([w['speaker'] for w in assign_speakers(words, turns)], ['B', 'B', 'A'])

    def test_no_turns_leaves_words_unattributed(self):
        self.assertIsNone(assign_speakers([word('a', 0, 1)], [])[0]['speaker'])

    def test_spacing_comes_from_the_text(self):
        text, words = spaced_words('今日は 晴れ。', [word('今日', 0, 1), word('は', 1, 2), word('晴れ。', 2, 3)])
        self.assertEqual([w['text'] for w in words], ['今日', 'は', ' 晴れ。'])
        self.assertEqual(text, '今日は 晴れ。')

    def test_the_text_is_the_record_when_the_words_do_not_spell_it(self):
        text, words = spaced_words('entirely different', [word(' hello', 0, 1), word('there', 1, 2)])
        self.assertEqual(text, 'entirely different')
        self.assertEqual([w['text'] for w in words], ['entirely', ' different'])


class ChunkTests(unittest.TestCase):
    def test_cuts_fall_on_the_quietest_point_of_the_allowed_window(self):
        energies = [100] * 100
        for quiet in range(58, 68):
            energies[quiet] = 0
        energies[20] = 0  # quieter earlier, but before the minimum length
        pieces = chunks.cut_points(energies, 40, 75)
        self.assertEqual(pieces, [(0, 63), (63, 100)])

    def test_pieces_cover_the_recording_and_stay_within_the_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.wav'
            with wave.open(str(path), 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b'\x10\x00' * 16000 * 40 + b'\x00\x00' * 7)
            found = chunks.quiet_chunks(path)
        self.assertEqual((found[0][0], found[-1][1]), (0, (16000 * 40 + 7) / 16000))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(found, found[1:])))
        self.assertTrue(all(end - start <= chunks.MAX_SECONDS + 0.01 for start, end in found))


class CapabilityTests(unittest.TestCase):
    def test_every_engine_is_selectable_with_local_diarization_by_default(self):
        for model in ENGINES:
            self.assertIn(model, ASR_MODELS)
            _, provider, diarize = policy(model, {})
            self.assertEqual((provider, diarize), ('local', True))
        with self.assertRaises(ASRResponseError):
            policy(WHISPER, {}, 'openrouter')

    def test_unsupported_languages_are_refused(self):
        for model, language in ((COHERE, 'ru'),
                                ('local/cohere-transcribe-2-nano', 'ru'), ('local/tinyasr', 'xx')):
            with self.assertRaisesRegex(ValueError, 'does not support language'):
                check_language(ENGINES[model], language)
        self.assertEqual(check_language(ENGINES[COHERE], 'KO'), 'ko')

    def test_engines_that_cannot_reject_a_language_themselves_require_one(self):
        for model in (COHERE, 'local/cohere-transcribe-2-nano', 'local/apple-speech'):
            with self.assertRaisesRegex(ValueError, '--language'):
                check_language(ENGINES[model], None)
        self.assertIsNone(check_language(ENGINES[WHISPER], None))

    def test_tinyasr_picks_one_pack_per_language(self):
        self.assertEqual(tinyasr_pack('ko'), 'ko')
        self.assertEqual(tinyasr_pack('en'), 'en-es-it-pt')
        self.assertEqual(tinyasr_pack('ru'), 'en-ru-uk')
        self.assertIsNone(tinyasr_pack('xx'))
        self.assertEqual(len(TINYASR_PACKS), 38)


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source = self.root / 'input.m4a'
        self.source.write_bytes(b'fixture')
        self.config = type('Config', (), {'TRANSCRIPT_PATH': self.root / 'out'})
        self.calls = []

    def worker(self, name, argv, request, timeout=None):
        self.calls.append((name, request))
        if name in (runtime.DIARIZE, runtime.NEMOTRON):
            return {'turns': [turn('SPEAKER_00', 0.0, 1.0), turn('SPEAKER_01', 1.0, 2.0)]}
        return {'text': ' 안녕하세요. 반갑습니다.', 'language': 'ko',
                'words': [word(' 안녕하세요.', 0.0, 0.9), word(' 반갑습니다.', 1.1, 1.9)]}

    def request(self, options=None, model=WHISPER, diarize=True, installed=True):
        def ready(name):
            if not installed:
                raise runtime.LocalRuntimeError(f'Local runtime for {name} is not installed. Run: '
                                                + runtime.setup_command(name))
            return {'model': '/models/diarize'}
        with patch.object(runtime, 'ready', side_effect=ready), \
             patch.object(runtime, 'run_worker', side_effect=self.worker), \
             patch.object(diarization, 'decode_audio'), \
             patch.object(chunks, 'quiet_chunks', return_value=[[0, 2]]), \
             patch.object(diarization, 'load_settings', return_value={'paths': {'transcript': str(self.root / 'out')}}), \
             patch('src.core.speech.audio.get_audio_duration', return_value=2), \
             contextlib.redirect_stdout(io.StringIO()):
            return single_request(self.config, self.source, model, options or {}, 'local', diarize, True)

    def test_words_and_speakers_use_the_shared_layout(self):
        result = self.request({'language': 'ko'})
        self.assertEqual(str(result), '[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 반갑습니다.')
        self.assertEqual([name for name, _ in self.calls], ['whisper-large-v3-turbo', 'diarize'])
        self.assertEqual(self.calls[0][1]['language'], 'ko')
        self.assertEqual(self.calls[1][1]['model'], '/models/diarize')

    def test_without_diarization_no_diarizer_runs(self):
        result = self.request(diarize=False)
        self.assertEqual(str(result), '[00:00] 안녕하세요. 반갑습니다.')
        self.assertEqual([name for name, _ in self.calls], ['whisper-large-v3-turbo'])

    def test_a_cached_result_is_reused_only_for_the_same_settings(self):
        self.request()
        self.request()
        self.assertEqual(len(self.calls), 2)
        self.request(diarize=False)
        self.assertEqual(len(self.calls), 2)     # speakers are not part of the recogniser's result

    def test_the_other_diarizer_is_selectable_and_takes_a_speaker_count(self):
        self.request({'provider_options': {'local': {'num_speakers': 2}}})
        name, request = self.calls[-1]
        self.assertEqual((name, request['num_speakers']), ('diarize', 2))
        self.request({'provider_options': {'local': {'diarizer': 'nemotron-3'}}})
        name, request = self.calls[-1]
        self.assertEqual(name, 'diarize-nemotron-3')
        self.assertIn('checkpoint', request)

    def test_a_full_set_of_speaker_channels_is_reported(self):
        original = self.worker

        def full(name, argv, request, timeout=None):
            result = original(name, argv, request)
            return {**result, 'channels': 8, 'channels_used': 8} if name == runtime.DIARIZE else result
        self.worker = full
        result = self.request()
        self.assertIn('speaker_limit_reached', [issue['code'] for issue in result.asr_issues])

    def test_nemotron_refuses_a_speaker_count_and_unknown_names_are_refused(self):
        for settings, message in (({'diarizer': 'nemotron-3', 'num_speakers': 3}, 'speaker-count'), ({'diarizer': 'nemo'}, 'unknown diarizer')):
            with self.assertRaisesRegex(ValueError, message):
                self.request({'provider_options': {'local': settings}})
        self.assertEqual(self.calls, [])

    def test_a_changed_overlap_threshold_runs_no_model_again(self):
        self.request()
        with patch.dict(diarization.DEFAULTS, {'overlap_min_seconds': 2.75}):
            self.request()
        self.assertEqual(len(self.calls), 2)

    def test_missing_runtime_names_the_setup_command_and_runs_nothing(self):
        with self.assertRaisesRegex(ASRResponseError, 'scr local setup whisper-large-v3-turbo'):
            self.request(installed=False)
        self.assertEqual(self.calls, [])

    def test_unsupported_language_runs_nothing(self):
        with self.assertRaisesRegex(ValueError, 'does not support language ru'):
            self.request({'language': 'ru'}, model=COHERE)
        self.assertEqual(self.calls, [])

    def test_unknown_tuning_setting_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'segmentation_stp'):
            self.request({'provider_options': {'local': {'segmentation_stp': 0.2}}})
        self.assertEqual(self.calls, [])


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        environment = patch.dict(os.environ, {'OPEN_SCRIBE_LOCAL_HOME': self.folder.name})
        environment.start()
        self.addCleanup(environment.stop)

    def test_nothing_prepared_means_a_setup_command_and_no_download(self):
        with patch('subprocess.run') as run, patch('httpx.stream') as stream:
            for name in [engine.name for engine in ENGINES.values()] + [runtime.DIARIZE]:
                with self.assertRaisesRegex(runtime.LocalRuntimeError, 'scr local setup ' + name):
                    runtime.ready(name)
        run.assert_not_called()
        stream.assert_not_called()

    def test_a_setup_made_for_other_pins_is_out_of_date(self):
        runtime.write_json(runtime.marker('tinyasr'), {'fingerprint': 'old'})
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'out of date'):
            runtime.ready('tinyasr')
        runtime.write_json(runtime.marker('tinyasr'), {'fingerprint': runtime.fingerprint('tinyasr')})
        self.assertIn('fingerprint', runtime.ready('tinyasr'))

    def test_worker_gets_an_offline_environment_and_returns_its_json(self):
        script = self.folder.name + '/worker.py'
        Path(script).write_text(
            'import json,os,sys\nr=json.load(open(sys.argv[1]))\n'
            'json.dump({"offline":os.environ["HF_HUB_OFFLINE"],"echo":r["audio"]},open(r["output"],"w"))\n')
        result = runtime.run_worker('tinyasr', [sys.executable, script], {'audio': 'a.wav'})
        self.assertEqual(result, {'offline': '1', 'echo': 'a.wav'})

    def test_worker_failure_shows_why(self):
        script = self.folder.name + '/broken.py'
        Path(script).write_text('raise SystemExit("model file is corrupt")\n')
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'model file is corrupt'):
            runtime.run_worker('tinyasr', [sys.executable, script], {})


if __name__ == '__main__':
    unittest.main()
