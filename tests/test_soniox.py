import contextlib,io,json,os,re,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from src.core.speech import soniox
from src.core.speech.adapters import ASRResponseError,assemble,policy,single_request

MODEL='soniox/stt-async-v6'


def token(text,speaker,start):return {'text':text,'speaker':speaker,'start_ms':start,'end_ms':start+100}


TRANSCRIPT={'id':'t1','text':'안녕하세요. 네 반갑습니다.','tokens':[
    token('안녕','1',0),token('하세요','1',200),token('.','1',300),
    token(' 네','2',1000),token(' 반갑','2',1200),token('습니다','2',1400),token('.','2',1500)]}


class Server:
    def __init__(self,statuses=('completed',),create=201):
        self.calls=[];self.statuses=list(statuses);self.create=create;self.bodies=[];self.listed=[];self.made=0
    def __call__(self,request):
        call=request.method+' '+request.url.path.removeprefix('/v1')
        self.calls.append(call)
        assert request.headers['authorization']=='Bearer fixture'
        if call=='POST /files':return httpx.Response(201,json={'id':'f1'})
        if call=='POST /transcriptions':
            self.bodies.append(json.loads(request.content));self.made+=1
            return httpx.Response(self.create,json={'id':f't{self.made}'})  # ids are never reused
        if call=='GET /transcriptions':return httpx.Response(200,json={'transcriptions':self.listed,'next_page_cursor':None})
        if re.fullmatch(r'GET /transcriptions/t\d+',call):
            status=self.statuses.pop(0)
            if isinstance(status,int):return httpx.Response(status)
            return httpx.Response(200,json={'status':status,'error_type':'x','error_message':'bad audio'})
        if call.endswith('/transcript'):return httpx.Response(200,json=TRANSCRIPT)
        return httpx.Response(204)


class SonioxTests(unittest.TestCase):
    def run_request(self,server,directory,options=None,diarize=True,refresh=False,duration=60,**extra):
        source=Path(directory)/'input.m4a';source.write_bytes(b'fixture')
        config=type('Config',(),{'TRANSCRIPT_PATH':Path(directory)/'out'})
        real=httpx.Client
        with patch.object(soniox,'credential',return_value='fixture'),\
             patch.object(soniox.httpx,'Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(server),**kw)),\
             patch.object(soniox.time,'sleep'),\
             patch('src.core.speech.audio.get_audio_duration',return_value=duration),\
             contextlib.redirect_stdout(io.StringIO()):
            return single_request(config,source,MODEL,options or {},'soniox',diarize,True,refresh,**extra)

    def test_speaker_turns_keep_subword_spacing(self):
        server=Server(['queued','processing','completed'])
        with tempfile.TemporaryDirectory() as d:
            result=self.run_request(server,d,{'language':'KO'})
        self.assertEqual(str(result),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네 반갑습니다.')
        self.assertEqual(server.bodies,[{'model':'stt-async-v6','file_id':'f1','enable_speaker_diarization':True,
                                        'enable_language_identification':True,'language_hints':['ko']}])
        self.assertEqual(server.calls[-2:],['DELETE /transcriptions/t1','DELETE /files/f1'])

    def test_request_stays_within_the_shared_contract(self):
        contract=json.loads((Path(__file__).resolve().parents[1]/'contracts/soniox/contract.json').read_text(encoding='utf-8'))
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            self.run_request(server,d,{'language':'ko','translation_target':'en'})
        body=server.bodies[0]
        self.assertLessEqual(set(body),set(contract['request']['file']))
        self.assertEqual(body['translation'],{'type':contract['request']['translation']['type'],
                                              contract['request']['translation']['target_field']:'en'})

    def test_diarization_off_returns_plain_text(self):
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            result=self.run_request(server,d,diarize=False)
        self.assertNotIn('화자',result);self.assertIn(TRANSCRIPT['text'],result)
        self.assertFalse(server.bodies[0]['enable_speaker_diarization'])

    def test_cached_rerun_makes_no_request(self):
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            first=self.run_request(server,d);count=len(server.calls)
            second=self.run_request(server,d)
        self.assertEqual(first,second);self.assertEqual(len(server.calls),count)

    def test_interrupted_poll_resumes_same_job(self):
        server=Server([503,503,503,'completed'])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(server,d)
            self.assertFalse(any(c.startswith('DELETE') for c in server.calls))
            self.run_request(server,d,{'request_timeout_seconds':3600})
        self.assertEqual(server.calls.count('POST /transcriptions'),1)
        self.assertEqual(server.calls.count('POST /files'),1)

    def test_failed_job_is_cleaned_up(self):
        server=Server(['error','completed'])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'bad audio'):self.run_request(server,d)
            self.assertIn('DELETE /files/f1',server.calls)
            self.run_request(server,d)
        self.assertEqual(server.calls.count('POST /transcriptions'),2)

    def test_rejected_create_is_not_retried_and_deletes_upload(self):
        server=Server(create=402)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'HTTP 402'):self.run_request(server,d)
        self.assertEqual(server.calls,['POST /files','POST /transcriptions','DELETE /files/f1'])

    def test_rate_limited_post_is_sent_again_with_the_whole_file(self):
        server=Server();bodies=[];inner=server.__call__
        def limited(request):
            if request.url.path.endswith('/files') and request.method=='POST':
                bodies.append(request.read())
                if len(bodies)==1:return httpx.Response(429,headers={'retry-after':'0'})
            return inner(request)
        with tempfile.TemporaryDirectory() as d:
            self.run_request(limited,d)
        self.assertEqual(len(bodies),2)
        self.assertTrue(all(b'fixture' in body for body in bodies))

    def test_duration_limit_and_binding(self):
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'300 minute'):self.run_request(server,d,duration=18001)
        self.assertEqual(server.calls,[])
        self.assertEqual(policy(MODEL,{})[1:],('soniox',True))
        with self.assertRaises(ASRResponseError):policy(MODEL,{},'openrouter')
        with self.assertRaises(ASRResponseError):policy('openai/gpt-transcribe',{},'soniox')

    def test_repair_replay_from_cached_tokens(self):
        result=assemble([(0,TRANSCRIPT)],MODEL,soniox.SonioxAdapter())
        self.assertIn('chunk0/1: 안녕하세요.',result)


