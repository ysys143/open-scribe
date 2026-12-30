"""Local speakers for hosted engines, and the service's own labels when this machine cannot do it.

`scr FILE` against local mocks, counting paid create requests. No network, no models.
"""
import contextlib,fcntl,io,json,os,sqlite3,sys,unittest
from unittest.mock import patch

import httpx

import test_daglo as D
import test_gemini as T
import test_soniox as S
from test_gemini_rerun import Cli,NotionCli
from src.core.speech import daglo,gemini,soniox
from src.core.speech.adapters import ASRResponseError
from src.core.speech.local import diarization,guard,runtime

# Three speakers, where the service heard two: the label says which of them made the transcript.
FOUND={'turns':[{'start':0,'end':0.45,'speaker':'a'},{'start':0.9,'end':1.3,'speaker':'b'},
                {'start':1.35,'end':60,'speaker':'c'}],'overlapping_turns':[]}
BROKEN=runtime.LocalRuntimeError('Local diarize worker failed (exit 1):\nMPS backend out of memory')
NOT_RUN='로컬 화자 분리를 실행하지 못했습니다'


class SonioxCli(Cli):
    engine='soniox/stt-async-v6'
    TURNS=FOUND
    LOCAL={'provider_options':{'soniox':{'diarizer':'local'}}}
    BUILTIN={'provider_options':{'soniox':{'diarizer':'builtin'}}}
    DEFAULT={'provider_options':None}

    def setUp(self):
        super().setUp()
        self.server=S.Server(['completed']*20)

    def run_cli(self,*extra):
        real=httpx.Client
        with patch.object(soniox,'credential',return_value='fixture'),\
             patch.object(soniox.httpx,'Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(self.server),**kw)):
            return super().run_cli(*extra)

    def creates(self):return len(self.server.bodies)

    def files(self):
        return {p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.config.TRANSCRIPT_PATH.iterdir() if p.is_file()}


class NotionNoticeTests(SonioxCli,NotionCli):
    def test_a_page_with_the_services_labels_says_so_without_the_technical_reason(self):
        self.options=self.LOCAL;self.found=BROKEN;self.run_cli()
        notice=self.saves[0]['notice']
        for part in ('Soniox','로컬 화자 분리','믿기 어렵','최대 15명'):self.assertIn(part,notice)
        for part in ('MPS','--force','stages.asr','\n'):self.assertNotIn(part,notice)

    def test_other_pages_have_no_notice(self):
        for options in (self.LOCAL,self.BUILTIN):
            self.options=options;self.run_cli('--force')
        self.assertEqual([page['notice'] for page in self.saves],[None,None])


class SonioxLocalTests(SonioxCli):
    def test_the_first_run_asks_soniox_for_labels_too_and_shows_the_local_ones(self):
        self.options=self.LOCAL;self.run_cli()
        text,record,status=self.saved()
        self.assertIn('화자 3',text);self.assertEqual(status,'completed')
        self.assertTrue(self.server.bodies[0]['enable_speaker_diarization'])
        self.assertTrue(record['speakers'].startswith('local '))
        self.run_cli();self.assertEqual((self.creates(),len(self.runs)),(1,1))

    def test_switching_to_local_and_back_reuses_the_stored_response(self):
        self.run_cli()                                       # a job made with the defaults
        first=self.saved()[0]
        self.options=self.BUILTIN;self.run_cli()             # the same as the default: nothing to do
        self.assertEqual(self.runs,[])
        self.options=self.LOCAL;self.run_cli()
        self.assertIn('화자 3',self.saved()[0])
        self.options=self.DEFAULT;self.run_cli()
        self.assertEqual(self.saved()[0],first)
        self.assertEqual((self.creates(),self.server.calls.count('POST /files'),len(self.runs)),(1,1,1))

    def test_a_failed_local_step_gives_soniox_labels_and_says_so(self):
        self.options=self.LOCAL;self.found=BROKEN
        said=self.run_cli()
        text,record,status=self.saved()
        self.assertEqual((self.ok,status,self.creates()),(True,'completed',1))
        self.assertIn('화자 2',text);self.assertNotIn('화자 3',text)
        for part in (NOT_RUN,'MPS backend out of memory','Soniox','믿기 어렵','최대 15명','builtin'):self.assertIn(part,said)
        self.assertEqual(record['speakers'],'fallback')
        self.assertEqual([n['code'] for n in record['notes']],['local_speakers_fallback'])
        self.assertIn('out of memory',record['notes'][0]['reason'])

    def test_a_plain_rerun_tries_again_without_rewriting_until_it_works(self):
        self.options=self.LOCAL;self.found=BROKEN;self.run_cli()
        before=self.files()
        said=self.run_cli()
        self.assertIn(NOT_RUN,said);self.assertIn('그대로',said)
        self.assertEqual(self.files(),before)
        self.assertEqual((self.ok,self.saved()[2],len(self.runs),self.creates()),(True,'completed',2,1))
        self.found=None;self.run_cli()
        text,record,_=self.saved()
        self.assertIn('화자 3',text);self.assertNotIn('notes',record)
        self.assertEqual(self.creates(),1)

    def test_builtin_accepts_the_labels_for_good(self):
        self.options=self.LOCAL;self.found=BROKEN;self.run_cli()
        text=self.saved()[0]
        self.options=self.BUILTIN;self.run_cli()
        record=self.saved()[1]
        self.assertEqual((self.saved()[0],record['speakers'],record.get('notes')),(text,'builtin',None))
        said=self.run_cli()
        self.assertNotIn(NOT_RUN,said)
        self.assertEqual((len(self.runs),self.creates()),(1,1))

    def test_a_failure_after_switching_keeps_the_present_files(self):
        self.run_cli();before=self.files()
        self.options=self.LOCAL;self.found=BROKEN
        said=self.run_cli()
        self.assertIn(NOT_RUN,said)
        after=self.files()
        self.assertEqual({k:v for k,v in after.items() if not k.endswith('_asr_status.json')},
                         {k:v for k,v in before.items() if not k.endswith('_asr_status.json')})
        self.assertEqual((self.saved()[1]['speakers'],self.creates()),('fallback',1))

    def test_an_earlier_local_result_is_not_replaced_by_the_service_labels(self):
        self.options=self.LOCAL;self.run_cli();local=self.saved()[0]
        self.options={'provider_options':{'soniox':{'diarizer':'local'},'local':{'diarizer':'nemotron-3'}}}
        self.found=BROKEN;said=self.run_cli()
        self.assertIn(NOT_RUN,said)
        self.assertEqual((self.saved()[0],self.creates()),(local,1))

    def test_force_sends_again_and_still_falls_back(self):
        self.options=self.LOCAL;self.run_cli()
        self.found=BROKEN;said=self.run_cli('--force')
        self.assertIn(NOT_RUN,said);self.assertIn('화자 2',self.saved()[0])
        self.assertEqual(self.creates(),2)
        self.found=None;self.run_cli()
        self.assertIn('화자 3',self.saved()[0]);self.assertEqual(self.creates(),2)

    def test_ctrl_c_and_sigterm_stay_interruptions(self):
        for stop in (KeyboardInterrupt(),SystemExit(143)):
            with self.subTest(stop=type(stop).__name__):
                self.options=self.LOCAL;self.found=stop
                with self.assertRaises(type(stop)):self.run_cli()
                self.assertNotIn(self.status(),('completed',))
        self.found=None;said=self.run_cli()
        self.assertNotIn(NOT_RUN,said);self.assertIn('화자 3',self.saved()[0])
        self.assertEqual(self.creates(),1)

    def test_a_forced_run_stopped_in_the_local_step_is_finished_from_its_response(self):
        self.options=self.LOCAL;self.run_cli()
        self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli('--force')
        self.found=None;self.runs.clear();self.run_cli()
        self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(2,1,'completed'))

    def status(self):
        with sqlite3.connect(self.config.DB_PATH) as db:return db.execute('SELECT status FROM transcription_jobs').fetchone()[0]

    def test_repair_after_a_fallback_keeps_the_labels_and_the_record(self):
        self.options=self.LOCAL;self.found=BROKEN;self.run_cli()
        text,record,_=self.repair()
        self.assertIn('chunk0/2',text)
        self.assertEqual((record['speakers'],record['notes'][0]['code']),('fallback','local_speakers_fallback'))
        self.found=None;self.run_cli()
        self.assertIn('화자 3',self.saved()[0]);self.assertEqual(self.creates(),1)

    def test_repair_replays_local_speakers(self):
        self.options=self.LOCAL;self.run_cli()
        self.assertIn('chunk0/c',self.repair()[0])

    def test_translation_stays_with_its_speaker(self):
        said=[S.token('안녕하세요.','1',0),S.token(' 반갑습니다.','1',1400)]
        said=[{**said[0],'translation_status':'original'},{'text':'Hello.','speaker':'1','translation_status':'translation'},
              {**said[1],'translation_status':'original'},{'text':' Nice to meet you.','speaker':'1','translation_status':'translation'}]
        with patch.dict(S.TRANSCRIPT,{'tokens':said,'text':'안녕하세요. 반갑습니다.'}):
            self.options=self.LOCAL;self.run_cli('--translate-to','en')
        text=self.saved()[0]
        self.assertIn('화자 2: 반갑습니다.\n  → Nice to meet you.',text)
        self.assertIn('화자 1: 안녕하세요.\n  → Hello.',text)
        # A translation left without its speaker looks much the same on screen but gets a turn of its own.
        context,=self.config.TRANSCRIPT_PATH.glob('*_diarization.json')
        self.assertEqual([t['speaker'] for t in json.loads(context.read_text(encoding='utf-8'))['turns']],['chunk0/a','chunk0/c'])
        self.options=self.DEFAULT;self.run_cli()
        self.assertIn('Nice to meet you.',self.saved()[0]);self.assertEqual(self.creates(),1)

    def test_without_stored_labels_the_step_fails_as_before(self):
        unlabelled=[{k:v for k,v in t.items() if k!='speaker'} for t in S.TRANSCRIPT['tokens']]
        with patch.dict(S.TRANSCRIPT,{'tokens':unlabelled}):
            self.options=self.LOCAL;self.found=BROKEN
            with self.assertRaisesRegex(ASRResponseError,'out of memory.*transcript is saved'):self.run_cli()
        self.assertEqual(self.creates(),1)

    def test_a_missing_runtime_or_a_wrong_setting_is_refused_before_anything_is_sent(self):
        self.options=self.LOCAL
        with patch.object(diarization,'check_diarization',side_effect=runtime.LocalRuntimeError('not installed')),\
             self.assertRaisesRegex(ASRResponseError,'not installed.*nothing was sent'):
            self.run_cli()
        for bad in ({'diarizer':'other'},{'speakers':2}):
            self.options={'provider_options':{'soniox':bad}}
            with self.assertRaisesRegex(ASRResponseError,'provider_options.soniox'):self.run_cli()
        self.assertEqual(self.server.calls,[])

    def test_speakers_off_runs_no_local_step(self):
        self.options={**self.LOCAL,'diarize':False};self.run_cli()
        self.assertEqual(self.runs,[]);self.assertNotIn('화자',self.saved()[0])


