"""Gemini file and Live engines against local HTTP and WebSocket mocks. No network."""
from array import array
import base64,contextlib,io,json,tempfile,threading,time,unittest,wave
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from websockets.sync.server import serve

from src.core.speech import gemini,gemini_live
from src.core.speech.adapters import ASRResponseError,assemble,policy,single_request

FILE='google/gemini-transcribe-1'
LIVE='google/gemini-transcribe-live-1'
TRANSLATE='google/gemini-4-live-translate'
TEXT='안녕하세요. 네, 반갑습니다.'


def word(text,speaker,start,end_of):
    """An annotation whose byte range ends where `end_of` ends inside TEXT."""
    end=len(TEXT[:TEXT.index(end_of)+len(end_of)].encode('utf-8'))
    return {'type':'word_info','text':text,'speaker':speaker,'start_offset':f'{start}s','end_offset':f'{start+0.3}s',
            'start_index':end-len(text.encode('utf-8')),'end_index':end}


STEPS=[{'type':'model_output','content':[{'type':'text','text':TEXT,'annotations':[
    word('안녕하세요','spk:0',0.1,'안녕하세요'),word('네','spk:1',1.0,' 네'),word('반갑습니다','spk:1',1.4,'반갑습니다')]}]}]


class Api:
    """Files and Interactions endpoints. `answers` overrides one call: status code, or 'drop'."""
    def __init__(self):
        self.key='fixture';self.message='refused by the mock';self.extra={};self.calls=[];self.bodies=[];self.statuses=[];self.answers={};self.files=set();self.jobs=set();self.uploads=[]
        api=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def answer(self,code,body=None,headers=()):
                data=b'' if body is None else json.dumps(body).encode()
                self.send_response(code)
                for name,value in headers:self.send_header(name,value)
                self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def handle_one(self):
                data=self.rfile.read(int(self.headers.get('content-length') or 0))
                path=self.path;name=self.command+' '+path
                if path=='/upload/v1beta/files':name='upload-start'
                elif path.startswith('/session/'):name='upload-bytes'
                elif name.startswith('GET /v1beta/interactions/'):name='poll'
                elif name=='POST /v1beta/interactions':name='create'
                api.calls.append(name)
                key=self.headers.get('x-goog-api-key')
                assert name=='upload-bytes' or key==api.key,name
                forced=api.answers.get(name)
                forced=forced.pop(0) if forced else None
                if name=='create':api.bodies.append(json.loads(data))
                if forced=='drop':
                    if name=='create':api.jobs.add('lost')
                    self.close_connection=True;return
                if forced:return self.answer(forced,{'error':{'message':api.message}})
                if name=='upload-start':
                    file=json.loads(data)['file']['name'];api.files.add(file)
                    return self.answer(200,{},[('x-goog-upload-url',f'{api.url}/session/{file.split("/")[1]}')])
                if name=='upload-bytes':
                    api.uploads.append(data);file='files/'+path.split('/')[-1]
                    return self.answer(200,{'file':{'name':file,'uri':api.url+'/v1beta/'+file,'mimeType':'audio/wav','state':'ACTIVE'}})
                if name=='create':
                    job=f'job{len(api.bodies)}';api.jobs.add(job)
                    return self.answer(200,{'id':job,'status':'in_progress'})
                if name=='poll':
                    status=api.statuses.pop(0) if api.statuses else 'completed'
                    return self.answer(200,{'id':path.split('/')[-1],'status':status,
                                            'steps':STEPS if status in ('completed','incomplete') else [],**api.extra})
                if self.command=='DELETE':
                    api.files.discard(path.removeprefix('/v1beta/'));api.jobs.discard(path.split('/')[-1])
                    return self.answer(200,{})
                return self.answer(404,{})
            do_GET=do_POST=do_DELETE=handle_one
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.url=f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def close(self):self.server.shutdown();self.server.server_close()


