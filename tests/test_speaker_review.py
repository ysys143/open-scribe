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

    def test_a_change_of_the_services_speaker_ends_a_word_without_a_space(self):
        said=[token('안녕',0,400),token('하세요',400,900),token('.',900,950,'2'),token('네',1000,1400,'2'),token('네.',1400,1700,'2')]
        self.assertEqual(speakers(said,[(0,.96,'a'),(.97,2,'b')]),'aaabb')
        for unknown in (None,'?'):
            for said in ([token('안녕',0,400),token('하세요',400,900,unknown)],[token('안녕',0,400,unknown),token('하세요',400,900)]):
                self.assertEqual(speakers(said,[(0,.4,'a'),(.4,.9,'b')]),'bb')

    def test_a_part_without_a_speaker_does_not_hide_a_change_within_the_word_nor_carry_one_into_the_next(self):
        lengths=lambda *said:[len(word) for word in gemini._by_word([token(text,0,1,who) for text,who in said])]
        for unknown in (None,'?'):
            self.assertEqual(lengths(('안녕','1'),('하세요',unknown),('네','2')),[2,1])
            self.assertEqual(lengths(('네','1'),(' 안녕',unknown),('하세요','2')),[1,2])

    def test_a_space_stays_with_the_word_it_opens_when_the_service_changes_speaker(self):
        said=[token('네',0,300),token(' ',300,400),token('뭐',1000,1300,'2')]
        self.assertEqual([len(word) for word in gemini._by_word(said)],[1,2])

    def test_a_translation_still_follows_its_words(self):
        said=[token('좋',0,200),token('아요.',200,900),{'text':'Good.','speaker':'1','translation_status':'translation'}]
        self.assertEqual(speakers(said,[(0,.2,'a'),(.2,1,'b')]),'bbb')


class OtherServicesTests(F.SonioxCli):
    def test_local_chosen_for_every_service_reuses_the_stored_response(self):
        self.run_cli()
        self.options={'provider_options':ALL_LOCAL};said=self.run_cli()
        self.assertNotIn('--force',said);self.assertIn('화자 3',self.saved()[0])
        self.assertEqual((self.creates(),len(self.runs)),(1,1))

    def test_adding_another_services_setting_after_an_interruption_sends_nothing(self):
        self.options=self.LOCAL;self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli()
        self.found=None;self.options={'provider_options':ALL_LOCAL};self.run_cli()
        self.assertEqual(self.creates(),1)

    def test_a_response_stored_while_another_services_setting_was_in_the_key_is_found(self):
        self.options={'provider_options':{'daglo':{'diarizer':'local'}}}
        from src.core.speech import adapters
        as_before=lambda options:{k:v for k,v in options.items() if k!='request_timeout_seconds'}
        with patch.object(adapters,'soniox_identity',as_before):
            self.run_cli()                                          # as the key was made before
        self.options={'provider_options':ALL_LOCAL};self.run_cli()
        self.assertIn('화자 3',self.saved()[0]);self.assertEqual(self.creates(),1)

    def test_saying_diarize_true_is_the_same_request_as_leaving_it_out(self):
        self.run_cli()
        self.options={**self.LOCAL,'diarize':True};said=self.run_cli()
        self.assertNotIn('--force',said);self.assertEqual((self.creates(),len(self.runs)),(1,1))


class MixTests(unittest.TestCase):
    def test_daglo_and_gemini_keys_ignore_every_speaker_setting(self):
        from src.core.speech import daglo
        options={'provider_options':ALL_LOCAL}
        self.assertEqual(daglo.cache_identity(options,True),daglo.cache_identity({},True))
        self.assertEqual(gemini.cache_identity(gemini.FILE_MODEL,options,True,60),
                         gemini.cache_identity(gemini.FILE_MODEL,{},True,60))


class OverlapTests(unittest.TestCase):
    def test_the_marker_never_lands_in_a_translation_line(self):
        text='[00:00] 화자 1: 좋아요 OK.\n  → Good, (화자 2: yes) sure OK.\n[00:05] 화자 2: yes sure.'
        first=text.index('화자 1');inner=text.index('화자 2');last=text.rindex('화자 2')
        spans=[{'start':a,'end':a+4,'label':'x'} for a in (first,inner,last)]
        words=[{'text':w,'start':a,'end':b} for w,a,b in (('좋아요',0,.4),(' OK.',.4,.9),(' yes',5,5.4),(' sure.',5.4,8))]
        marked,moved=mark(text,spans,words,[{'start':5,'end':7.5,'speakers':['a','b']}])
        self.assertIn('화자 2: [겹침] yes sure.',marked)
        self.assertIn('  → Good, (화자 2: yes) sure OK.\n',marked)
        self.assertEqual([marked[s['start']:s['end']] for s in moved],[text[s['start']:s['end']] for s in spans])