def intercept(server,matches,answer,times=1):
    """Answer the first `times` matching requests differently; everything else reaches the server."""
    left=[times]
    def handle(request):
        if left[0] and matches(request.method,request.url.path):
            left[0]-=1;return answer()
        return server(request)
    return handle


def stop():raise KeyboardInterrupt


class RemoteCleanupTests(unittest.TestCase):
    run_request=SonioxTests.run_request

    def test_forced_run_that_stopped_is_resumed_not_paid_again(self):
        server=Server(['completed',503,503,503,'completed'])
        with tempfile.TemporaryDirectory() as d:
            self.run_request(server,d)
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(server,d,refresh=True)
            self.run_request(server,d,refresh=True)
        self.assertEqual((server.calls.count('POST /files'),server.calls.count('POST /transcriptions')),(2,2))

    def test_copy_left_after_the_result_was_stored_is_removed(self):
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            with patch.object(soniox.SonioxAdapter,'finish',side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):self.run_request(server,d)
            self.assertNotIn('DELETE /files/f1',server.calls)
            self.run_request(server,d)
        self.assertEqual(server.calls.count('POST /files'),1)
        self.assertEqual(server.calls[-2:],['DELETE /transcriptions/t1','DELETE /files/f1'])

    def test_stop_during_create_does_not_upload_twice(self):
        server=Server()
        handler=intercept(server,lambda m,p:p.endswith('/transcriptions'),stop)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(KeyboardInterrupt):self.run_request(handler,d)
            self.run_request(handler,d)
        self.assertEqual(server.calls.count('POST /files'),1)

    def test_refused_deletion_is_tried_again_later(self):
        server=Server()
        handler=intercept(server,lambda m,p:m=='DELETE' and '/transcriptions/' in p,lambda:httpx.Response(409))
        with tempfile.TemporaryDirectory() as d:
            self.run_request(handler,d)
            self.assertIn('DELETE /files/f1',server.calls)  # the recording goes even when the job cannot
            self.assertNotIn('DELETE /transcriptions/t1',server.calls)
            self.run_request(handler,d)
            self.assertIn('DELETE /transcriptions/t1',server.calls)
            self.assertEqual(list((Path(d)/'out/.asr-cache/soniox-undeleted').glob('*.json')),[])

    def test_missing_job_also_removes_the_upload(self):
        server=Server([404])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'no longer exists'):self.run_request(server,d)
        self.assertIn('DELETE /files/f1',server.calls)

    def test_unreadable_responses_keep_the_remote_job(self):
        for path,body in (('/transcriptions/t1',['not','an','object']),('/transcript',{'error':'x'})):
            with self.subTest(path),tempfile.TemporaryDirectory() as d:
                server=Server(['completed','completed'])
                handler=intercept(server,lambda m,p:m=='GET' and p.endswith(path),lambda:httpx.Response(200,json=body))
                with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(handler,d)
                self.assertFalse(any(c.startswith('DELETE') for c in server.calls))
                self.assertIn('화자 1',self.run_request(handler,d))
                self.assertEqual(server.calls.count('POST /transcriptions'),1)

    def test_create_with_no_answer_adopts_the_job_soniox_made(self):
        server=Server()
        def lost():raise httpx.ReadError('lost')
        handler=intercept(server,lambda m,p:m=='POST' and p.endswith('/transcriptions'),lost)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(handler,d)
            self.assertFalse(any(c.startswith('DELETE') for c in server.calls))
            server.listed=[{'id':'other','file_id':'f0'},{'id':'t1','file_id':'f1'}]
            self.run_request(handler,d)
        self.assertEqual((server.calls.count('POST /files'),server.calls.count('POST /transcriptions')),(1,0))

    def test_cursors_that_never_end_do_not_hang_the_lookup(self):
        server=Server();asked=[]
        def listing(request):
            if request.method=='GET' and request.url.path.endswith('/transcriptions'):
                asked.append(1)
                if len(asked)>100:raise AssertionError('still listing')
                return httpx.Response(200,json={'transcriptions':[],'next_page_cursor':'ab'[len(asked)%2]})
            return server(request)
        def lost():raise httpx.ReadError('lost')
        handler=intercept(listing,lambda m,p:m=='POST' and p.endswith('/transcriptions'),lost)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(handler,d)
            self.run_request(handler,d)
        self.assertEqual(len(asked),20)

    def test_newer_looking_old_result_does_not_drop_an_unfinished_job(self):
        server=Server(['completed',503,503,503,'completed'])
        with tempfile.TemporaryDirectory() as d:
            self.run_request(server,d)
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(server,d,refresh=True)
            cached=next((Path(d)/'out/.asr-cache').glob('*/0.json'))
            os.utime(cached,ns=(time.time_ns()+10**12,)*2)  # a clock step or a copy that did not keep times
            self.run_request(server,d,refresh=True)
        self.assertEqual(server.calls.count('POST /transcriptions'),2)

    def test_discard_pending_starts_over(self):
        server=Server([503,503,503,'completed'])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(server,d)
            self.run_request(server,d,discard_pending=True)
        self.assertIn('DELETE /files/f1',server.calls)
        self.assertEqual(server.calls.count('POST /transcriptions'),2)

    def test_token_without_text_is_skipped(self):
        server=Server()
        body={**TRANSCRIPT,'tokens':[{'text':None,'speaker':'1'}]+TRANSCRIPT['tokens']}
        handler=intercept(server,lambda m,p:p.endswith('/transcript'),lambda:httpx.Response(200,json=body))
        with tempfile.TemporaryDirectory() as d:
            self.assertIn('화자 1: 안녕하세요.',self.run_request(handler,d))