class Live:
    """Records the audio of every connection and names what each 100 ms block said."""
    def __init__(self,translate=False):
        self.translate=translate;self.setups=[];self.audio=[];self.keys=[];self.go_away_at=None;self.drop_at=None
        self.refuse_setup=False;self.reason='bad setup';self.key='fixture';self.unfinished=False;self.endless_silence=False;self.lag=0
        self.server=serve(self.handle,'127.0.0.1',0)
        self.url=f'ws://127.0.0.1:{self.server.socket.getsockname()[1]}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def handle(self,socket):
        self.keys.append(socket.request.headers.get('x-goog-api-key'))
        self.setups.append(json.loads(socket.recv())['setup'])
        if self.refuse_setup:socket.close(1007,self.reason);return
        socket.send(json.dumps({'setupComplete':{}}).encode())   # the real service sends binary frames
        received=bytearray();number=len(self.audio);self.audio.append(received);blocks=0;waiting=[]
        def content(value):socket.send(json.dumps({'serverContent':value}).encode())
        def say(block):
            # Each 100 ms block of the fixture carries its own number as its amplitude.
            said=f'w{array("h",block[:2])[0]}.'
            socket.send(json.dumps({'voiceActivity':{'type':'ACTIVITY_START','audioOffset':f'{(blocks-1)/10}s'}}).encode())
            content({'interimInputTranscription':{'text':'INTERIM '+said}})
            content({'inputTranscription':{'text':said if not self.translate else ' '+said}})
            if self.translate:
                waiting.append((blocks+self.lag,' 번'+said[1:]))
                content({'modelTurn':{'parts':[{'inlineData':{'mimeType':'audio/pcm;rate=24000',
                                                             'data':base64.b64encode(b'\1\0'*4).decode()}}]}})
        def translate_due():
            # A translation comes out only once this much further audio has arrived.
            while waiting and waiting[0][0]<=blocks:content({'outputTranscription':{'text':waiting.pop(0)[1]}})
        try:
            for message in socket:
                realtime=json.loads(message)['realtimeInput']
                if realtime.get('audioStreamEnd'):
                    if self.unfinished:content({'interimInputTranscription':{'text':'never finalized'}})
                    # What the real translator does after the speech: silence for as long as we listen.
                    for _ in range(100 if self.endless_silence else 0):
                        content({'modelTurn':{'parts':[{'inlineData':{'data':base64.b64encode(bytes(8)).decode()}}]}})
                        time.sleep(0.1)
                    continue
                block=base64.b64decode(realtime['audio']['data']);received+=block;blocks+=1
                assert realtime['audio']['mimeType']=='audio/pcm;rate=16000'
                if self.drop_at==(number,blocks):socket.close(1011,'internal');return
                if array('h',block[:2])[0]:say(block)
                translate_due()
                if self.go_away_at==(number,blocks):socket.send(json.dumps({'goAway':{'timeLeft':'50s'}}).encode())
        except Exception as error:
            if 'ConnectionClosed' not in type(error).__name__:raise

    def close(self):self.server.shutdown()


def speech(path,blocks,quiet=()):
    """A wav whose 100 ms block n (from 1) has amplitude n; blocks listed in `quiet` are silent."""
    with wave.open(str(path),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000)
        for number in range(1,blocks+1):
            out.writeframes(array('h',[0 if number in quiet else number]*1600).tobytes())


def pcm(path):
    with wave.open(str(path),'rb') as stream:return stream.readframes(stream.getnframes())