REAL_DIARIZE=diarization.diarize
REAL_CHECK=diarization.check_diarization


class TriggerTests(SonioxCli):
    """Each way this machine can fail, through the real diarizer call with a stand-in worker."""
    def fall_back(self,worker='raise SystemExit(1)',figures=(1,80,32*2**30),reason='',limit=30,held=False):
        script=self.folder/'worker.py';script.write_text(worker,encoding='utf-8')
        home=self.folder/'home';home.mkdir(exist_ok=True)
        readings=iter([figures] if isinstance(figures,tuple) else figures)
        last=[None]
        def read():
            last[0]=next(readings,last[0]);return last[0]
        self.options=self.LOCAL
        def decode(source,target):T.speech(target,4)
        with patch.object(diarization,'diarize',REAL_DIARIZE),patch.object(diarization,'check_diarization',REAL_CHECK),\
             patch.object(diarization.shutil,'which',return_value='ffmpeg'),patch.object(diarization,'decode_audio',decode),\
             patch.object(runtime,'ready',return_value={'model':'m'}),patch.object(runtime,'result_fingerprint',return_value='x'),\
             patch.object(runtime,'command',return_value=[sys.executable,str(script)]),\
             patch.object(runtime,'worker_limit',return_value=limit),patch.dict(os.environ,{'OPEN_SCRIBE_LOCAL_HOME':str(home)}),\
             patch.object(guard.sys,'platform','darwin'),patch.object(guard,'_sysctl',side_effect=read),\
             patch.object(guard,'POLL_SECONDS',0.05),patch.object(guard,'LOCK_WAIT_SECONDS',0.2):
            with open(home/guard.LOCK_NAME,'a') as stream:
                if held:fcntl.flock(stream,fcntl.LOCK_EX)
                said=self.run_cli()
        record=self.saved()[1]
        self.assertEqual((self.ok,record['speakers'],self.creates()),(True,'fallback',1),said)
        self.assertRegex(record['notes'][0]['reason'],reason)
        self.assertIn(NOT_RUN,said)

    def test_too_little_memory(self):self.fall_back(figures=(1,1,8*2**30),reason='Not enough memory')

    def test_pressure_before_the_start(self):self.fall_back(figures=(2,80,32*2**30),reason='memory pressure')

    def test_pressure_that_turns_critical(self):
        self.fall_back('import time;time.sleep(20)',figures=[(1,80,32*2**30)]*2+[(4,80,32*2**30)],reason='stayed critical')

    def test_gpu_limit(self):
        self.fall_back('import sys;sys.exit("RuntimeError: MPS backend out of memory")',reason='MPS backend out of memory')

    def test_crash(self):self.fall_back('import os,signal;os.kill(os.getpid(),signal.SIGKILL)',reason='exit -9')

    def test_time_out(self):self.fall_back('import time;time.sleep(20)',limit=0.3,reason='stopped after')

    def test_lock_wait(self):self.fall_back(held=True,reason='Another local diarization')