def said(text,speaker,status,start=None):
    result={'text':text,'speaker':speaker,'translation_status':status}
    if start is not None:result.update(start_ms=start,end_ms=start+100)
    return result


# Two speakers in one chunk, translations trailing; then speech already in the target language.
TRANSLATED={'text':'ignored provider text','tokens':[
    said('Hi.','1','original',0),said(' Hello.','2','original',900),
    said('안녕.','1','translation',0),said(' 반가워.','2','translation',0),
    said(' 네.','1','none',2000),
    said(' Bye','2','original',3000),said(' now.','2','original',3200),said(' 잘 가.','2','translation',0)]}


class TranslationTests(unittest.TestCase):
    run_request=SonioxTests.run_request

    def test_translation_follows_its_own_speaker(self):
        result=assemble([(0,TRANSLATED)],MODEL,soniox.SonioxAdapter())
        # The short reply between speaker 1's words is folded into that paragraph.
        self.assertEqual(str(result),
            '[00:00] chunk0/1: Hi. (chunk0/2: Hello.) 네.\n  → 안녕. (chunk0/2: 반가워.) 네.\n'
            '[00:03] chunk0/2: Bye now.\n  → 잘 가.')
        for span in result.speaker_context['spans']:
            self.assertEqual(result[span['start']:span['end']],span['label'])

    def test_translation_kept_without_diarization(self):
        result=assemble([(0,TRANSLATED)],MODEL,soniox.SonioxAdapter(),diarize=False)
        self.assertEqual(str(result),'[00:00] Hi. Hello. 네. Bye now.\n  → 안녕. 반가워. 네. 잘 가.')

    def test_target_is_requested_only_when_set(self):
        server=Server()
        with tempfile.TemporaryDirectory() as d:
            self.run_request(server,d,{'translation_target':'ko'})
        self.assertEqual(server.bodies[0]['translation'],{'type':'one_way','target_language':'ko'})
        self.assertTrue(server.bodies[0]['enable_language_identification'])

    def test_transcriber_passes_target_to_soniox_only(self):
        from src.core.speech.transcribers import modern
        seen={}
        def capture(config,source,model,options,*rest,**kwargs):seen[model]=options
        options={'diarize':None,'translation_target':'KO'}
        for model in (MODEL,'elevenlabs/scribe-v2'):
            with patch.object(modern,'stage',return_value={'options':dict(options),'provider':'auto'}),\
                 patch.object(modern,'get_audio_duration',return_value=10),\
                 patch.object(modern.ModernTranscriber,'validate_audio_file',return_value=True),\
                 patch('src.core.speech.adapters.single_request',side_effect=capture):
                modern.ModernTranscriber(type('Config',(),{}),model).transcribe('input.m4a')
        self.assertEqual(seen[MODEL],{'diarize':None,'translation_target':'ko'})
        # Same identity as before the setting existed, so paid caches stay valid.
        self.assertEqual(seen['elevenlabs/scribe-v2'],{'diarize':None})

    def test_chunked_models_keep_their_cache_identity(self):
        from src.core.speech.transcribers import modern
        from src.core.speech import checkpoint
        class Seen(Exception):pass
        def capture(root,source,contract):raise Seen(contract['options'])
        options={'diarize':None,'translation_target':'ko','provider_options':None}
        with patch.object(modern,'stage',return_value={'options':options,'provider':'openai'}),\
             patch.object(modern,'get_audio_duration',return_value=10),\
             patch.object(modern,'route',return_value=('openai','gpt-transcribe')),\
             patch.object(modern.ModernTranscriber,'validate_audio_file',return_value=True),\
             patch.object(checkpoint,'Checkpoint',side_effect=capture):
            with self.assertRaises(Seen) as seen:
                modern.ModernTranscriber(type('Config',(),{'TRANSCRIPT_PATH':'unused'}),'openai/gpt-transcribe').transcribe('input.m4a')
        self.assertEqual(seen.exception.args[0],{'diarize':None,'provider_options':None})


