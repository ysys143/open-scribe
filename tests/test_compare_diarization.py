"""Pure helpers of the diarization comparison script; its scoring libraries are not needed here."""
import importlib.util,unittest
from pathlib import Path

spec=importlib.util.spec_from_file_location('compare',Path(__file__).resolve().parents[1]/'scripts/compare_gemini_diarization.py')
compare=importlib.util.module_from_spec(spec);spec.loader.exec_module(compare)


class CompareTests(unittest.TestCase):
    def test_words_without_a_speaker_are_not_a_speaker(self):
        self.assertEqual(compare.streams([(None,'lost words'),('1','kept words'),(None,'more')]),{'1':['kept','words']})

    def test_a_word_without_a_speaker_counts_as_wrong_and_is_reported(self):
        turns=[{'start':0,'end':10,'speaker':'r'}]
        words=[{'start':1,'end':2,'speaker':'h'},{'start':3,'end':4,'speaker':None},{'start':20,'end':21,'speaker':'h'}]
        pairs,unlabelled=compare.speaker_pairs(words,turns)
        self.assertEqual((pairs,unlabelled),([('r','h'),('r',None)],1))


if __name__=='__main__':unittest.main()