class Case(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.folder=Path(temporary.name)
        self.source=self.folder/'meeting.wav';speech(self.source,4)
        self.output=io.StringIO()
        self.config=type('Config',(),{'TRANSCRIPT_PATH':self.folder/'out'})

    def mock(self,server):self.addCleanup(server.close);return server

    def run_request(self,model,server,options=None,diarize=None,duration=None,refresh=False,**extra):
        options=dict(options or {})
        if model!=FILE:options.setdefault('provider_options',{'gemini':{'send_speed':20}})
        enabled=policy(model,{'diarize':diarize})[2]
        patches=[patch.object(gemini,'credential',return_value=getattr(server,'key','fixture')),patch.object(gemini.time,'sleep'),
                 patch.object(gemini_live,'QUIET_SECONDS',0.3),contextlib.redirect_stdout(self.output)]
        if isinstance(server,Api):
            patches+=[patch.object(gemini,'BASE_URL',server.url+'/v1beta'),
                      patch.object(gemini,'UPLOAD_URL',server.url+'/upload/v1beta/files')]
        else:patches.append(patch.object(gemini_live,'WS_URL',server.url))
        if duration:patches.append(patch('src.core.speech.audio.get_audio_duration',return_value=duration))
        with contextlib.ExitStack() as stack:
            for item in patches:stack.enter_context(item)
            return single_request(self.config,self.source,model,options,'gemini',enabled,True,refresh,**extra)

    def leftovers(self,pattern):return list((self.folder/'out/.asr-cache').glob(pattern))


class FileTests(Case):
    def test_words_become_labelled_paragraphs_and_the_upload_is_removed(self):
        api=self.mock(Api())
        result=self.run_request(FILE,api,{'language':'KO'})
        self.assertEqual(str(result),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네, 반갑습니다.')
        self.assertEqual(result.asr_issues,[])
        body=api.bodies[0]
        self.assertEqual(body['model'],'gemini-transcribe-1')
        self.assertEqual(body['generation_config'],{'transcription_config':{'language_codes':['ko'],
            'mode':{'type':'verbatim','timestamp_granularities':['word'],'diarization_mode':'speaker'}}})
        self.assertEqual((body['background'],body['store'],body['input'][0]['type'],body['input'][0]['mime_type']),
                         (True,True,'audio','audio/wav'))
        self.assertEqual(api.uploads,[self.source.read_bytes()])
        self.assertEqual((api.files,api.jobs),(set(),set()))
        self.assertEqual(self.leftovers('*/pending.json'),[])

    def test_cached_rerun_makes_no_request(self):
        api=self.mock(Api())
        first=self.run_request(FILE,api);count=len(api.calls)
        self.assertEqual(self.run_request(FILE,api),first);self.assertEqual(len(api.calls),count)

    def test_timed_out_poll_resumes_the_same_job(self):
        api=self.mock(Api());api.answers['poll']=[503,503,503]
        with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(FILE,api)
        self.assertFalse(any(c.startswith('DELETE') for c in api.calls))
        self.run_request(FILE,api)
        self.assertEqual((api.calls.count('upload-start'),api.calls.count('create')),(1,1))

    def test_unknown_create_outcome_is_never_sent_again_on_its_own(self):
        for answer in ('drop',500):
            with self.subTest(answer):
                self.setUp();api=self.mock(Api());api.answers['create']=[answer]
                with self.assertRaisesRegex(ASRResponseError,'may have been billed'):self.run_request(FILE,api)
                self.assertEqual(api.files,set())                       # the recording does not stay behind
                with self.assertRaisesRegex(ASRResponseError,'discard-pending'):self.run_request(FILE,api)
                self.assertEqual(api.calls.count('create'),1)
                self.run_request(FILE,api,discard_pending=True)
                self.assertEqual(api.calls.count('create'),2)

    def test_stop_during_create_is_treated_as_unknown(self):
        api=self.mock(Api())
        real=gemini.GeminiAdapter._send
        def stop(self_,client,step,*args,**kwargs):
            if step=='create':raise KeyboardInterrupt
            return real(self_,client,step,*args,**kwargs)
        with patch.object(gemini.GeminiAdapter,'_send',stop):
            with self.assertRaises(KeyboardInterrupt):self.run_request(FILE,api)
        with self.assertRaisesRegex(ASRResponseError,'unknown outcome'):self.run_request(FILE,api)
        self.assertEqual((api.calls.count('create'),api.files),(0,set()))

    def test_rejected_create_deletes_the_upload_and_can_run_again(self):
        api=self.mock(Api());api.answers['create']=[400]
        with self.assertRaisesRegex(ASRResponseError,'HTTP 400: refused by the mock'):self.run_request(FILE,api)
        self.assertEqual(api.files,set())
        self.run_request(FILE,api);self.assertEqual(api.calls.count('create'),2)

    def test_lost_upload_answer_still_deletes_the_file_by_name(self):
        api=self.mock(Api());api.answers['upload-bytes']=['drop']
        with self.assertRaisesRegex(ASRResponseError,'uncertain'):self.run_request(FILE,api)
        self.assertEqual(api.files,set());self.assertEqual(api.calls.count('upload-bytes'),1)

    def test_refused_deletion_is_recorded_and_tried_again(self):
        api=self.mock(Api())
        self.run_request(FILE,api)  # learn nothing: a clean run leaves no record
        self.assertEqual(self.leftovers('gemini-undeleted/*.json'),[])
        api.answers['DELETE /v1beta/interactions/job2']=[500]
        self.run_request(FILE,api,refresh=True)
        self.assertEqual(len(self.leftovers('gemini-undeleted/*.json')),1);self.assertEqual(api.jobs,{'job2'})
        self.run_request(FILE,api)
        self.assertEqual((api.jobs,self.leftovers('gemini-undeleted/*.json')),(set(),[]))

    def test_failed_job_is_cleaned_up(self):
        api=self.mock(Api());api.statuses=['failed']
        with self.assertRaisesRegex(ASRResponseError,'failed'):self.run_request(FILE,api)
        self.assertEqual((api.files,api.jobs),(set(),set()))
        self.run_request(FILE,api);self.assertEqual(api.calls.count('create'),2)

    def test_incomplete_result_is_kept_and_marked(self):
        api=self.mock(Api());api.statuses=['incomplete']
        self.assertEqual(self.run_request(FILE,api).asr_issues,[{'code':'incomplete_response','status':'incomplete'}])

    def test_speaker_limit_is_refused_before_anything_is_sent(self):
        api=self.mock(Api())
        for diarize in (None,True):
            with self.assertRaisesRegex(ASRResponseError,'up to 15 minutes'):self.run_request(FILE,api,diarize=diarize,duration=901)
        with self.assertRaisesRegex(ASRResponseError,'8 hour'):self.run_request(FILE,api,diarize=False,duration=28801)
        self.assertEqual(api.calls,[])
        result=self.run_request(FILE,api,diarize=False,duration=901)
        self.assertNotIn('화자',result)
        self.assertNotIn('diarization_mode',api.bodies[0]['generation_config']['transcription_config']['mode'])

    def test_binding(self):
        self.assertEqual(policy(FILE,{})[1:],('gemini',True))
        for model in (LIVE,TRANSLATE):
            self.assertEqual(policy(model,{})[1:],('gemini',False))
            with self.assertRaises(ASRResponseError):policy(model,{'diarize':True})
        with self.assertRaises(ASRResponseError):policy(FILE,{},'openrouter')


class LiveTests(Case):
    def setUp(self):
        super().setUp();speech(self.source,45,quiet=(19,20,39,40))
        limits=patch.dict(gemini_live.PIECE_SECONDS,{LIVE:2,TRANSLATE:2});limits.start();self.addCleanup(limits.stop)
        search=patch.object(gemini_live,'CUT_SEARCH_SECONDS',0.5);search.start();self.addCleanup(search.stop)

    def said(self,result):return [int(n) for n in __import__('re').findall(r'w(\d+)\.',str(result).split('→')[0])]

    def heard(self):return [n for n in range(1,46) if n not in (19,20,39,40)]

    def all_said(self,result):
        import re
        return [int(n) for line in str(result).split('\n') if '→' not in line for n in re.findall(r'w(\d+)\.',line)]

    def test_pieces_are_cut_at_quiet_points_and_every_block_is_sent_once(self):
        live=self.mock(Live())
        result=self.run_request(LIVE,live,{'language':'ko'})
        self.assertEqual(b''.join(live.audio),pcm(self.source))
        self.assertEqual([len(a)//3200 for a in live.audio],[20,20,5])   # cut after the silent blocks
        self.assertEqual(self.all_said(result),self.heard())
        self.assertNotIn('INTERIM',result)
        self.assertEqual(live.setups[0],{'model':'models/gemini-transcribe-live-1','inputAudioTranscription':{'languageCodes':['ko']},
                                         'generationConfig':{'responseModalities':['TEXT']}})
        self.assertEqual(set(live.keys),{'fixture'})
        self.assertEqual(self.leftovers('*/segments'),[])

    def test_paragraphs_are_timed_by_voice_activity_within_the_file(self):
        speech(self.source,45,quiet=(19,20,39,40));live=self.mock(Live())
        with patch.dict(gemini_live.PIECE_SECONDS,{LIVE:2}):self.run_request(LIVE,live)
        raw=json.loads(self.leftovers('*/0.json')[0].read_text(encoding='utf-8'))
        times={e['text']:e['start_ms'] for p in raw['pieces'] for e in p['events']}
        self.assertEqual((times['w1.'],times['w21.'],times['w45.']),(0,2000,4400))   # offsets restart per connection

    def test_go_away_moves_to_a_new_connection_without_repeating_audio(self):
        speech(self.source,45);live=self.mock(Live());live.go_away_at=(0,5)
        with patch.dict(gemini_live.PIECE_SECONDS,{LIVE:60}),patch.object(gemini_live,'GO_AWAY_SECONDS',1):
            result=self.run_request(LIVE,live)
        self.assertEqual(len(live.audio),2)
        self.assertEqual(b''.join(live.audio),pcm(self.source))
        self.assertEqual(self.all_said(result),list(range(1,46)))

    def test_dropped_connection_is_not_retried_and_a_rerun_starts_at_that_part(self):
        live=self.mock(Live());live.drop_at=(1,7)
        with self.assertRaisesRegex(ASRResponseError,'may have been billed'):self.run_request(LIVE,live)
        self.assertEqual(len(live.audio),2)
        result=self.run_request(LIVE,live)
        self.assertEqual(b''.join(live.audio[:1]+live.audio[2:]),pcm(self.source))
        self.assertEqual(self.all_said(result),self.heard())

    def test_changing_the_send_speed_still_resumes(self):
        live=self.mock(Live());live.drop_at=(1,7)
        with self.assertRaises(ASRResponseError):self.run_request(LIVE,live)
        self.run_request(LIVE,live,{'provider_options':{'gemini':{'send_speed':25}}})
        self.assertEqual(len(live.audio),4)                       # 1 kept, 1 lost, 2 more

    def test_stopped_forced_run_keeps_its_finished_parts(self):
        live=self.mock(Live())
        self.run_request(LIVE,live)
        live.drop_at=(4,7)
        with self.assertRaisesRegex(ASRResponseError,'continue'):self.run_request(LIVE,live,refresh=True)
        self.run_request(LIVE,live,refresh=True)
        self.assertEqual(len(live.audio),7)                       # 3, then 1 kept + 1 lost, then 2

    def test_setup_refusal_sends_no_audio(self):
        live=self.mock(Live());live.refuse_setup=True
        with self.assertRaisesRegex(ASRResponseError,'no audio was sent'):self.run_request(LIVE,live)
        self.assertEqual(live.audio,[])

    def test_speech_the_server_never_finalized_is_reported_not_saved(self):
        live=self.mock(Live());live.unfinished=True
        result=self.run_request(LIVE,live)
        self.assertNotIn('never finalized',result)
        self.assertEqual({i['code'] for i in result.asr_issues},{'unfinalized_speech'})

    def test_translation_is_paired_with_arrows_and_audio_is_dropped_by_default(self):
        live=self.mock(Live(translate=True))
        result=self.run_request(TRANSLATE,live,{'translation_target':'zh-hans','provider_options':{'gemini':{'send_speed':20}}})
        self.assertIn('\n  → 번1.',result)
        import re
        translated=[int(n) for line in result.split('\n') if '→' in line for n in re.findall(r'번(\d+)\.',line)]
        self.assertEqual((self.all_said(result),translated),(self.heard(),self.heard()))
        self.assertEqual(live.setups[0]['generationConfig'],{'responseModalities':['AUDIO'],
            'translationConfig':{'targetLanguageCode':'zh-Hans','echoTargetLanguage':False}})
        self.assertEqual((live.setups[0]['inputAudioTranscription'],live.setups[0]['outputAudioTranscription']),({},{}))
        self.assertEqual(self.leftovers('*/translated.wav'),[])

    def test_translated_audio_is_saved_on_request(self):
        live=self.mock(Live(translate=True))
        self.run_request(TRANSLATE,live,{'translation_target':'en',
            'provider_options':{'gemini':{'send_speed':20,'save_translated_audio':True}}})
        with wave.open(str(self.leftovers('*/translated.wav')[0]),'rb') as stream:
            self.assertEqual((stream.getframerate(),stream.getnframes()),(24000,4*len(self.heard())))

    def test_translation_that_trails_the_speech_is_complete_in_every_part(self):
        speech(self.source,45,quiet=(19,20,39,40));live=self.mock(Live(translate=True));live.lag=30
        with patch.dict(gemini_live.PIECE_SECONDS,{TRANSLATE:2}):
            result=self.run_request(TRANSLATE,live,{'translation_target':'ko','provider_options':{'gemini':{'send_speed':20}}})
        import re
        translated=[int(n) for line in result.split('\n') if '→' in line for n in re.findall(r'번(\d+)\.',line)]
        self.assertEqual((len(live.audio),translated),(3,self.heard()))

    def test_endless_silent_audio_neither_holds_the_stream_nor_is_saved(self):
        speech(self.source,4);live=self.mock(Live(translate=True));live.endless_silence=True
        started=time.monotonic()
        self.run_request(TRANSLATE,live,{'translation_target':'en',
            'provider_options':{'gemini':{'send_speed':20,'save_translated_audio':True}}})
        self.assertLess(time.monotonic()-started,6)
        with wave.open(str(self.leftovers('*/translated.wav')[0]),'rb') as stream:self.assertEqual(stream.getnframes(),16)

    def test_translation_needs_a_target(self):
        live=self.mock(Live(translate=True))
        with self.assertRaisesRegex(ASRResponseError,'target language'):self.run_request(TRANSLATE,live)
        self.assertEqual(live.setups,[])

    def test_stored_pieces_replay_offline(self):
        live=self.mock(Live(translate=True))
        first=self.run_request(TRANSLATE,live,{'translation_target':'ko','provider_options':{'gemini':{'send_speed':20}}})
        raw=json.loads(self.leftovers('*/0.json')[0].read_text(encoding='utf-8'))
        replay=assemble([(0,raw)],TRANSLATE,gemini.GeminiAdapter(),True,False)
        self.assertEqual(replay.replace('chunk0/',''),str(first));self.assertEqual(replay.asr_issues,[])


SECRET='AIza/se+cret=value'
ECHOED='denied api_key:'+SECRET+' at ?key=AIza%2Fse%2Bcret%3Dvalue'


class SecretTests(Case):
    """Google error messages can quote the key; it must not reach an exception, the output or the cache."""
    def clean(self,text):
        for form in (SECRET,'AIza%2Fse%2Bcret%3Dvalue'):self.assertNotIn(form,text)

    def raised(self,model,server):
        with self.assertRaises(ASRResponseError) as caught:self.run_request(model,server)
        self.clean(str(caught.exception));self.clean(self.output.getvalue())
        return str(caught.exception)

    def api(self):
        api=self.mock(Api());api.key=SECRET;api.message=ECHOED;return api

    def test_refused_request(self):
        api=self.api();api.answers['create']=[400]
        self.assertIn('denied',self.raised(FILE,api))

    def test_message_is_redacted_before_it_is_shortened(self):
        api=self.api();api.message='x'*290+SECRET;api.answers['create']=[400]
        with self.assertRaises(ASRResponseError) as caught:self.run_request(FILE,api)
        self.assertNotIn(SECRET[:6],str(caught.exception))

    def test_refused_poll(self):
        api=self.api();api.answers['poll']=[400]
        self.raised(FILE,api)

    def test_failed_job(self):
        api=self.api();api.statuses=['failed'];api.extra={'error':{'message':ECHOED}}
        self.raised(FILE,api)

    def test_stored_response(self):
        api=self.api();api.extra={'note':ECHOED}
        self.run_request(FILE,api)
        for path in self.leftovers('**/*.json'):self.clean(path.read_text(encoding='utf-8'))

    def test_live_close_reason(self):
        live=self.mock(Live());live.key=SECRET;live.refuse_setup=True;live.reason=ECHOED[:110]
        self.raised(LIVE,live)


class CliTests(unittest.TestCase):
    """`scr FILE --engine MODEL` from the argument parser to the saved transcript."""
    def run_cli(self,model,*extra):
        from src.core.config.settings import Config
        from src.core.presentation.cli import create_argument_parser,process_single_video
        from src.core.providers import models
        from src.core.speech.transcribers import modern
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        folder=Path(temporary.name);audio=folder/'meeting.wav';speech(audio,4)
        config=type('TestConfig',(Config,),{'DB_PATH':folder/'jobs.db','TRANSCRIPT_PATH':folder/'out',
            'AUDIO_PATH':folder/'audio','VIDEO_PATH':folder/'video','TEMP_PATH':folder/'tmp'})()
        config.TRANSCRIPT_PATH.mkdir()
        api=Api();live=Live(translate=model==TRANSLATE);self.addCleanup(api.close);self.addCleanup(live.close)
        args=create_argument_parser().parse_args([str(audio),'--engine',model,'--no-summary','--no-translate','--no-downloads',*extra])
        settings={'stages':{'asr':{'provider':'auto','options':{'provider_options':{'gemini':{'send_speed':20}}}}}}
        with patch.object(models,'settings',return_value=settings),patch.object(modern,'credential',return_value='fixture'),\
             patch.object(gemini,'credential',return_value='fixture'),patch.object(gemini.time,'sleep'),\
             patch.object(gemini,'BASE_URL',api.url+'/v1beta'),patch.object(gemini,'UPLOAD_URL',api.url+'/upload/v1beta/files'),\
             patch.object(gemini_live,'WS_URL',live.url),patch.object(gemini_live,'QUIET_SECONDS',0.3),\
             patch('src.core.presentation.cli.notion.is_configured',return_value=False),contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(process_single_video(args.input,args,config))
        return (config.TRANSCRIPT_PATH/'meeting.txt').read_text(encoding='utf-8')

    def test_file_model(self):
        self.assertIn('화자 2: 네, 반갑습니다.',self.run_cli(FILE,'--timestamp'))

    def test_live_transcription(self):
        self.assertEqual(self.run_cli(LIVE,'--timestamp'),'[00:00] w1. w2. w3. w4.')

    def test_live_translation(self):
        text=self.run_cli(TRANSLATE,'--translate-to','ko','--timestamp')
        self.assertIn('w4.',text);self.assertIn('  → 번1.',text)


if __name__=='__main__':unittest.main()
