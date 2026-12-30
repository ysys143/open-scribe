"""The overlap marker: where it goes, what it must not change, and nothing at all without overlap data."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.core.speech.adapters import SpeechAdapter, assemble, single_request
from src.core.speech.labels import friendly_speakers, replace_names
from src.core.speech.local import chunks, diarization, runtime
from src.core.speech.overlap import MARK, overlap_intervals


def turn(speaker, start, end):
    return {'speaker': speaker, 'start': start, 'end': end}


def raw(spoken, overlaps=None):
    """spoken: (speaker, start, end, text). Words are the space separated pieces, spread over the time."""
    words = []
    for speaker, start, end, text in spoken:
        pieces = text.split()
        step = (end - start) / len(pieces)
        for index, piece in enumerate(pieces):
            words.append({'text': (' ' if words else '') + piece, 'speaker': speaker,
                          'start': start + index * step, 'end': start + (index + 1) * step})
    data = {'text': ''.join(word['text'] for word in words), 'words': words, 'verbatim_spacing': True}
    if overlaps is not None:
        data['overlaps'] = [{'start': start, 'end': end, 'speakers': ['A', 'B']} for start, end in overlaps]
    return data


def render(data, timestamps=True):
    return friendly_speakers(assemble([(0, data)], 'local/whisper-large-v3-turbo', SpeechAdapter(), timestamps, True))


class IntervalTests(unittest.TestCase):
    def test_two_active_speakers_make_an_interval(self):
        found = overlap_intervals([turn('A', 0, 5), turn('B', 3, 8), turn('A', 10, 11)], 0.5, 0.5)
        self.assertEqual(found, [{'start': 3, 'end': 5, 'speakers': ['A', 'B']}])

    def test_one_speaker_twice_is_not_an_overlap(self):
        self.assertEqual(overlap_intervals([turn('A', 0, 5), turn('A', 3, 8)], 0, 0), [])

    def test_touching_turns_are_not_an_overlap(self):
        self.assertEqual(overlap_intervals([turn('A', 0, 5), turn('B', 5, 8)], 0, 0), [])

    def test_near_intervals_merge_and_short_ones_go(self):
        turns = [turn('A', 0, 20), turn('B', 1.0, 1.3), turn('C', 1.6, 1.9), turn('B', 8.0, 8.2)]
        self.assertEqual(overlap_intervals(turns, 0.5, 0.5),
                         [{'start': 1.0, 'end': 1.9, 'speakers': ['A', 'B', 'C']}])
        self.assertEqual(overlap_intervals(turns, 0.5, 0.1), [])


class MarkerTests(unittest.TestCase):
    def test_marker_sits_before_the_first_word_of_the_overlap(self):
        result = render(raw([('A', 0, 4, '하나 둘 셋 넷')], [(1.5, 3.5)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 하나 [겹침] 둘 셋 넷')

    def test_one_marker_for_an_overlap_that_crosses_paragraphs(self):
        result = render(raw([('A', 0, 2, '처음 말.'), ('B', 3, 5, '다음 말.')], [(1.0, 4.0)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 처음 [겹침] 말.\n[00:03] 화자 2: 다음 말.')

    def test_overlap_starting_at_a_new_paragraph(self):
        result = render(raw([('A', 0, 2, '처음 말.'), ('B', 3, 5, '다음 말.')], [(3.0, 4.0)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 처음 말.\n[00:03] 화자 2: [겹침] 다음 말.')

    def test_marker_inside_and_around_a_parenthesised_interjection(self):
        spoken = [('A', 0, 2, '첫 문장이 조금 깁니다.'), ('B', 2, 3, '네.'), ('A', 3, 5, '둘째 문장도 이어집니다.')]
        inside = render(raw(spoken, [(2.0, 2.9)]))
        self.assertEqual(str(inside), '[00:00] 화자 1: 첫 문장이 조금 깁니다. (화자 2: [겹침] 네.) 둘째 문장도 이어집니다.')
        before = render(raw(spoken, [(1.6, 2.9)]))
        self.assertEqual(str(before), '[00:00] 화자 1: 첫 문장이 조금 [겹침] 깁니다. (화자 2: 네.) 둘째 문장도 이어집니다.')

    def test_the_marker_does_not_count_as_speech(self):
        # Ten characters is the interjection limit; the marker would push this one over it.
        spoken = [('A', 0, 2, '첫 문장이 조금 깁니다.'), ('B', 2, 3, '그렇군요 그래요.'),
                  ('A', 3, 5, '둘째 문장도 이어집니다.')]
        plain = str(render(raw(spoken)))
        marked = str(render(raw(spoken, [(2.0, 2.9)])))
        self.assertIn('(화자 2: 그렇군요 그래요.)', plain)
        self.assertEqual(marked.replace(MARK + ' ', ''), plain)

    def test_overlap_without_words_between_two_close_words(self):
        result = render(raw([('A', 0, 1, '앞말'), ('A', 4, 5, '뒷말')], [(1.5, 3.0)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 앞말 [겹침] 뒷말')

    def test_overlap_without_words_just_after_a_word_stays_on_its_line(self):
        result = render(raw([('A', 0, 1, '앞말'), ('A', 20, 21, '뒷말')], [(1.5, 3.0)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 앞말 [겹침] 뒷말')

    def test_two_overlaps_with_nothing_said_between_share_one_marker(self):
        result = render(raw([('A', 0, 1, '앞말'), ('A', 4, 5, '뒷말')], [(1.2, 2.0), (4.2, 4.8)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 앞말 [겹침] 뒷말')

    def test_overlap_without_words_far_from_any_is_shown_at_its_time(self):
        result = render(raw([('A', 0, 1, '앞말.'), ('A', 70, 71, '뒷말.')], [(30, 32), (90, 92)]))
        self.assertEqual(str(result), '[00:00] 화자 1: 앞말.\n[00:30] [겹침]\n[01:10] 뒷말.\n[01:30] [겹침]')
        untimed = render(raw([('A', 0, 1, '앞말.'), ('A', 70, 71, '뒷말.')], [(30, 32)]), timestamps=False)
        self.assertEqual(str(untimed), '화자 1: 앞말.\n[겹침]\n뒷말.')

    def test_a_word_is_not_looked_for_inside_labels_or_timestamps(self):
        result = render(raw([('A', 0, 1, '0 1 chunk0')], [(0.0, 0.3)]))
        self.assertEqual(str(result), '[00:00] 화자 1: [겹침] 0 1 chunk0')

    def test_speaker_names_can_still_be_replaced(self):
        result = render(raw([('A', 0, 2, '처음 말.'), ('B', 3, 5, '다음 말.')], [(1.0, 1.5), (3.0, 4.0)]))
        labels = {turn['speaker'] for turn in result.speaker_context['turns']}
        named = replace_names(result, {label: '김' if label.endswith('A') else '이' for label in labels})
        self.assertEqual(named, '[00:00] 김: 처음 [겹침] 말.\n[00:03] 이: [겹침] 다음 말.')
        # Summaries read the turns, which hold only what was said.
        self.assertFalse(any(MARK in turn['text'] for turn in result.speaker_context['turns']))

    def test_intervals_are_saved_with_the_result(self):
        result = render(raw([('A', 0, 2, '처음 말.')], [(1.0, 1.5)]))
        self.assertEqual(result.speaker_context['overlaps'],
                         [{'start': 1.0, 'end': 1.5, 'speakers': ['chunk0/A', 'chunk0/B']}])

    def test_without_overlap_data_nothing_changes(self):
        data = raw([('A', 0, 2, '처음 말.'), ('B', 3, 5, '다음 말.')])
        with patch('src.core.speech.overlap.mark', side_effect=AssertionError('must not run')):
            result = render(data)
        self.assertEqual(str(result), '[00:00] 화자 1: 처음 말.\n[00:03] 화자 2: 다음 말.')
        self.assertNotIn('overlaps', result.speaker_context)
        self.assertEqual(str(render(raw([('A', 0, 2, '처음 말.'), ('B', 3, 5, '다음 말.')], []))), str(result))


class LocalEngineOverlapTests(unittest.TestCase):
    def test_only_overlaps_of_two_seconds_or_more_are_marked_by_default(self):
        from src.core.speech.local.diarization import diarization_options
        chosen = diarization_options({})
        turns = [{'start': 0, 'end': 20, 'speaker': 'A'}, {'start': 2, 'end': 3.9, 'speaker': 'B'},
                 {'start': 10, 'end': 12, 'speaker': 'B'}]
        found = overlap_intervals(turns, chosen['overlap_min_seconds'], chosen['overlap_merge_gap'])
        self.assertEqual([(item['start'], item['end']) for item in found], [(10, 12)])

    @patch.dict('src.core.speech.local.diarization.DEFAULTS',{'overlap_min_seconds':0.5})
    def test_overlaps_come_from_the_non_exclusive_turns_and_reach_the_cache(self):
        def worker(name, argv, request, timeout=None):
            if name == runtime.DIARIZE:
                return {'turns': [turn('A', 0, 2), turn('B', 2, 4)],
                        'overlapping_turns': [turn('A', 0, 3), turn('B', 2, 4)]}
            return {'text': ' one two three four', 'words': [
                {'word': word, 'start': i, 'end': i + 1} for i, word in enumerate(['one', 'two', 'three', 'four'])]}
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'input.m4a'
            source.write_bytes(b'fixture')
            config = type('Config', (), {'TRANSCRIPT_PATH': Path(folder) / 'out'})
            with patch.object(runtime, 'ready', return_value={'model': 'm'}), \
                 patch.object(runtime, 'run_worker', side_effect=worker), \
                 patch.object(diarization, 'decode_audio'), \
                 patch.object(chunks, 'quiet_chunks', return_value=[[0, 4]]), \
                 patch.object(diarization, 'load_settings', return_value={'paths': {'transcript': folder + '/out'}}), \
                 patch('src.core.speech.audio.get_audio_duration', return_value=4), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = single_request(config, source, 'local/whisper-large-v3-turbo', {}, 'local', True, False)
            saved = (Path(result.asr_cache) / 'local-speakers.json').read_text(encoding='utf-8')
        self.assertEqual(str(result), '화자 1: one two\n화자 2: [겹침] three four')
        self.assertIn('"overlaps"', saved)


if __name__ == '__main__':
    unittest.main()
