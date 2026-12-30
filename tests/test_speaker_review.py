"""Cases found in review of local speakers for hosted engines. Mocks only."""
import contextlib,fcntl,io,json,os,signal,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch

import test_soniox as S
import test_speaker_fallback as F
from test_local_guard import Case
from src.core.speech import gemini
from src.core.speech.adapters import ASRResponseError,assemble
from src.core.speech.local import diarization,guard,runtime
from src.core.speech.overlap import mark
from src.core.speech.soniox import SonioxAdapter

ALL_LOCAL={name:{'diarizer':'local'} for name in ('soniox','daglo','gemini')}
NEMOTRON={'provider_options':{'soniox':{'diarizer':'local'},'local':{'diarizer':'nemotron-3'}}}


def token(text,start,end,speaker='1'):return {'text':text,'speaker':speaker,'start_ms':start,'end_ms':end}


def speakers(tokens,turns):
    given=gemini.apply_local_speakers([dict(t) for t in tokens],
                                      [{'start':a,'end':b,'speaker':s} for a,b,s in turns])
    return ''.join(t['speaker'] for t in given)


class WordTests(unittest.TestCase):
    def test_a_word_of_several_tokens_has_one_speaker_and_punctuation_stays_with_it(self):
        said=[token('안녕',0,400),token('하세요',400,900),token('.',900,960),token(' 네',1000,1200),token(',',1200,1250)]
        self.assertEqual(speakers(said,[(0,.4,'a'),(.4,.88,'b'),(.92,1.21,'c'),(1.21,2,'d')]),'bbbcc')

    def test_a_space_after_a_word_also_ends_it(self):
        said=[token('안녕',0,400),token('하세요. ',400,900),token('네 ',1000,1400)]
        self.assertEqual(speakers(said,[(0,.9,'a'),(1,2,'b')]),'aab')

    def test_a_token_of_white_space_opens_the_word_that_follows(self):
        said=[token('네',0,300),token(' ',300,400),token('뭐',1000,1300)]
        self.assertEqual(speakers(said,[(0,.4,'a'),(.9,2,'b')]),'abb')

    def test_scripts_without_spaces_are_split_token_by_token_with_their_punctuation(self):
        for said in ([token('こんにちは',0,500),token('。',500,520),token('はい',1000,1300),token('。',1300,1320)],
                     [token('你好',0,500),token('。',500,520),token('是的',1000,1300),token('。',1300,1320)]):
            self.assertEqual(speakers(said,[(0,.6,'a'),(.9,2,'b')]),'aabb')

    def test_a_translation_still_follows_its_words(self):
        said=[token('좋',0,200),token('아요.',200,900),{'text':'Good.','speaker':'1','translation_status':'translation'}]
        self.assertEqual(speakers(said,[(0,.2,'a'),(.2,1,'b')]),'bbb')

if __name__=='__main__':unittest.main()