class GeminiFallbackTests(Cli):
    LOCAL={'provider_options':{'gemini':{'diarizer':'local'}}}

    def test_labels_stored_by_an_earlier_builtin_run_serve_as_the_fallback(self):
        self.run_cli();first=self.saved()[0]
        self.options=self.LOCAL;self.found=BROKEN;said=self.run_cli()
        for part in (NOT_RUN,'Gemini'):self.assertIn(part,said)
        self.assertEqual((self.saved()[0],self.saved()[1]['speakers'],self.creates()),(first,'fallback',1))
        self.found=None;self.run_cli()
        self.assertEqual((len(self.runs),self.creates(),self.saved()[2]),(2,1,'completed'))

    def mode(self):return self.api.bodies[0]['generation_config']['transcription_config']['mode']

    def test_up_to_15_minutes_a_first_run_with_local_asks_for_labels_and_falls_back_to_them(self):
        self.options=self.LOCAL;self.found=BROKEN;said=self.run_cli()
        self.assertEqual(self.mode()['diarization_mode'],'speaker')
        self.assertIn(NOT_RUN,said);self.assertIn('화자 2',self.saved()[0])
        self.found=None;self.run_cli()
        self.assertEqual((self.saved()[2],self.creates()),('completed',1))

    def test_over_15_minutes_there_are_no_labels_to_ask_for(self):
        self.duration=901;self.options=self.LOCAL;self.found=BROKEN
        with self.assertRaisesRegex(ASRResponseError,'transcript is saved'):self.run_cli()
        self.assertNotIn('diarization_mode',self.mode())
        self.assertEqual(self.creates(),1)

    def test_a_response_stored_without_labels_is_still_used(self):
        self.options=self.LOCAL
        with patch.object(gemini,'DIARIZE_MAX_SECONDS',0):self.run_cli()      # as earlier versions sent it
        self.options={'provider_options':{**self.LOCAL['provider_options'],'local':{'diarizer':'nemotron-3'}}}
        self.run_cli()
        self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(1,2,'completed'))


