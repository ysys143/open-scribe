"""Local diarization used on its own, as a hosted engine would: check, add speakers, assemble, rerun."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.core.speech.adapters import SpeechAdapter, assemble
from src.core.speech.local import diarization, runtime


class DiarizationOnlyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.audio = self.root / 'meeting.m4a'
        self.audio.write_bytes(b'fixture')
        self.runs = 0
        self.broken = False
        self.words = [{'text': 'hello', 'start': 0.0, 'end': 1.0}, {'text': ' there', 'start': 2.0, 'end': 3.0}]

    def worker(self, name, argv, request, timeout=None):
        self.runs += 1
        if self.broken:
            raise runtime.LocalRuntimeError('diarizer crashed')
        return {'turns': [{'start': 0, 'end': 1.5, 'speaker': 'SPEAKER_00'},
                          {'start': 1.5, 'end': 3, 'speaker': 'SPEAKER_01'}],
                'overlapping_turns': [{'start': 0, 'end': 2.5, 'speaker': 'SPEAKER_00'},
                                      {'start': 1.5, 'end': 3, 'speaker': 'SPEAKER_01'}]}

    def add(self, **extra):
        with patch.object(runtime, 'ready', return_value={'model': 'm'}), patch.object(runtime, 'run_worker', self.worker), \
             patch.object(diarization, 'decode_audio'), \
             patch.object(diarization.shutil, 'which', return_value='/usr/bin/ffmpeg'), \
             contextlib.redirect_stdout(io.StringIO()):
            return diarization.add_speakers(self.audio, self.words, cache_dir=self.root / 'cache', **extra)

    @patch.dict('src.core.speech.local.diarization.DEFAULTS',{'overlap_min_seconds':0.5})
    def test_words_get_speakers_and_overlaps_without_touching_the_input(self):
        found = self.add()
        self.assertEqual([w['speaker_id'] for w in found['words']], ['SPEAKER_00', 'SPEAKER_01'])
        self.assertNotIn('speaker', found['words'][0])
        self.assertEqual(found['overlaps'],
                         [{'start': 1.5, 'end': 2.5, 'speakers': ['SPEAKER_00', 'SPEAKER_01']}])
        self.assertEqual(sorted(self.words[0]), ['end', 'start', 'text'])

    @patch.dict('src.core.speech.local.diarization.DEFAULTS',{'overlap_min_seconds':0.5})
    def test_the_result_feeds_the_shared_layout_and_marker(self):
        found = self.add()
        data = {'text': 'hello there', 'words': found['words'], 'overlaps': found['overlaps'],
                'verbatim_spacing': True}
        result = assemble([(0, data)], 'soniox/stt-async-v6', SpeechAdapter(), True, True)
        self.assertEqual(str(result), '[00:00] chunk0/SPEAKER_00: hello\n[00:02] chunk0/SPEAKER_01: [겹침] there')

    def test_a_rerun_does_not_diarize_again(self):
        first = self.add()
        self.assertEqual(self.add()['words'], first['words'])
        self.assertEqual(self.runs, 1)
        self.add(refresh=True)
        self.assertEqual(self.runs, 2)
        self.audio.write_bytes(b'another recording')
        self.add()
        self.assertEqual(self.runs, 3)

    def test_a_failure_saves_nothing_and_the_next_run_works(self):
        self.broken = True
        with self.assertRaisesRegex(runtime.LocalRuntimeError, 'crashed'):
            self.add()
        self.broken = False
        self.assertEqual(self.add()['words'][0]['speaker_id'], 'SPEAKER_00')

    def test_the_check_names_the_setup_command(self):
        with patch.dict('os.environ', {'OPEN_SCRIBE_LOCAL_HOME': str(self.root / 'empty')}), \
             patch.object(diarization.shutil, 'which', return_value='/usr/bin/ffmpeg'), \
             patch('subprocess.run') as run:
            with self.assertRaisesRegex(runtime.LocalRuntimeError, r'scr local setup diarize .*nemotron-3'):
                diarization.check_diarization()
            with self.assertRaisesRegex(runtime.LocalRuntimeError, 'scr local setup diarize-nemotron-3$'):
                diarization.check_diarization({'provider_options': {'local': {'diarizer': 'nemotron-3'}}})
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
