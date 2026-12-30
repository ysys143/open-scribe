"""Reruns, repair and cache identity of the Gemini engines, against local mocks. No network, no models."""
import contextlib,io,json,sqlite3,subprocess,tempfile,unittest,wave
from pathlib import Path
from unittest.mock import patch

import test_gemini as T
from src.core.speech import gemini,repair
from src.core.speech.adapters import ASRResponseError,policy,single_request
from src.core.speech.local import diarization,runtime

LOCAL={'gemini':{'diarizer':'local'}}
OTHER={'gemini':{'diarizer':'local'},'local':{'diarizer':'nemotron-3'}}


def without_labels():
    """A local choice that asks Gemini for no labels, as over 15 minutes and as earlier versions did."""
    return patch.object(gemini,'asks_labels',lambda options,duration:not gemini.local_diarization(options))


class Requests(T.Case):
    """single_request against the mock server."""
    local=T.DiarizationChoiceTests.local
    TURNS=T.DiarizationChoiceTests.TURNS

    def paid(self,first,second,model=T.FILE,duration=None):
        server=self.mock(T.Api() if model==T.FILE else T.Live(translate=model==T.TRANSLATE))
        self.local()
        for options in (first,second):
            self.run_request(model,server,options,diarize=options.get('diarize'),duration=duration)
        return len(server.bodies) if model==T.FILE else len(server.audio)