class TranslationCliTests(unittest.TestCase):
    def test_saved_result_is_reused_only_with_the_requested_translation(self):
        from src.core.config.settings import Config
        from src.core.presentation.cli import create_argument_parser,process_single_video
        from src.core.providers import models
        from src.core.speech.transcribers import modern
        creates=[]
        def server(request):
            path=request.url.path.removeprefix('/v1')
            if request.method=='POST' and path=='/files':return httpx.Response(201,json={'id':'f1'})
            if request.method=='POST':
                creates.append(json.loads(request.content));return httpx.Response(201,json={'id':'t1'})
            if request.method=='DELETE':return httpx.Response(204)
            if not path.endswith('/transcript'):return httpx.Response(200,json={'status':'completed'})
            tokens=[said('Hi.','1','original',0)]
            if 'translation' in creates[-1]:tokens.append(said('안녕.','1','translation'))
            return httpx.Response(200,json={'text':'Hi.','tokens':tokens})
        real=httpx.Client
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);audio=folder/'meeting.wav';audio.write_bytes(b'fixture')
            config=type('TestConfig',(Config,),{'DB_PATH':folder/'jobs.db','TRANSCRIPT_PATH':folder/'out',
                'AUDIO_PATH':folder/'audio','VIDEO_PATH':folder/'video','TEMP_PATH':folder/'tmp'})()
            config.TRANSCRIPT_PATH.mkdir()
            def run(*extra):
                args=create_argument_parser().parse_args([str(audio),'--engine',MODEL,'--no-summary','--no-translate','--no-downloads',*extra])
                output=io.StringIO()
                with patch.object(models,'settings',return_value={'stages':{'asr':{'provider':'auto','options':{}}}}),\
                     patch.object(modern,'credential',return_value='fixture'),patch.object(soniox,'credential',return_value='fixture'),\
                     patch.object(modern,'get_audio_duration',return_value=10),patch('src.core.speech.audio.get_audio_duration',return_value=10),\
                     patch.object(soniox.httpx,'Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(server),**kw)),\
                     patch('src.core.presentation.cli.notion.is_configured',return_value=False),contextlib.redirect_stdout(output):
                    self.assertTrue(process_single_video(args.input,args,config))
                return output.getvalue()
            run()
            self.assertIn('→ 안녕.',run('--translate-to','ko'))
            self.assertIn('All requested tasks already completed',run('--translate-to','ko'))
            self.assertIn('All requested tasks already completed',run())
            self.assertIn('→ 안녕.',(config.TRANSCRIPT_PATH/'meeting.txt').read_text(encoding='utf-8'))
            # Two caches now exist for this file; repair must replay the one the job used.
            from src.core.speech import repair
            config.COPY_TO_DOWNLOADS=False
            with patch.object(repair,'Config',config),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(repair.main(['1']),0)
            replayed=next(config.TRANSCRIPT_PATH.glob('*_job1_diarized.txt')).read_text(encoding='utf-8')
            self.assertEqual(replayed,'[00:00] chunk0/1: Hi.\n  → 안녕.')
            record=json.loads(next(config.TRANSCRIPT_PATH.glob('*_job1_diarized_asr_status.json')).read_text(encoding='utf-8'))
            self.assertEqual(record.get('translation_target'),'ko')
        self.assertEqual(len(creates),2)