class KeptLocalTests(F.SonioxCli):
    def test_a_failed_change_of_diarizer_says_the_local_speakers_are_kept_and_repair_agrees(self):
        self.options=self.LOCAL;self.run_cli();text,record,_=self.saved()
        self.options=NEMOTRON;self.found=F.BROKEN;said=self.run_cli()
        self.assertIn(F.NOT_RUN,said);self.assertIn('이전에 이 컴퓨터에서 나눈 화자',said)
        self.assertNotIn('Soniox가 붙인',said)
        self.assertEqual(self.saved()[:2],(text,record))
        repaired,again,_=self.repair()
        self.assertIn('chunk0/c',repaired)
        self.assertEqual((again['speakers'],again.get('notes')),(record['speakers'],None))

    def test_an_interrupted_change_followed_by_a_failure_still_keeps_them(self):
        self.options=self.LOCAL;self.run_cli();text=self.saved()[0]
        self.options=NEMOTRON;self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli()
        self.found=F.BROKEN;said=self.run_cli()
        self.assertNotIn('Soniox가 붙인',said);self.assertEqual(self.saved()[0],text)


class MalformedTests(F.SonioxCli):
    def test_a_result_without_turns_is_a_failed_local_step(self):
        for bad in ({'channels':8},{'turns':[{'start':0}],'overlapping_turns':[]},[]):
            with self.subTest(bad=bad):
                self.setUp();self.options=self.LOCAL;self.TURNS=bad
                said=self.run_cli()
                self.assertIn(F.NOT_RUN,said);self.assertEqual((self.saved()[1]['speakers'],self.creates()),('fallback',1))


class SavedResultTests(unittest.TestCase):
    def test_an_unreadable_saved_result_is_made_again_and_a_bad_one_is_not_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            audio=Path(folder)/'a.wav';audio.write_bytes(b'x')
            answers=iter([{'channels':8},{'turns':[],'overlapping_turns':[]}])
            with patch.object(runtime,'ready',return_value={'model':'m'}),patch.object(runtime,'result_fingerprint',return_value='f'),\
                 patch.object(diarization,'_worker_result',side_effect=lambda *a:next(answers)),\
                 patch.object(diarization.shutil,'which',return_value='ffmpeg'):
                with self.assertRaises(runtime.LocalRuntimeError):diarization.diarize(audio,{},cache_dir=folder)
                self.assertEqual(diarization.diarize(audio,{},cache_dir=folder)['turns'],[])


class OrphanTests(Case):
    PARENT='''import sys;sys.path.insert(0,sys.argv[1])
from src.core.speech.local import runtime,guard
guard._sysctl=lambda:(1,90,64*2**30)
runtime.run_worker("diarize",[sys.executable,sys.argv[2]],{"audio":"x"},60)'''

    def test_a_worker_left_by_a_killed_parent_keeps_the_lock(self):
        marker=self.root/'pid';script=self.root/'sleep.py'
        script.write_text(f'import os,time;open({str(marker)!r},"w").write(str(os.getpid()));time.sleep(30)')
        root=str(Path(__file__).resolve().parents[1])
        parent=subprocess.Popen([sys.executable,'-c',self.PARENT,root,str(script)],stdout=subprocess.DEVNULL)
        self.addCleanup(parent.wait);self.addCleanup(parent.kill)
        for _ in range(200):
            if marker.is_file() and marker.read_text():break
            time.sleep(.05)
        worker=int(marker.read_text())
        parent.kill();parent.wait()
        try:
            with patch.object(guard,'LOCK_WAIT_SECONDS',0.3),guard.one_at_a_time(runtime.root()) as held:
                self.assertFalse(held)
        finally:os.kill(worker,signal.SIGKILL)
        with patch.object(guard,'LOCK_WAIT_SECONDS',5),guard.one_at_a_time(runtime.root()) as held:self.assertTrue(held)


class FingerprintTests(unittest.TestCase):
    def test_the_batch_code_is_part_of_the_diarizer_key_only(self):
        self.assertIn('smaller_batches',runtime.worker_sources(runtime.DIARIZE))
        for name in ('whisper-large-v3-turbo','tinyasr','apple-speech','cohere-transcribe-2','cohere-transcribe-2-nano'):
            self.assertNotIn('smaller_batches',runtime.worker_sources(name),name)

if __name__=='__main__':unittest.main()
