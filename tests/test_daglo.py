"""Daglo asynchronous file transcription against a local HTTP mock. No network."""
from array import array
import contextlib,io,json,tempfile,threading,unittest,wave
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from src.core.speech import daglo
from src.core.speech.adapters import ASRResponseError,policy,single_request

MODEL='daglo/stt-async'
TOKEN='fixture-token'


def at(ms):return {'seconds':str(ms//1000),'nanos':ms%1000*1000000}


def said(text,speaker,start):
    word={'word':text,'startTime':at(start),'endTime':at(start+300),'segmentId':'1'}
    if speaker is not None:word['speaker']=speaker
    return word


# As the live service sends them: the space leads the word and speakers are strings.
WORDS=[said('안녕하세요.','1',100),said(' 네,','2',1000),said(' 반갑습니다.','2',1400)]


class Api:
    """`answers['upload'|'poll']` overrides one call each: a status code or 'drop'."""
    def __init__(self):
        self.calls=[];self.uploads=[];self.answers={};self.statuses=[];self.words=WORDS;self.empty=False;self.message='refused by the mock'
        api=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def answer(self,code,body=None):
                data=b'' if body is None else json.dumps(body).encode()
                self.send_response(code);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def handle_one(self):
                data=self.rfile.read(int(self.headers.get('content-length') or 0))
                name='upload' if self.command=='POST' else 'poll'
                api.calls.append(name)
                assert self.headers['authorization']=='Bearer '+TOKEN
                if name=='upload':api.uploads.append(data)
                queued=api.answers.get(name)
                forced=queued.pop(0) if queued else None
                if forced=='drop':self.close_connection=True;return
                if forced:return self.answer(forced,{'error':api.message})
                if name=='upload':return self.answer(200,{'rid':f'rid{len(api.uploads)}'})
                status=api.statuses.pop(0) if api.statuses else 'transcribed'
                if status=='transcribed' and api.empty:return self.answer(204)
                body={'rid':self.path.split('/')[-1],'status':status,'progress':50}
                if status=='transcribed':
                    wanted=b'speakerDiarization' in api.uploads[-1] if api.uploads else True
                    words=[w if wanted else {k:v for k,v in w.items() if k!='speaker'} for w in api.words]
                    body['sttResults']=[{'transcript':''.join(w['word'] for w in words),'words':words}]
                return self.answer(200,body)
            do_GET=do_POST=handle_one
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.url=f'http://127.0.0.1:{self.server.server_port}/stt/v1/async/transcripts'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def close(self):self.server.shutdown();self.server.server_close()

    def config(self,index=-1):
        """The sttConfig field of an upload."""
        part=self.uploads[index].split(b'name="sttConfig"')[1]
        return json.loads(part.split(b'\r\n\r\n',1)[1].split(b'\r\n--',1)[0])


def recording(path,seconds=2):
    with wave.open(str(path),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000);out.writeframes(array('h',[1]*16000*seconds).tobytes())


class Case(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.folder=Path(temporary.name)
        self.source=self.folder/'meeting.wav';recording(self.source)
        self.output=io.StringIO()
        self.config=type('Config',(),{'TRANSCRIPT_PATH':self.folder/'out'})
        self.api=Api();self.addCleanup(self.api.close)

    def mocked(self,duration=None):
        patches=[patch.object(daglo,'credential',return_value=TOKEN),patch.object(daglo,'URL',self.api.url),
                 patch.object(daglo,'POLL_SECONDS',0.01),patch.object(daglo,'READ_BACKOFF',(0,0)),
                 contextlib.redirect_stdout(self.output)]
        if duration:patches.append(patch('src.core.speech.audio.get_audio_duration',return_value=duration))
        stack=contextlib.ExitStack()
        for item in patches:stack.enter_context(item)
        return stack

    def run_request(self,options=None,diarize=None,duration=None,refresh=False,source=None,**extra):
        options=dict(options or {})
        enabled=policy(MODEL,{**options,'diarize':diarize})[2]
        if diarize is not None:options['diarize']=diarize
        with self.mocked(duration):
            return single_request(self.config,source or self.source,MODEL,options,'daglo',enabled,True,refresh,**extra)

    def fails(self,pattern,**kwargs):
        with self.assertRaisesRegex(ASRResponseError,pattern) as caught:self.run_request(**kwargs)
        return str(caught.exception)

    def pending(self):return list((self.folder/'out/.asr-cache').glob('*/pending.json'))


class AdapterTests(Case):
    def adapter(self):return daglo.DagloAdapter(self.folder/'cache/key/pending.json',True)

    def test_one_upload_gives_words_with_times_and_speakers(self):
        adapter=self.adapter()
        with self.mocked():raw=adapter.request(self.source,MODEL,{},True)
        self.assertEqual([(w['text'],w['speaker_id'],w['start'],w['end']) for w in adapter.normalize(raw)['words']],
                         [('안녕하세요.','1',0.1,0.4),(' 네,','2',1.0,1.3),(' 반갑습니다.','2',1.4,1.7)])
        self.assertEqual((raw['rid'],len(self.api.uploads)),('rid1',1))

    def test_a_recorded_rid_is_resumed_and_an_unknown_upload_is_not_sent_again(self):
        self.api.answers['upload']=['drop']
        with self.mocked():
            for _ in range(2):
                with self.assertRaisesRegex(ASRResponseError,'may have been billed'):self.adapter().request(self.source,MODEL,{},True)
        self.assertEqual(len(self.api.uploads),1)
        self.adapter()._remember({'rid':'rid9'})
        with self.mocked():self.assertEqual(self.adapter().request(self.source,MODEL,{},True)['rid'],'rid9')
        self.assertEqual(len(self.api.uploads),1)


class RequestTests(Case):
    def test_words_become_labelled_paragraphs_with_times(self):
        result=self.run_request()
        self.assertEqual(str(result),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네, 반갑습니다.')
        self.assertEqual(result.asr_issues,[])
        self.assertEqual(self.api.config(),{'language':'ko-KR','speakerDiarization':{'enable':True}})
        self.assertIn(b'filename="meeting.wav"',self.api.uploads[0])
        self.assertEqual(self.pending(),[])

    def test_the_documented_trailing_spaces_give_the_same_text(self):
        self.api.words=[said('안녕하세요. ','1',100),said('네, ','2',1000),said('반갑습니다. ','2',1400)]
        self.assertEqual(str(self.run_request()),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네, 반갑습니다.')

    def test_language_is_sent_in_daglo_codes_and_an_unknown_one_is_refused(self):
        self.run_request({'language':'EN'})
        self.assertEqual(self.api.config()['language'],'en-US')
        self.fails('does not take language',options={'language':'sw'})
        self.assertEqual(len(self.api.uploads),1)

    def test_diarization_off_asks_for_none_and_shows_none(self):
        result=self.run_request(diarize=False)
        self.assertNotIn('화자',result);self.assertIn('반갑습니다',result)
        self.assertEqual(self.api.config(),{'language':'ko-KR'})

    def test_a_cached_rerun_makes_no_request_and_the_timeout_is_not_part_of_it(self):
        first=self.run_request();count=len(self.api.calls)
        self.assertEqual(str(self.run_request({'request_timeout_seconds':5})),str(first))
        self.assertEqual(len(self.api.calls),count)

    def test_labelled_words_serve_a_run_without_speakers_but_not_the_reverse(self):
        self.run_request()
        self.assertNotIn('화자',self.run_request(diarize=False))
        self.assertEqual(len(self.api.uploads),1)
        self.run_request({'language':'en'},diarize=False)
        self.run_request({'language':'en'})
        self.assertEqual(len(self.api.uploads),3)

    def test_no_speaker_labels_back_is_reported(self):
        self.api.words=[said('안녕하세요.',None,100)]
        result=self.run_request()
        self.assertEqual([i['code'] for i in result.asr_issues],['diarization_missing'])
        self.assertIn('no speaker labels came back',self.output.getvalue())

    def test_an_empty_result_is_an_error_and_is_not_paid_again(self):
        self.api.empty=True
        self.fails('No ASR text')
        self.fails('No ASR text')
        self.assertEqual(len(self.api.uploads),1)

    def test_every_upload_is_preceded_by_the_one_line_notice_and_nothing_else_is(self):
        def notices():return [line for line in self.output.getvalue().splitlines() if 'cannot be deleted' in line]
        self.api.answers['upload']=[400]
        self.fails('HTTP 400')
        self.assertEqual(len(notices()),1)
        self.run_request()
        self.assertEqual(len(notices()),2)
        self.assertLess(self.output.getvalue().rindex('cannot be deleted'),self.output.getvalue().rindex('Upload 100%'))
        self.assertIn('use it to improve the service',notices()[0])
        self.run_request();self.run_request(diarize=False)
        self.assertEqual(len(notices()),2)
        self.assertEqual(list((self.folder/'out').rglob('daglo-notice*')),[])


class RecoveryTests(Case):
    def test_an_unknown_upload_outcome_is_never_sent_again_on_its_own(self):
        for outcome in ('drop',500):
            with self.subTest(outcome=outcome):
                self.api.answers['upload']=[outcome];before=len(self.api.uploads)
                language={'language':'en' if outcome=='drop' else 'ja'}
                self.fails('may have been billed',options=language)
                self.fails('may have been billed.*--discard-pending',options=language)
                self.assertEqual(len(self.api.uploads),before+1)
                self.run_request(language,discard_pending=True)
                self.assertEqual(len(self.api.uploads),before+2)

    def test_a_stop_between_upload_and_recording_the_rid_says_it_may_be_billed(self):
        remember=daglo.DagloAdapter._remember
        def stopped(adapter,value):
            if 'rid' in value:raise KeyboardInterrupt
            remember(adapter,value)
        with patch.object(daglo.DagloAdapter,'_remember',stopped),self.assertRaises(KeyboardInterrupt):self.run_request()
        self.fails('may have been billed')
        self.assertEqual(len(self.api.uploads),1)

    def test_a_stop_while_waiting_resumes_the_same_rid(self):
        self.api.statuses=['transcribing']*1000
        self.fails('run the same command again to resume',options={'request_timeout_seconds':0.05})
        self.api.statuses=[]
        self.assertIn('화자 2',self.run_request())
        self.assertEqual(len(self.api.uploads),1)
        self.assertIn('Resuming Daglo request rid1',self.output.getvalue())

    def test_a_stop_after_the_result_was_saved_leaves_nothing_pending_on_the_next_run(self):
        with patch.object(daglo.DagloAdapter,'finish',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            self.run_request()
        count=len(self.api.calls);self.assertEqual(len(self.pending()),1)
        self.run_request()
        self.assertEqual((len(self.api.calls),self.pending()),(count,[]))

    def test_a_new_rid_may_answer_404_for_a_moment(self):
        self.api.answers['poll']=[404,404,404]
        self.assertIn('화자 2',self.run_request())

    def test_a_lasting_404_keeps_the_rid_and_never_uploads_again_on_its_own(self):
        with patch.object(daglo,'NOT_FOUND_LIMIT',3):
            self.api.answers['poll']=[404]*20
            self.fails('does not know request rid1.*--discard-pending')
            self.api.answers['poll']=[404]*20
            self.fails('does not know request rid1')
        self.assertEqual(len(self.api.uploads),1)

    def test_a_refused_upload_leaves_nothing_pending_and_429_is_sent_again(self):
        self.api.answers['upload']=[400]
        self.fails('HTTP 400: refused by the mock; not retried')
        self.assertEqual(self.pending(),[])
        self.api.answers['upload']=[429]
        self.run_request()
        self.assertEqual(len(self.api.uploads),3)

    def test_an_unreachable_service_is_not_an_unknown_outcome(self):
        with patch.object(daglo,'URL','http://127.0.0.1:9/none'),patch.object(self.api,'url','http://127.0.0.1:9/none'):
            self.fails('nothing was sent')
        self.run_request()
        self.assertEqual(len(self.api.uploads),1)

    def test_a_failed_transcription_of_ours_starts_over_on_the_next_run(self):
        self.api.statuses=['ai_requested','file_processing','transcript_error']
        self.fails('transcript_error.*sends the recording again')
        self.assertEqual((self.pending(),len(self.api.uploads)),([],1))

    def test_a_rejected_file_is_not_sent_again_until_the_pending_request_is_discarded(self):
        for number,status in enumerate(('input_error','file_error'),1):
            with self.subTest(status=status):
                language={'language':'en' if number==1 else 'ja'}
                self.api.statuses=[status]
                self.fails(f'{status}.*--discard-pending',options=language)
                before=len(self.api.calls)
                self.fails(f'{status}.*--discard-pending',options=language)
                self.assertEqual(len(self.api.calls),before)
                self.run_request(language,discard_pending=True)
                self.assertEqual(len(self.api.uploads),2*number)


    def test_reads_are_retried_and_a_refused_read_keeps_the_rid(self):
        self.api.answers['poll']=[503,429]
        self.assertIn('화자 2',self.run_request())
        self.api.answers['poll']=[401]
        self.fails('HTTP 401.*resume',options={'language':'en'})
        self.assertIn('화자 2',self.run_request({'language':'en'}))
        self.assertEqual(len(self.api.uploads),2)

    def test_the_token_is_never_shown_or_stored(self):
        self.api.message='bad token '+TOKEN
        self.api.answers['upload']=[401]
        self.assertNotIn(TOKEN,self.fails('HTTP 401'))
        self.api.words=[said('secret '+TOKEN,'1',100)]
        result=self.run_request()
        self.assertNotIn(TOKEN,str(result));self.assertNotIn(TOKEN,self.output.getvalue())
        for path in (self.folder/'out').rglob('*.json'):self.assertNotIn(TOKEN,path.read_text(encoding='utf-8'))


class MissingWordTests(Case):
    """Text the words do not account for is kept and reported, never dropped."""
    def raw(self,*results):
        return {'sttResults':[{'transcript':text,'words':words} for text,words in results]}

    def test_text_beyond_the_words_stays_in_the_transcript(self):
        adapter=daglo.DagloAdapter()
        for name,raw,text in (
            ('words stop short',self.raw(('첫 문장. 그리고 더.',[said('첫 문장.','1',0)])),'첫 문장. 그리고 더.'),
            ('a result without words',self.raw(('첫 문장.',[said('첫 문장.','1',0)]),('둘째 문장.',[])),'첫 문장. 둘째 문장.'),
            ('no words at all',self.raw(('둘째 문장.',[])),'둘째 문장.')):
            with self.subTest(name):
                self.assertEqual(adapter.normalize(raw)['text'].strip(),text)
                self.assertEqual([i['code'] for i in adapter.issues(raw)],['word_annotations_mismatch'])

    def test_words_that_cover_the_text_raise_nothing(self):
        for words in (WORDS,[said('안녕하세요. ','1',100),said('네, ','2',1000),said('반갑습니다. ','2',1400)]):
            self.assertEqual(daglo.DagloAdapter().issues(self.raw((''.join(w['word'] for w in words),words))),[])

    def test_the_engine_reports_it_on_the_result(self):
        from src.core.speech.transcribers import modern
        self.api.words=WORDS
        real=daglo.DagloAdapter.request
        def cut(adapter,*args):
            raw=real(adapter,*args);raw['sttResults'][0]['words']=raw['sttResults'][0]['words'][:1];return raw
        with self.mocked(),patch.object(daglo.DagloAdapter,'request',cut),\
             patch.object(modern,'stage',return_value={'options':{}}),patch.object(modern,'credential',return_value=TOKEN):
            result=modern.ModernTranscriber(self.config,MODEL).transcribe(str(self.source),return_timestamps=True)
        self.assertIn('반갑습니다',result)
        self.assertEqual([i['code'] for i in result.asr_issues],['word_annotations_mismatch'])


class AvailabilityTests(unittest.TestCase):
    def test_a_provider_chosen_for_another_model_does_not_block_the_engine(self):
        from src.core.speech.transcribers import modern
        for preferred in ('elevenlabs','soniox','daglo','gemini','auto'):
            for model in (MODEL,'google/gemini-transcribe-1'):
                with self.subTest(preferred=preferred,model=model),\
                     patch.object(modern,'stage',return_value={'provider':preferred,'options':{}}),\
                     patch.object(modern,'credential',return_value=TOKEN) as asked:
                    self.assertTrue(modern.ModernTranscriber(type('Config',(),{}),model).is_available())
                    asked.assert_called_with('daglo' if model==MODEL else 'gemini')


class LimitTests(Case):
    def test_four_hours_and_two_gigabytes_are_refused_before_anything_is_sent(self):
        self.fails('4 hour',duration=4*3600+1)
        with patch.object(daglo,'MAX_BYTES',10):self.fails('2 GB')
        self.assertEqual(self.api.calls,[])

    def test_a_type_daglo_does_not_take_is_converted_first(self):
        source=self.folder/'meeting.ogg';source.write_bytes(self.source.read_bytes())
        self.run_request(source=source,duration=2)
        self.assertIn(b'filename="audio.flac"',self.api.uploads[0])
        self.assertIn(b'fLaC',self.api.uploads[0])

    def test_no_key_and_unknown_settings_are_refused_before_anything_is_sent(self):
        with patch.object(daglo,'URL',self.api.url),patch.object(daglo,'credential',return_value=None),\
             contextlib.redirect_stdout(self.output),self.assertRaisesRegex(ASRResponseError,'DAGLO_API_KEY'):
            single_request(self.config,self.source,MODEL,{},'daglo',True,True)
        self.fails('provider_options.daglo',options={'provider_options':{'daglo':{'speakers':2}}})
        self.fails('builtin or local',options={'provider_options':{'daglo':{'diarizer':'other'}}})
        self.assertEqual(self.api.calls,[])

    def test_binding(self):
        self.assertEqual(policy(MODEL,{})[1:],('daglo',True))
        with self.assertRaises(ASRResponseError):policy(MODEL,{},'soniox')
        with self.assertRaises(ASRResponseError):policy('soniox/stt-async-v6',{},'daglo')


class LocalSpeakerTests(Case):
    LOCAL={'provider_options':{'daglo':{'diarizer':'local'}}}
    FOUND={'turns':[{'start':0,'end':0.9,'speaker':'a'},{'start':0.9,'end':2,'speaker':'b'}],'overlapping_turns':[]}

    def test_saved_words_take_local_speakers_without_a_second_upload(self):
        self.run_request()
        with patch('src.core.speech.local.diarization.check_diarization',side_effect=lambda options:{}),\
             patch('src.core.speech.local.diarization.diarize',return_value=self.FOUND) as heard:
            result=self.run_request(self.LOCAL)
        self.assertEqual(heard.call_count,1)
        self.assertEqual(len(self.api.uploads),1)
        self.assertEqual(str(result),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네, 반갑습니다.')

    def test_local_from_the_start_still_asks_daglo_for_its_speakers(self):
        with patch('src.core.speech.local.diarization.check_diarization',side_effect=lambda options:{}),\
             patch('src.core.speech.local.diarization.diarize',return_value=self.FOUND):
            self.assertIn('화자 2',self.run_request(self.LOCAL))
        # Same price, and they are what is left when this machine cannot separate the speakers.
        self.assertEqual(self.api.config(),{'language':'ko-KR','speakerDiarization':{'enable':True}})


class CliTests(Case):
    def cli(self):
        """(run one CLI transcription of the recording, replay job 1 offline, the transcript folder)."""
        from src.core.config.settings import Config
        from src.core.presentation.cli import create_argument_parser,process_single_video
        from src.core.providers import models
        from src.core.speech.transcribers import modern
        from src.core.speech import repair
        folder=self.folder
        config=type('TestConfig',(Config,),{'DB_PATH':folder/'jobs.db','TRANSCRIPT_PATH':folder/'out',
            'AUDIO_PATH':folder/'audio','VIDEO_PATH':folder/'video','TEMP_PATH':folder/'tmp','COPY_TO_DOWNLOADS':False})()
        config.TRANSCRIPT_PATH.mkdir()
        text=config.TRANSCRIPT_PATH/'meeting.txt'
        def run(*extra,settings=None,stop=None):
            args=create_argument_parser().parse_args([str(self.source),'--engine',MODEL,'--no-summary','--no-translate','--no-downloads',*extra])
            start=len(self.output.getvalue())
            with self.mocked(),patch.object(models,'settings',return_value={'stages':{'asr':{'provider':'auto','options':settings or {}}}}),\
                 patch.object(modern,'credential',return_value=TOKEN),\
                 patch('src.core.presentation.cli.notion.is_configured',return_value=False),\
                 patch('src.core.speech.local.diarization.check_diarization',side_effect=lambda options:{}),\
                 patch('src.core.speech.local.diarization.diarize',return_value=LocalSpeakerTests.FOUND,side_effect=stop):
                self.assertTrue(process_single_video(args.input,args,config))
            return self.output.getvalue()[start:]
        def replay():
            with patch.object(repair,'Config',config),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(repair.main(['1']),0)
            replayed=next(config.TRANSCRIPT_PATH.glob('*_job1_diarized.txt')).read_text(encoding='utf-8')
            record=next(config.TRANSCRIPT_PATH.glob('*_job1_diarized_asr_status.json')).read_text(encoding='utf-8')
            return replayed,json.loads(record)
        return run,replay,text

    def test_uploads_are_counted_for_each_setting_change_and_repair_replays(self):
        run,replay,text=self.cli()
        def count():return len(self.api.uploads)
        run();self.assertEqual(count(),1)
        self.assertIn('All requested tasks already completed',run());self.assertEqual(count(),1)
        run('--language','ko');self.assertEqual(count(),1)                       # the same request as the default
        run(settings={'diarize':False});self.assertEqual(count(),1)
        self.assertNotIn('화자',text.read_text(encoding='utf-8'))
        run();self.assertEqual(count(),1)
        self.assertIn('화자',text.read_text(encoding='utf-8'))
        run(settings={'provider_options':{'daglo':{'diarizer':'local'}}});self.assertEqual(count(),1)
        run();self.assertEqual(count(),1)
        run('--language','en');self.assertEqual(count(),2)
        run('--language','en','--force');self.assertEqual(count(),3)
        # Words heard without speakers cannot give Daglo's own: say so, and send only with --force.
        run('--language','ja',settings={'diarize':False});self.assertEqual(count(),4)
        self.assertIn('new Daglo request',run('--language','ja'));self.assertEqual(count(),4)
        run('--language','ja','--force');self.assertEqual(count(),5)
        self.assertIn('화자',text.read_text(encoding='utf-8'))
        self.assertIn('chunk0/2',replay()[0])
        self.assertEqual(count(),5)

    def test_a_forced_run_stopped_in_the_local_speaker_step_is_not_buried(self):
        run,_,text=self.cli();local={'provider_options':{'daglo':{'diarizer':'local'}}}
        run(settings=local)
        self.api.words=[{**word,'word':word['word'].replace('안녕','새안녕')} for word in WORDS]
        with self.assertRaises(KeyboardInterrupt):run('--force',settings=local,stop=KeyboardInterrupt())
        run(settings=local)
        self.assertIn('새안녕',text.read_text(encoding='utf-8'));self.assertEqual(len(self.api.uploads),2)

    def test_repair_replays_local_speakers_and_none_when_they_were_off(self):
        run,replay,_=self.cli()
        run(settings={'provider_options':{'daglo':{'diarizer':'local'}}})
        replayed,record=replay()
        self.assertIn('chunk0/b',replayed);self.assertEqual(record['issues'],[])
        run('--force',settings={'diarize':False})
        replayed,record=replay()
        self.assertNotIn('chunk0/',replayed);self.assertEqual(record['issues'],[])


if __name__=='__main__':unittest.main()