class DagloCli(Cli):
    engine=D.MODEL
    TURNS=FOUND
    LOCAL={'provider_options':{'daglo':{'diarizer':'local'}}}

    def setUp(self):
        super().setUp()
        self.daglo=D.Api();self.addCleanup(self.daglo.close)

    def run_cli(self,*extra):
        with patch.object(daglo,'credential',return_value=D.TOKEN),patch.object(daglo,'URL',self.daglo.url),\
             patch.object(daglo,'POLL_SECONDS',0.01),patch.object(daglo,'READ_BACKOFF',(0,0)):
            return super().run_cli(*extra)

    def creates(self):return len(self.daglo.uploads)

    def old_local_job(self,stop=None):
        """A response stored by a version that asked Daglo for no labels when local was chosen."""
        def without(options,speakers):return {'language':daglo.language_code(options)}
        prepare=daglo.prepare
        def quiet(*args):
            adapter=prepare(*args);adapter.builtin=False;return adapter
        self.options=self.LOCAL
        with patch.object(daglo,'cache_identity',without),patch.object(daglo,'prepare',quiet):
            if stop:
                with self.assertRaises(type(stop)):self.run_cli()
            else:self.run_cli()


class DagloLocalTests(DagloCli):
    def test_local_asks_for_labels_and_falls_back_to_them(self):
        self.options=self.LOCAL;self.found=BROKEN;said=self.run_cli()
        self.assertIn(b'speakerDiarization',self.daglo.uploads[0])
        for part in (NOT_RUN,'Daglo'):self.assertIn(part,said)
        self.assertNotIn('믿기 어렵',said)
        self.assertEqual((self.saved()[1]['speakers'],self.saved()[2]),('fallback','completed'))
        self.found=None;self.run_cli()
        self.assertIn('화자 3',self.saved()[0]);self.assertEqual(self.creates(),1)
        self.options={'provider_options':None};self.run_cli()
        self.assertNotIn('화자 3',self.saved()[0]);self.assertEqual(self.creates(),1)

    def test_a_response_stored_without_labels_is_still_used(self):
        self.old_local_job()
        self.assertNotIn(b'speakerDiarization',self.daglo.uploads[0])
        self.options={'provider_options':{**self.LOCAL['provider_options'],'local':{'diarizer':'nemotron-3'}}}
        self.run_cli()
        self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(1,2,'completed'))

    def test_a_request_left_unfinished_without_labels_is_resumed(self):
        self.daglo.statuses=['transcribing']*1000
        self.options=self.LOCAL
        with patch.object(daglo,'cache_identity',lambda options,speakers:{'language':'ko-KR'}),\
             patch.object(daglo,'POLL_SECONDS',0.01):
            self.options={**self.LOCAL,'request_timeout_seconds':0.05}
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_cli()
        self.daglo.statuses=[];self.options=self.LOCAL;self.run_cli()
        self.assertEqual(self.creates(),1)

    def test_discarding_an_unfinished_request_starts_a_labelled_one_in_its_own_place(self):
        self.daglo.statuses=['transcribing']*1000
        with patch.object(daglo,'cache_identity',lambda options,speakers:{'language':'ko-KR'}):
            self.options={**self.LOCAL,'request_timeout_seconds':0.05}
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_cli()
        self.daglo.statuses=[];self.options=self.LOCAL;self.run_cli('--discard-pending')
        self.assertEqual(self.creates(),2)
        kept=[json.loads((p.parent/'source.json').read_text())['contract']['options']
              for p in self.config.TRANSCRIPT_PATH.glob('.asr-cache/*/0.json')]
        self.assertEqual(kept,[{'language':'ko-KR','speakers':'builtin'}])

    def test_an_old_unlabelled_response_has_no_fallback(self):
        self.found=BROKEN
        self.old_local_job(stop=ASRResponseError())
        with self.assertRaisesRegex(ASRResponseError,'transcript is saved'):self.run_cli()
        self.assertEqual(self.creates(),1)


if __name__=='__main__':unittest.main()