class IdentityTests(Requests):
    N={'provider_options':None}

    def gemini_options(self,**values):return {'provider_options':{'gemini':values}}

    def test_language_case_does_not_pay_again(self):
        self.assertEqual(self.paid({**self.N,'language':'KO'},{**self.N,'language':'ko'}),1)

    def test_another_engines_options_do_not_pay_again(self):
        self.assertEqual(self.paid(self.N,{'provider_options':{'elevenlabs':{'no_verbatim':True}}}),1)

    def test_translated_audio_setting_does_not_pay_again_on_the_file_model(self):
        self.assertEqual(self.paid(self.N,self.gemini_options(save_translated_audio=True)),1)

    def test_live_ignores_the_speaker_choice_and_other_engines(self):
        quick=self.gemini_options(send_speed=20)
        other={'provider_options':{'gemini':{'send_speed':20,'diarizer':'local'},'elevenlabs':{'no_verbatim':True}}}
        self.assertEqual(self.paid(quick,other,model=T.LIVE),1)

    def test_turning_speakers_off_reuses_the_built_in_response(self):
        self.assertEqual(self.paid(self.N,{**self.N,'diarize':False}),1)

    def test_switching_to_local_reuses_the_built_in_words(self):
        server=self.mock(T.Api());self.local(found={**self.TURNS,'turns':[{'start':0,'end':60,'speaker':'a'}]})
        self.run_request(T.FILE,server,self.N)
        result=self.run_request(T.FILE,server,{'provider_options':LOCAL})
        self.assertEqual(len(server.bodies),1)
        self.assertNotIn('화자 2',result)          # the built-in second speaker is gone

    def test_a_broken_local_step_never_falls_back_to_the_built_in_labels(self):
        server=self.mock(T.Api());self.local()
        self.run_request(T.FILE,server,self.N)
        self.run_request(T.FILE,server,{'provider_options':LOCAL})
        for raw in self.leftovers('*/0.json'):
            contract=json.loads((raw.parent/'source.json').read_text())['contract']
            if contract['options'].get('speakers')!='builtin':self.assertNotIn('"speaker"',raw.read_text())

    def test_the_key_follows_what_is_sent(self):
        base={'language':None,'translation_target':'ko','provider_options':{'gemini':{'send_speed':20}}}
        for change in ({'language':'ko'},{'translation_target':'en'}):
            self.assertNotEqual(gemini.cache_identity(T.TRANSLATE,base,False),
                                gemini.cache_identity(T.TRANSLATE,{**base,**change},False),change)
        audio={**base,'provider_options':{'gemini':{'save_translated_audio':True}}}
        self.assertNotEqual(gemini.cache_identity(T.TRANSLATE,base,False),gemini.cache_identity(T.TRANSLATE,audio,False))
        self.assertNotEqual(gemini.cache_identity(T.FILE,self.N,True),gemini.cache_identity(T.FILE,self.N,False))
        # A target language is only sent by the translator.
        self.assertEqual(gemini.cache_identity(T.FILE,base,False),{})

    def test_unknown_gemini_option_is_refused_before_upload(self):
        for name in ('builtin_diarization','diariser'):
            server=self.mock(T.Api())
            with self.assertRaisesRegex(ASRResponseError,name+'.*diarizer, save_translated_audio, send_speed'):
                self.run_request(T.FILE,server,self.gemini_options(**{name:True}))
            self.assertEqual(server.calls,[])

    def test_the_15_minute_rule_is_for_the_file_model_only(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(gemini.speakers_for(T.LIVE,{'diarize':True},True,901))
            self.assertTrue(gemini.speakers_for(T.FILE,{},True,900.0))
            self.assertFalse(gemini.speakers_for(T.FILE,{},True,900.001))

    def test_the_duration_of_one_file_does_not_move_between_runs(self):
        from src.core.speech.audio import get_audio_duration
        path=self.folder/'quarter.wav'
        with wave.open(str(path),'wb') as out:
            out.setnchannels(1);out.setsampwidth(2);out.setframerate(8000);out.writeframes(bytes(2*8000*900))
        self.assertEqual({get_audio_duration(str(path)) for _ in range(3)},{900.0})


class LocalStepTests(Requests):
    def test_words_without_times_are_recorded(self):
        server=self.mock(T.Api());self.local()
        with patch.object(gemini,'_milliseconds',return_value=None):
            result=self.run_request(T.FILE,server,{'provider_options':LOCAL})
        self.assertIn('speaker_times_missing',[i['code'] for i in result.asr_issues])

    def test_a_diarizer_result_without_the_used_channel_count_is_read(self):
        server=self.mock(T.Api());self.local(found={'turns':self.TURNS['turns'],'channels':8})
        self.assertIn('화자 2',self.run_request(T.FILE,server,{'provider_options':LOCAL}))

    def test_force_separates_speakers_again(self):
        server=self.mock(T.Api());run=self.local()
        self.run_request(T.FILE,server,{'provider_options':LOCAL},refresh=True)
        self.assertTrue(run.call_args.kwargs['refresh'])

    def test_a_new_response_drops_the_speakers_of_the_old_one(self):
        server=self.mock(T.Api());self.local(found=[self.TURNS,RuntimeError('worker died')])
        patcher=without_labels();patcher.start();self.addCleanup(patcher.stop)
        self.run_request(T.FILE,server,{'provider_options':LOCAL})
        with self.assertRaisesRegex(ASRResponseError,'without --force'):
            self.run_request(T.FILE,server,{'provider_options':LOCAL},refresh=True)
        self.assertEqual(self.leftovers('*/local-speakers.json'),[])


class Cli(unittest.TestCase):
    """`scr FILE --engine google/...` twice and more over one database, counting paid requests."""
    engine=T.FILE
    TURNS=T.DiarizationChoiceTests.TURNS

    def setUp(self):
        from src.core.config.settings import Config
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.folder=Path(temporary.name);self.audio=self.folder/'meeting.wav';T.speech(self.audio,4)
        self.config=type('TestConfig',(Config,),{'DB_PATH':self.folder/'jobs.db','TRANSCRIPT_PATH':self.folder/'out',
            'AUDIO_PATH':self.folder/'audio','VIDEO_PATH':self.folder/'video','TEMP_PATH':self.folder/'tmp'})()
        self.config.TRANSCRIPT_PATH.mkdir()
        self.api=T.Api();self.addCleanup(self.api.close)
        self.options={'provider_options':None};self.duration=4
        self.found=None;self.notion=False
        for patcher in (patch.object(diarization,'check_diarization'),
                        patch.object(diarization,'diarize',side_effect=self.diarizer)):
            patcher.start();self.addCleanup(patcher.stop)
        self.runs=[]

    def diarizer(self,audio,options=None,cache_dir=None,refresh=False):
        self.runs.append(diarization.diarization_options(options)['diarizer'])
        if self.found:raise self.found
        return self.TURNS

    def run_cli(self,*extra):
        from src.core.presentation.cli import create_argument_parser,process_single_video
        from src.core.providers import models
        from src.core.speech.transcribers import modern
        args=create_argument_parser().parse_args([str(self.audio),'--engine',self.engine,'--no-summary','--no-translate',
                                                  '--no-downloads',*extra])
        settings={'stages':{'asr':{'provider':'auto','options':self.options}}}
        said=io.StringIO()
        with patch.object(models,'settings',return_value=settings),patch.object(modern,'credential',return_value='fixture'),\
             patch.object(gemini,'credential',return_value='fixture'),patch.object(gemini,'POLL_SECONDS',0.01),\
             patch.object(gemini,'BASE_URL',self.api.url+'/v1beta'),patch.object(gemini,'UPLOAD_URL',self.api.url+'/upload/v1beta/files'),\
             patch('src.core.speech.audio.get_audio_duration',return_value=self.duration),\
             patch.object(modern,'get_audio_duration',return_value=self.duration),\
             patch('src.core.presentation.cli.notion.is_configured',return_value=self.notion),contextlib.redirect_stdout(said):
            self.ok=process_single_video(args.input,args,self.config)
        return said.getvalue()

    def saved(self):
        with sqlite3.connect(self.config.DB_PATH) as db:
            path,status=db.execute('SELECT transcript_path,status FROM transcription_jobs').fetchone()
        record=json.loads(Path(path).with_name(Path(path).stem+'_asr_status.json').read_text(encoding='utf-8'))
        return Path(path).read_text(encoding='utf-8'),record,status

    def repair(self):
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET summary_completed=1')
        self.config.COPY_TO_DOWNLOADS=False
        with patch.object(repair,'Config',self.config),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(repair.main(['1']),0)
        return self.saved()

    def creates(self):return len(self.api.bodies)

    def stored_without_labels(self):
        patcher=without_labels();patcher.start();self.addCleanup(patcher.stop)


class CliSpeakerTests(Cli):
    def test_following_the_long_recording_advice_adds_speakers_without_paying(self):
        self.duration=901
        self.assertIn('NO speakers',self.run_cli())
        text,record,status=self.saved()
        self.assertEqual((record['notes'],record['issues'],status),([{'code':'speakers_skipped_over_15_minutes'}],[],'completed'))
        self.assertIn('15분',self.run_cli())                       # said again from the saved record
        self.options={'provider_options':LOCAL}
        self.run_cli()
        text,record,status=self.saved()
        self.assertIn('화자 2',text);self.assertNotIn('notes',record)
        self.assertEqual((self.creates(),status,self.ok),(1,'completed',True))

    def test_another_local_diarizer_reruns_only_the_speaker_step(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        self.options={'provider_options':OTHER};self.run_cli()
        self.run_cli()                                             # nothing left to do
        self.assertEqual((self.creates(),self.runs),(1,['community-1','nemotron-3']))

    def test_turning_speakers_off_and_to_local_needs_no_request(self):
        self.run_cli();self.assertIn('화자',self.saved()[0])
        self.options={'provider_options':None,'diarize':False};self.run_cli()
        self.assertNotIn('화자',self.saved()[0])
        self.options={'provider_options':LOCAL};self.run_cli()
        self.assertIn('화자 2',self.saved()[0])
        self.assertEqual(self.creates(),1)

    def test_labels_only_gemini_can_give_wait_for_force(self):
        self.stored_without_labels()
        self.options={'provider_options':LOCAL};self.run_cli()
        before=self.saved()[0]
        self.options={'provider_options':None}
        self.assertIn('--force',self.run_cli())
        self.assertEqual((self.saved()[0],self.saved()[2],self.creates(),self.ok),(before,'completed',1,True))
        self.run_cli('--force');self.assertEqual(self.creates(),2)

    def test_a_kept_summary_survives_a_speaker_change(self):
        self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute("UPDATE transcription_jobs SET summary='kept',summary_completed=1")
        self.options={'provider_options':LOCAL};self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:
            self.assertEqual(db.execute('SELECT summary FROM transcription_jobs').fetchone(),('kept',))

    def test_local_failure_after_force_says_without_force_and_that_rerun_is_free(self):
        self.stored_without_labels()
        self.options={'provider_options':LOCAL};self.run_cli()
        self.found=RuntimeError('worker died')
        with self.assertRaisesRegex(ASRResponseError,'same command again without --force'):self.run_cli('--force')
        self.found=None;self.runs.clear()
        self.run_cli()
        self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(2,1,'completed'))

    def test_first_run_local_failure_is_repeated_for_free(self):
        self.stored_without_labels()
        self.options={'provider_options':LOCAL};self.found=RuntimeError('worker died')
        with self.assertRaisesRegex(ASRResponseError,'run the same command again to repeat'):self.run_cli()
        self.found=None;self.run_cli()
        self.assertEqual((self.creates(),self.saved()[2]),(1,'completed'))


class OverwriteTests(Cli):
    """A speaker-only rerun writes over files a person may have edited."""
    def everything(self,folder):return [p.read_text(encoding='utf-8') for p in folder.iterdir() if p.is_file()]

    def edit(self,path,line):
        with path.open('a',encoding='utf-8') as stream:stream.write('\n'+line)

    def test_an_edited_transcript_survives_a_rerun_after_repair(self):
        out=self.config.TRANSCRIPT_PATH
        self.options={'provider_options':LOCAL};self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET url=?',(str(self.audio),))
        self.repair()                                  # the job now points at the repaired file
        self.edit(out/'meeting.txt','my first note')
        self.edit(out/'meeting_diarization.json',' ')
        evidence=(out/'meeting_diarization.json').read_text(encoding='utf-8')
        self.options={'provider_options':OTHER};self.run_cli()
        self.assertTrue(any('my first note' in text for text in self.everything(out)))
        self.assertIn(evidence,self.everything(out))

    def test_every_edit_is_kept_and_unchanged_files_leave_no_copy(self):
        self.stored_without_labels()
        out=self.config.TRANSCRIPT_PATH
        self.config.DOWNLOADS_PATH=self.folder/'downloads'
        self.options={'provider_options':LOCAL};self.run_cli('--downloads')
        for note,options in (('first note',{'provider_options':LOCAL,'diarize':False}),('second note',{'provider_options':LOCAL}),
                             ('third note',{'provider_options':LOCAL,'diarize':False})):
            self.edit(out/'meeting.txt',note);self.edit(self.config.DOWNLOADS_PATH/'meeting.txt','downloaded '+note)
            self.options=options;self.run_cli('--downloads')
        for folder,prefix in ((out,''),(self.config.DOWNLOADS_PATH,'downloaded ')):
            kept=self.everything(folder)
            for note in ('first note','second note','third note'):self.assertTrue(any(prefix+note in text for text in kept),prefix+note)
        before=sorted(out.glob('*_before_*'))
        self.options={'provider_options':None};self.run_cli()     # needs a paid request: nothing is written
        self.assertEqual(sorted(out.glob('*_before_*')),before)


class NotionCli(Cli):
    """The page made before the speakers changed is left alone, without paying for keywords again and again."""
    def setUp(self):
        super().setUp()
        self.notion=True;self.keywords=[];self.saves=[];self.summaries=[]
        def save(**page):
            self.saves.append(page)
            state=page['state_path'];content=str(page['transcript'])
            if state.exists():return 'page' if state.read_text(encoding='utf-8')==content else None
            state.write_text(content,encoding='utf-8');return 'page'
        def summarize(text,verbose=False):
            self.summaries.append(text);return 'summary'
        for patcher in (patch('src.core.postprocess.keywords.extract_keywords',side_effect=lambda text:self.keywords.append(text) or ['k']),
                        patch('src.integrations.notion.save_to_notion',side_effect=save),
                        patch('src.core.presentation.cli.generate_summary',side_effect=summarize)):
            patcher.start();self.addCleanup(patcher.stop)

    def calls(self):return len(self.keywords),len(self.saves),len(self.summaries)

    def change_speakers(self,*extra):
        self.options={'provider_options':LOCAL};self.run_cli(*extra)
        self.assertEqual((self.ok,self.saved()[2]),(True,'completed'))
        self.options={'provider_options':LOCAL,'diarize':False}
        return self.run_cli(*extra)


class NotionTests(NotionCli):
    def test_a_speaker_change_leaves_the_page_and_ends_completed(self):
        said=self.change_speakers('--summary')
        self.assertIn('Notion',said);self.assertIn('이전 화자',said)
        self.assertEqual((self.saved()[2],self.ok),('completed',True))
        for _ in range(3):self.run_cli('--summary')
        self.assertEqual(self.calls(),(1,1,1))

    def test_a_job_left_partial_stays_quiet_too(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        self.TURNS={**self.TURNS,'channels':2,'channels_used':2}
        self.options={'provider_options':OTHER}
        for _ in range(3):self.run_cli()
        self.assertEqual((self.saved()[2],self.calls()),('partial',(1,1,0)))

    def test_work_asked_for_later_does_not_start_the_keyword_calls(self):
        self.change_speakers()
        for _ in range(3):self.run_cli('--summary')                # a summary that was never made
        self.assertEqual((self.calls(),self.saved()[2]),((1,1,1),'completed'))


class RepairTests(Cli):
    def failed_local_step(self):
        self.stored_without_labels()
        self.options={'provider_options':LOCAL};self.found=RuntimeError('worker died')
        with self.assertRaises(ASRResponseError):self.run_cli()
        self.found=None
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET url=?',(str(self.audio),))

    def test_repair_after_a_failed_local_step_says_speakers_are_missing(self):
        self.failed_local_step()
        text,record,status=self.repair()
        self.assertEqual(([i['code'] for i in record['issues']],status),(['diarization_missing'],'partial'))
        self.run_cli()
        self.assertIn('화자 2',self.saved()[0]);self.assertEqual((self.creates(),self.saved()[2]),(1,'completed'))

    def test_repair_with_a_missing_or_broken_speaker_file_says_so(self):
        for damage in (Path.unlink,lambda path:path.write_text('{"no":1}'),lambda path:path.write_text('{')):
            self.setUp()
            self.options={'provider_options':LOCAL};self.run_cli()
            damage(next(self.config.TRANSCRIPT_PATH.glob('.asr-cache/*/local-speakers.json')))
            text,record,status=self.repair()
            self.assertEqual(([i['code'] for i in record['issues']],status),(['diarization_missing'],'partial'))
            self.run_cli()                                         # an ordinary run does the missing step
            self.assertIn('화자 2',self.saved()[0]);self.assertEqual((self.creates(),self.saved()[2]),(1,'completed'))
            self.api.bodies.clear()

    def test_repair_does_not_bring_back_speakers_that_were_turned_off(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        self.options={'provider_options':LOCAL,'diarize':False};self.run_cli()
        text,record,status=self.repair()
        self.assertEqual(text,'[00:00] 안녕하세요. 네, 반갑습니다.')
        self.assertEqual((record['issues'],status),([],'completed'))

    def test_repair_tells_a_long_recording_from_a_failed_local_step(self):
        self.duration=901;self.run_cli()
        text,record,status=self.repair()
        self.assertEqual((record['notes'],record['issues'],status),([{'code':'speakers_skipped_over_15_minutes'}],[],'completed'))

    def test_repair_keeps_the_language_of_the_record(self):
        self.options={'provider_options':None,'language':'ko'};self.run_cli()
        self.assertEqual(self.repair()[1]['language'],'ko')


class LocalEngineWarningTests(unittest.TestCase):
    """Doubts an on-device engine had about its own transcript stay with the result."""
    def run_local(self,folder,worker):
        from src.core.speech.local import chunks
        source=folder/'input.m4a';source.write_bytes(b'fixture')
        config=type('Config',(),{'TRANSCRIPT_PATH':folder/'out'})
        with patch.object(runtime,'ready',return_value={}),patch.object(runtime,'run_worker',worker), \
             patch.object(diarization,'decode_audio'),patch.object(chunks,'quiet_chunks',return_value=[]), \
             patch.object(runtime,'worker_limit',return_value=7), \
             patch('src.core.speech.audio.get_audio_duration',return_value=2), \
             contextlib.redirect_stdout(io.StringIO()) as said:
            result=single_request(config,source,'local/whisper-large-v3-turbo',{'diarize':False},'local',False,True)
        return result,said.getvalue()

    def test_language_and_untimed_warnings_are_stored_and_said_again(self):
        def worker(name,argv,request,timeout=None):
            return {'text':' hi there','words':[{'word':' hi','start':0,'end':1}],'language_warning':'mixed','language':'ko'}
        with tempfile.TemporaryDirectory() as temporary:
            folder=Path(temporary)
            first,said=self.run_local(folder,worker);second,again=self.run_local(folder,None)
        for result,output in ((first,said),(second,again)):
            self.assertEqual([i['code'] for i in result.asr_issues],['language_mixed','untimed_text'])
            self.assertIn('more than one language',output)


class SurvivorTests(unittest.TestCase):
    def test_the_diarizer_runtime_is_part_of_its_cache_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            audio=Path(temporary)/'a.wav';audio.write_bytes(b'x')
            with patch.object(diarization,'check_diarization',return_value=diarization.diarization_options({})), \
                 patch.object(diarization,'_worker_result',return_value={'turns':[]}) as run:
                for code in ('one','one','two'):
                    with patch.object(runtime,'result_fingerprint',return_value=code):
                        diarization.diarize(audio,{},cache_dir=temporary)
        self.assertEqual(run.call_count,2)

    def chosen(self,engine,provider):
        from src.core.speech.transcribers import modern
        with patch.object(modern,'stage',return_value={'options':{},'provider':provider}), \
             patch.object(modern,'get_audio_duration',return_value=10), \
             patch.object(modern.ModernTranscriber,'validate_audio_file',return_value=True), \
             patch('src.core.speech.adapters.single_request') as sent:
            modern.ModernTranscriber(type('Config',(),{}),engine).transcribe('input.m4a')
        return sent.call_args.args[4]

    def test_the_provider_in_settings_is_used_where_the_engine_allows_it(self):
        self.assertEqual(self.chosen('elevenlabs/scribe-v2','elevenlabs'),'elevenlabs')
        self.assertEqual(self.chosen(T.FILE,'openrouter'),'gemini')
        self.assertEqual(self.chosen('local/tinyasr','openrouter'),'local')

    def test_a_failed_hub_install_leaves_the_copied_model_current(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);source=root/'model';source.mkdir();(source/'config.yaml').write_text('a')
            with patch.dict('os.environ',{'OPEN_SCRIBE_LOCAL_HOME':str(root/'home')}), \
                 patch.object(runtime,'_python_environment',return_value='py'),contextlib.redirect_stdout(io.StringIO()):
                runtime.setup(runtime.DIARIZE,source_directory=str(source))
                with patch.object(runtime,'_snapshot',side_effect=subprocess.CalledProcessError(1,'fetch')), \
                     self.assertRaises(runtime.LocalRuntimeError):
                    runtime.setup(runtime.DIARIZE)
                runtime.ready(runtime.DIARIZE)
                # A successful one replaces it: the copy's checksum no longer describes the model in use.
                with patch.object(runtime,'_snapshot'):runtime.setup(runtime.DIARIZE)
                self.assertEqual(list((root/'home').rglob('model.sha256')),[])
                runtime.ready(runtime.DIARIZE)


if __name__=='__main__':unittest.main()
