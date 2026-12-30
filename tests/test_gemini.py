"""Gemini file and Live engines against local HTTP and WebSocket mocks. No network."""
from urllib.parse import quote
from array import array
import base64,contextlib,io,json,re,socket as sockets,sqlite3,tempfile,threading,time,unittest,wave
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
        self.processing=False;self.key='fixture';self.message='refused by the mock';self.extra={};self.calls=[];self.bodies=[];self.statuses=[];self.answers={};self.files=set();self.jobs=set();self.uploads=[]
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
                if self.command=='GET' and path.startswith('/v1beta/files/'):
                    forced=api.answers.get('file-state',[None]).pop(0) if api.answers.get('file-state') else None
                    if not forced:return self.answer(200,{'name':path.removeprefix('/v1beta/'),'uri':api.url+path,'state':'ACTIVE'})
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
                    return self.answer(200,{'file':{'name':file,'uri':api.url+'/v1beta/'+file,'mimeType':'audio/wav','state':'PROCESSING' if api.processing else 'ACTIVE'}})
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
        self.drop_after_end=None;self.echo='';self.close_after_end=None;self.noise_after_end=False;self.no_setup=False;self.spoken='en';self.clipped=None;self.translates_up_to=10**9
        self.server=serve(self.handle,'127.0.0.1',0)
        self.url=f'ws://127.0.0.1:{self.server.socket.getsockname()[1]}'
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def handle(self,socket):
        self.keys.append(socket.request.headers.get('x-goog-api-key'))
        self.setups.append(json.loads(socket.recv())['setup'])
        if self.refuse_setup:socket.close(1007,self.reason);return
        if self.no_setup:time.sleep(3);return
        socket.send(json.dumps({'setupComplete':{}}).encode())   # the real service sends binary frames
        received=bytearray();number=len(self.audio);self.audio.append(received);blocks=0;waiting=[]
        def content(value):socket.send(json.dumps({'serverContent':value}).encode())
        def say(block):
            # Each 100 ms block of the fixture carries its own number as its amplitude.
            said=f'w{array("h",block[:2])[0]}.'
            socket.send(json.dumps({'voiceActivity':{'type':'ACTIVITY_START','audioOffset':f'{(blocks-1)/10}s'}}).encode())
            content({'interimInputTranscription':{'text':'INTERIM '+said}})
            if self.echo:socket.send(json.dumps({'usageMetadata':{'note':self.echo}}).encode());said+=' '+self.echo
            content({'inputTranscription':{'text':said if not self.translate else ' '+said,'languageCode':self.spoken}})
            if self.translate:
                if array('h',block[:2])[0]<=self.translates_up_to:waiting.append((blocks+self.lag,' 번'+said[1:]))
                content({'modelTurn':{'parts':[{'inlineData':{'mimeType':'audio/pcm;rate=24000',
                                                             'data':base64.b64encode(b'\1\0'*4).decode()}}]}})
        def translate_due():
            # A translation comes out only once this much further audio has arrived.
            while waiting and waiting[0][0]<=blocks:
                text=waiting.pop(0)[1]
                if self.clipped and text==f' 번{self.clipped}.':text=f' 번{self.clipped}'
                content({'outputTranscription':{'text':text}})
        try:
            for message in socket:
                realtime=json.loads(message)['realtimeInput']
                if realtime.get('audioStreamEnd'):
                    if self.drop_after_end==number:socket.socket.shutdown(sockets.SHUT_RDWR);return
                    if self.unfinished:content({'interimInputTranscription':{'text':'never finalized'}})
                    # What the real translator does after the speech: silence for as long as we listen.
                    for _ in range(100 if self.endless_silence else 0):
                        content({'modelTurn':{'parts':[{'inlineData':{'data':base64.b64encode(bytes(8)).decode()}}]}})
                        time.sleep(0.1)
                    for _ in range(100 if self.noise_after_end else 0):
                        content({'modelTurn':{'parts':[{'inlineData':{'data':base64.b64encode(b'\1\0'*4).decode()}}]}})
                        time.sleep(0.05)
                    if self.close_after_end:socket.close(self.close_after_end,'gone');return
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
        else:options.setdefault('provider_options',{'gemini':{'diarizer':'builtin'}})
        enabled=policy(model,{**options,'diarize':diarize})[2]
        patches=[patch.object(gemini,'credential',return_value=getattr(server,'key','fixture')),patch.object(gemini,'POLL_SECONDS',0.01),patch.object(gemini,'READ_BACKOFF',(0,0)),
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
        with self.assertRaisesRegex(ASRResponseError,'up to 15 minutes'):self.run_request(FILE,api,{'diarize':True},diarize=True,duration=901)
        with self.assertRaisesRegex(ASRResponseError,'8 hour'):self.run_request(FILE,api,diarize=False,duration=28801)
        self.assertEqual(api.calls,[])
        result=self.run_request(FILE,api,diarize=False,duration=901)
        self.assertNotIn('화자',result)
        self.assertNotIn('diarization_mode',api.bodies[0]['generation_config']['transcription_config']['mode'])

    def test_binding(self):
        self.assertEqual(policy(FILE,{})[1:],('gemini',True))
        self.assertEqual(policy(FILE,{'provider_options':{'gemini':{'diarizer':'builtin'}}})[1:],('gemini',True))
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

    def test_asking_for_the_audio_later_streams_again(self):
        live=self.mock(Live(translate=True));speech(self.source,4)
        for save in (False,True):
            self.run_request(TRANSLATE,live,{'translation_target':'en',
                'provider_options':{'gemini':{'send_speed':20,'save_translated_audio':save}}})
        self.assertEqual((len(live.audio),len(self.leftovers('*/translated.wav'))),(2,1))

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
ECHOED='denied api_key:'+SECRET+' at ?key='+quote(SECRET,safe='')


class SecretTests(Case):
    """Google error messages can quote the key; it must not reach an exception, the output or the cache."""
    def clean(self,text):
        for form in (SECRET,quote(SECRET,safe='')):self.assertNotIn(form,text)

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


def arrows(result):
    return [int(n) for line in str(result).split('\n') if '→' in line for n in re.findall(r'번(\d+)',line)]


class ReviewLiveTests(Case):
    def setUp(self):
        super().setUp();speech(self.source,4)

    def translate(self,live,target='ko',**gemini_options):
        return self.run_request(TRANSLATE,live,{'translation_target':target,
            'provider_options':{'gemini':{'send_speed':20,**gemini_options}}})

    def codes(self,result):return [i['code'] for i in result.asr_issues]

    def test_missing_translation_is_an_issue(self):
        for last in (0,2):         # nothing translated; the translator stops halfway
            with self.subTest(last=last):
                self.setUp();live=self.mock(Live(translate=True));live.translates_up_to=last
                self.assertEqual(self.codes(self.translate(live)),['translation_missing'])

    def test_translation_cut_inside_the_last_sentence_is_an_issue(self):
        live=self.mock(Live(translate=True));live.clipped=4
        self.assertEqual(self.codes(self.translate(live)),['translation_missing'])

    def test_speech_already_in_the_target_language_is_not_missing_a_translation(self):
        live=self.mock(Live(translate=True));live.lag=1000;live.spoken='en-US'
        self.assertEqual(self.codes(self.translate(live,'en')),[])

    def test_a_stream_still_talking_at_the_drain_cap_is_an_issue(self):
        live=self.mock(Live(translate=True));live.noise_after_end=True
        started=time.monotonic()
        with patch.object(gemini_live,'DRAIN_SECONDS',1):result=self.translate(live)
        self.assertLess(time.monotonic()-started,4)
        self.assertEqual(self.codes(result),['drain_timeout'])

    def test_close_after_all_audio_keeps_the_text_and_is_not_paid_again(self):
        live=self.mock(Live());live.close_after_end=1011
        result=self.run_request(LIVE,live)
        self.assertIn('w4.',result);self.assertEqual(self.codes(result),['connection_closed_early'])
        self.run_request(LIVE,live);self.assertEqual(len(live.audio),1)

    def test_setup_that_never_completes_times_out(self):
        live=self.mock(Live());live.no_setup=True
        started=time.monotonic()
        with patch.object(gemini_live,'SETUP_TIMEOUT',0.5),self.assertRaisesRegex(ASRResponseError,'setup failed'):
            self.run_request(LIVE,live)
        self.assertLess(time.monotonic()-started,2)   # before the mock gives up and closes

    def test_send_speed_is_checked_before_connecting(self):
        live=self.mock(Live())
        for speed in (0,-1,'2',None,True,float('nan'),float('inf')):
            with self.subTest(speed=speed),self.assertRaisesRegex(ASRResponseError,'send_speed'):
                self.run_request(LIVE,live,{'provider_options':{'gemini':{'send_speed':speed}}})
        self.assertEqual(live.setups,[])

    def times(self,*messages):
        session=gemini_live.Session(LIVE,{},io.BytesIO(),0,32000*300)
        with contextlib.redirect_stdout(io.StringIO()):
            for kind,value in messages:
                if kind=='start':body={'voiceActivity':{'type':'ACTIVITY_START','audioOffset':f'{value}s'}}
                elif kind=='end':body={'voiceActivity':{'type':'ACTIVITY_END','audioOffset':f'{value}s'}}
                elif kind=='interim':body={'serverContent':{'interimInputTranscription':{'text':value}}}
                else:body={'serverContent':{'inputTranscription':{'text':value}}}
                session.handle(json.dumps(body))
        return {e['text']:e['start_ms'] for e in session.events}

    def test_next_utterance_starting_before_the_previous_final(self):
        self.assertEqual(self.times(('start',5),('interim','a'),('start',20),('final','a.'),('interim','b'),('final','b.')),
                         {'a.':5000,'b.':20000})

    def test_noise_without_a_final_does_not_lend_its_time(self):
        self.assertEqual(self.times(('start',30),('end',31),('start',200),('interim','a'),('final','a.')),{'a.':200000})

    def test_live_run_retries_a_deletion_left_by_a_file_run(self):
        api=self.mock(Api());api.answers['DELETE /v1beta/interactions/job1']=[500]
        self.run_request(FILE,api);self.assertEqual(api.jobs,{'job1'})
        live=self.mock(Live())
        with patch.object(gemini,'BASE_URL',api.url+'/v1beta'):self.run_request(LIVE,live)
        self.assertEqual(api.jobs,set())


class ReviewFileTests(Case):
    def steps(self,*contents):
        return {'steps':[{'type':'model_output','content':[{'type':'text',**c} for c in contents]}]}

    def read(self,raw):
        adapter=gemini.GeminiAdapter()
        return assemble([(0,raw)],FILE,adapter,True,True),adapter.issues(raw)

    def test_text_without_word_annotations_is_kept_and_reported(self):
        raw=self.steps(STEPS[0]['content'][0],{'text':'덧붙인 문장입니다.'})
        result,issues=self.read(raw)
        self.assertIn('덧붙인 문장입니다.',result);self.assertIn('반갑습니다',result)
        self.assertEqual([i['code'] for i in issues],['word_annotations_mismatch'])

    def test_words_that_do_not_spell_the_text_do_not_replace_it(self):
        for ranges in (True,False):
            with self.subTest(ranges=ranges):
                annotation={'type':'word_info','text':'안녕','speaker':'spk:0','start_offset':'0s','end_offset':'1s'}
                if ranges:annotation.update(start_index=0,end_index=999)
                result,issues=self.read(self.steps({'text':'안녕 그리고 잘 가.','annotations':[annotation]}))
                self.assertIn('안녕',result);self.assertIn('그리고 잘 가.',result);self.assertEqual(len(issues),1)

    def test_matching_annotations_raise_no_issue(self):
        self.assertEqual(self.read({'steps':STEPS})[1],[])

    def test_refused_file_state_deletes_the_file(self):
        api=self.mock(Api());api.processing=True;api.answers['file-state']=[403]
        with self.assertRaisesRegex(ASRResponseError,'HTTP 403'):self.run_request(FILE,api)
        self.assertEqual(api.files,set())

    def test_refused_upload_start_leaves_nothing_to_delete(self):
        api=self.mock(Api());api.answers['upload-start']=[400]
        with self.assertRaisesRegex(ASRResponseError,'HTTP 400'):self.run_request(FILE,api)
        self.assertFalse(any(c.startswith('DELETE') for c in api.calls))

    def test_forbidden_deletion_is_remembered_until_the_file_has_expired(self):
        api=self.mock(Api())
        with patch.object(gemini.uuid,'uuid4',return_value=type('U',(),{'hex':'a'*32})):
            api.answers['DELETE /v1beta/files/scribe-'+'a'*24]=[403,403]
            self.run_request(FILE,api)
        records=self.leftovers('gemini-undeleted/*.json')
        self.assertEqual(len(records),1)
        self.run_request(FILE,api);self.assertEqual(len(self.leftovers('gemini-undeleted/*.json')),1)
        record=json.loads(records[0].read_text());record['since']-=49*3600;records[0].write_text(json.dumps(record))
        api.answers['DELETE /v1beta/files/scribe-'+'a'*24]=[403]
        self.run_request(FILE,api);self.assertEqual(self.leftovers('gemini-undeleted/*.json'),[])

    def test_unknown_status_keeps_the_job(self):
        api=self.mock(Api());api.statuses=['queued','completed']
        self.run_request(FILE,api)
        self.assertEqual(api.calls.count('create'),1)
        self.setUp();api=self.mock(Api());api.statuses=['requires_action']*600
        with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(FILE,api,{'request_timeout_seconds':1})
        self.assertFalse(any(c.startswith('DELETE') for c in api.calls))
        self.assertEqual(len(self.leftovers('*/pending.json')),1)

    def test_polling_stops_at_the_request_timeout(self):
        api=self.mock(Api());api.statuses=['in_progress']*600
        started=time.monotonic()
        with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(FILE,api,{'request_timeout_seconds':1})
        self.assertLess(time.monotonic()-started,5)

    def test_interaction_that_disappeared_starts_over(self):
        api=self.mock(Api());api.answers['poll']=[404]
        with self.assertRaisesRegex(ASRResponseError,'no longer exists'):self.run_request(FILE,api)
        self.assertEqual((api.files,self.leftovers('*/pending.json')),(set(),[]))
        self.run_request(FILE,api);self.assertEqual(api.calls.count('create'),2)

    def test_stored_result_of_an_earlier_job_does_not_drop_the_pending_one(self):
        api=self.mock(Api());self.run_request(FILE,api)
        api.answers['poll']=[503,503,503]
        with self.assertRaisesRegex(ASRResponseError,'resume'):self.run_request(FILE,api,refresh=True)
        self.run_request(FILE,api,refresh=True)
        self.assertEqual(api.calls.count('create'),2)

    def test_request_timeout_is_not_part_of_the_cache_identity(self):
        api=self.mock(Api());self.run_request(FILE,api,{'request_timeout_seconds':100})
        self.run_request(FILE,api,{'request_timeout_seconds':200})
        self.assertEqual(api.calls.count('create'),1)

    def test_unknown_outcome_tells_where_the_job_can_be_found(self):
        api=self.mock(Api());api.answers['create']=['drop']
        for _ in range(2):
            with self.assertRaisesRegex(ASRResponseError,'aistudio.google.com/logs'):self.run_request(FILE,api)


class SecondReviewLiveTests(Case):
    translate=ReviewLiveTests.translate;codes=ReviewLiveTests.codes

    def setUp(self):
        super().setUp();speech(self.source,4)

    def test_network_drop_after_the_last_block_redoes_only_that_part(self):
        speech(self.source,45,quiet=(19,20,39,40));live=self.mock(Live());live.drop_after_end=1
        with patch.dict(gemini_live.PIECE_SECONDS,{LIVE:2}),patch.object(gemini_live,'CUT_SEARCH_SECONDS',0.5):
            with self.assertRaisesRegex(ASRResponseError,'continue'):self.run_request(LIVE,live)
            result=self.run_request(LIVE,live)
        self.assertEqual(len(live.audio),4)                     # one kept, one redone, one more
        self.assertIn('w45.',result);self.assertEqual(result.asr_issues,[])

    def test_close_before_the_stream_end_was_sent_keeps_the_part_unfinished(self):
        live=self.mock(Live(translate=True));live.drop_at=(0,10)   # in the silence after the speech
        with self.assertRaisesRegex(ASRResponseError,'continue'):self.translate(live)
        self.assertIn('w4.',self.translate(live))

    def test_close_with_words_still_unfinalized_keeps_the_part_unfinished(self):
        live=self.mock(Live());live.unfinished=True;live.close_after_end=1011
        with self.assertRaisesRegex(ASRResponseError,'continue'):self.run_request(LIVE,live)

    def test_close_without_any_text_keeps_the_part_unfinished(self):
        speech(self.source,4,quiet=(1,2,3,4));live=self.mock(Live());live.close_after_end=1011
        with self.assertRaisesRegex(ASRResponseError,'continue'):self.run_request(LIVE,live)

    def test_secret_in_live_messages_reaches_neither_output_nor_cache(self):
        live=self.mock(Live());live.key=SECRET;live.echo=ECHOED
        result=self.run_request(LIVE,live)
        for text in [str(result),self.output.getvalue()]+[p.read_text(encoding='utf-8') for p in self.leftovers('**/*.json')]:
            self.assertNotIn(SECRET,text)
        self.assertIn('[redacted]',result)

    def events(self,*messages):
        session=gemini_live.Session(LIVE,{},io.BytesIO(),0,32000*300)
        with contextlib.redirect_stdout(io.StringIO()):
            for kind,value in messages:
                if kind in ('start','end'):
                    body={'voiceActivity':{'type':'ACTIVITY_'+kind.upper(),'audioOffset':f'{value}s'}}
                elif kind=='interim':body={'serverContent':{'interimInputTranscription':{'text':value}}}
                else:body={'serverContent':{'inputTranscription':{'text':value}}}
                session.handle(json.dumps(body))
        return [(e['start_ms'],bool(e.get('approximate'))) for e in session.events]

    def test_ambiguous_pairing_is_marked_approximate(self):
        for name,messages in {'no interim':(('start',5),('start',20),('final','a.')),
                              'interim after the next start':(('start',5),('start',20),('interim','a'),('final','a.')),
                              'ended, next one begun':(('start',5),('end',10),('start',12),('final','a.'))}.items():
            with self.subTest(name):self.assertEqual(self.events(*messages),[(5000,True)])

    def test_clear_pairing_stays_exact_and_old_noise_is_dropped(self):
        self.assertEqual(self.events(('start',5),('end',10),('final','a.'),('start',20),('final','b.')),[(5000,False),(20000,False)])
        self.assertEqual(self.events(('start',30),('end',31),('start',200),('final','a.')),[(200000,False)])

    def test_what_follows_a_doubtful_pairing_stays_doubtful(self):
        self.assertEqual(self.events(('start',5),('start',7),('interim','x'),('final','a.'),('start',9),('final','b.'))[1],(7000,True))

    def test_source_arriving_after_its_translation_is_not_missing(self):
        source={'type':'input','text':'Hi there.','language':'en'};said={'type':'output','text':'안녕.'}
        self.assertFalse(gemini_live.translation_missing([said,source],'ko'))
        self.assertTrue(gemini_live.translation_missing([source,said,{**source,'text':'And more.'}],'ko'))
        self.assertTrue(gemini_live.translation_missing([source,said,{**source,'text':'We will'}],'ko'))


class SecondReviewFileTests(Case):
    steps=ReviewFileTests.steps;read=ReviewFileTests.read

    def words(self,*annotations,text='Alpha beta gamma.'):
        result=[]
        for said,speaker,start,begin,end in annotations:
            result.append({'type':'word_info','text':said,'speaker':speaker,'start_offset':f'{start}s',
                           'end_offset':f'{start+1}s','start_index':begin,'end_index':end})
        return self.steps({'text':text,'annotations':result})

    def test_one_bad_range_does_not_cost_the_other_words_their_speaker(self):
        raw=self.words(('Alpha','1',0,0,5),('beta','2',1,6,999),('gamma.','1',2,11,17))
        result,issues=self.read(raw)
        self.assertEqual(str(result).replace('chunk0/',''),'[00:00] 1: Alpha (2: beta) gamma.')   # short reply folded
        self.assertEqual([(t['text'],t['speaker'],t['start_ms']) for t in gemini._tokens(raw['steps'])[0]],
                         [('Alpha','1',0),(' beta','2',1000),(' gamma.','1',2000)])
        self.assertEqual(issues,[])

    def test_only_the_mismatched_stretch_is_unknown(self):
        raw=self.words(('Alpha','1',0,0,5),('zzz','2',1,6,999),('gamma.','1',2,11,17))
        result,issues=self.read(raw)
        self.assertEqual(str(result).replace('chunk0/',''),'[00:00] 1: Alpha (?: beta) gamma.')
        self.assertEqual([i['code'] for i in issues],['word_annotations_mismatch'])

    def test_unknown_stretch_is_shown_as_unknown(self):
        api=self.mock(Api())
        steps=[{'type':'model_output','content':[STEPS[0]['content'][0],{'type':'text','text':'덧붙인 문장입니다.'}]}]
        with patch.dict(STEPS[0],steps[0]):result=self.run_request(FILE,api)
        self.assertIn('화자 ?: 덧붙인 문장입니다.',result);self.assertNotIn('화자 3',result)

    def test_forbidden_interaction_deletion_is_given_up_after_the_retention(self):
        api=self.mock(Api());api.answers['DELETE /v1beta/interactions/job1']=[403]*5
        self.run_request(FILE,api)
        record=self.leftovers('gemini-undeleted/*.json')[0]
        value=json.loads(record.read_text());value['since']-=56*24*3600;record.write_text(json.dumps(value))
        self.run_request(FILE,api)
        self.assertEqual(self.leftovers('gemini-undeleted/*.json'),[])
        self.run_request(FILE,api)
        self.assertEqual(self.output.getvalue().count('no longer retried'),1)

    def test_expired_job_mentions_how_to_give_it_up(self):
        api=self.mock(Api());api.statuses=['expired']*600
        with self.assertRaisesRegex(ASRResponseError,'--discard-pending'):self.run_request(FILE,api,{'request_timeout_seconds':1})


class DiarizationChoiceTests(Case):
    """Gemini separates speakers itself up to 15 minutes; this machine does only when chosen."""
    TURNS={'turns':[{'start':0,'end':0.9,'speaker':'a'},{'start':0.9,'end':60,'speaker':'b'}],
           'overlapping_turns':[{'start':0,'end':2,'speaker':'a'},{'start':0.9,'end':60,'speaker':'b'}],
           'channels':8,'channels_used':2}

    def mode(self,api):return api.bodies[0]['generation_config']['transcription_config']['mode']

    def local(self,found=None,missing=None):
        """Stand in for the on-device diarizer; returns the mock that counts its runs."""
        from src.core.speech.local import diarization
        check=patch.object(diarization,'check_diarization',side_effect=missing);check.start();self.addCleanup(check.stop)
        run=patch.object(diarization,'diarize',side_effect=found if isinstance(found,list) else None,
                         return_value=found or self.TURNS)
        self.addCleanup(run.stop);return run.start()

    def creates(self,api):return len(api.bodies)

    def test_missing_local_diarizer_stops_before_upload_and_names_both_ways_out(self):
        api=self.mock(Api());self.local(missing=ASRResponseError('run: scr local setup diarize'))
        with self.assertRaisesRegex(ASRResponseError,'scr local setup diarize.*nothing was sent'):
            self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}})
        self.assertEqual(api.calls,[])

    def test_speakers_can_be_turned_off_without_a_local_diarizer(self):
        api=self.mock(Api());run=self.local(missing=ASRResponseError('not set up'))
        result=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}},'diarize':False},diarize=False,duration=3600)
        self.assertNotIn('화자',result);run.assert_not_called()

    def test_option_must_be_a_boolean(self):
        api=self.mock(Api())
        with self.assertRaisesRegex(ASRResponseError,'builtin or local'):
            self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'yes'}}})
        self.assertEqual(api.calls,[])

    @patch.dict('src.core.speech.local.diarization.DEFAULTS',{'overlap_min_seconds':0.5})
    def test_local_speakers_and_overlaps_at_any_length(self):
        api=self.mock(Api());self.local()
        result=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}},duration=3600)
        self.assertEqual(str(result).replace('[겹침] ',''),'[00:00] 화자 1: 안녕하세요.\n[00:01] 화자 2: 네, 반갑습니다.')
        self.assertEqual(str(result).count('[겹침]'),1)
        self.assertEqual([(o['start'],o['end']) for o in result.speaker_context['overlaps']],[(0.9,2)])
        self.assertNotIn('diarization_mode',self.mode(api))

    def test_speaker_choices_never_pay_for_the_transcript_again(self):
        api=self.mock(Api());run=self.local()
        first=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}})
        plain=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}},'diarize':False},diarize=False)
        other=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'},'local':{'diarizer':'community-1'}}})
        self.assertEqual(self.creates(api),1);self.assertEqual(str(first),str(other))
        self.assertNotIn('화자',plain);self.assertEqual(run.call_count,2)

    def test_built_in_speakers_are_a_separate_paid_result(self):
        api=self.mock(Api());self.local()
        # Over 15 minutes, and in responses stored by earlier versions, there are no Gemini labels to show.
        with patch.object(gemini,'asks_labels',return_value=False):
            self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}})
        self.run_request(FILE,api)
        self.assertEqual(self.creates(api),2)

    def test_failed_local_step_keeps_the_paid_transcript(self):
        api=self.mock(Api());self.local(found=[RuntimeError('worker died'),self.TURNS])
        with self.assertRaisesRegex(ASRResponseError,'worker died.*transcript is saved'):
            self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}},duration=3600)
        self.assertIn('화자 2',self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}},duration=3600))
        self.assertEqual(self.creates(api),1)

    def test_all_channels_used_is_reported(self):
        api=self.mock(Api());self.local(found={**self.TURNS,'channels_used':8})
        result=self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}})
        self.assertIn('speaker_limit_reached',[i['code'] for i in result.asr_issues])

    def test_replay_restores_local_speakers_without_the_diarizer(self):
        api=self.mock(Api());run=self.local()
        self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}});cache=self.leftovers('*/0.json')[0].parent
        raws=[(0,json.loads((cache/'0.json').read_text(encoding='utf-8')))]
        contract=json.loads((cache/'source.json').read_text(encoding='utf-8'))['contract']
        self.assertNotIn('local_speakers',raws[0][1])
        raws,speakers=gemini.replayed(contract,raws,cache)
        self.assertTrue(speakers);self.assertEqual(run.call_count,1)
        self.assertIn('chunk0/b: ',assemble(raws,FILE,gemini.GeminiAdapter(),True,speakers))

    def test_words_without_a_time_stay_unknown_beside_an_overlap(self):
        tokens=[{'text':'하나','speaker':None,'start_ms':0,'end_ms':500},{'text':' 둘','speaker':None,'start_ms':None,'end_ms':None},
                {'text':' 셋','speaker':None,'start_ms':1000,'end_ms':1500}]
        with patch.object(gemini,'_tokens',return_value=(tokens,'하나 둘 셋')):
            raw={'steps':[],'local_speakers':{'turns':self.TURNS['turns'],'overlaps':[{'start':1,'end':2,'speakers':['a','b']}],'speaker_limit_reached':False}}
            text=str(assemble([(0,raw)],FILE,gemini.GeminiAdapter(),True,True))
        self.assertIn('chunk0/?: 둘',text);self.assertIn('[겹침]',text)

    def test_default_uses_gemini_and_never_the_local_diarizer(self):
        api=self.mock(Api());run=self.local(missing=ASRResponseError('not set up'))
        self.assertIn('화자 2',self.run_request(FILE,api,{'provider_options':None},duration=900))
        self.assertEqual(self.mode(api)['diarization_mode'],'speaker');run.assert_not_called()

    def test_long_recording_is_transcribed_without_speakers_and_says_so(self):
        api=self.mock(Api());run=self.local()
        result=self.run_request(FILE,api,{'provider_options':None},duration=901)
        self.assertNotIn('화자',result);self.assertNotIn('diarization_mode',self.mode(api));run.assert_not_called()
        self.assertRegex(self.output.getvalue(),'NO speakers.*diarizer to local')
        self.assertNotIn('diarization_missing',[i['code'] for i in result.asr_issues])

    def test_long_recording_with_speakers_demanded_is_refused_before_upload(self):
        api=self.mock(Api())
        with self.assertRaisesRegex(ASRResponseError,'up to 15 minutes.*nothing was sent'):
            self.run_request(FILE,api,{'provider_options':None,'diarize':True},diarize=True,duration=901)
        self.assertEqual(api.calls,[])

    def test_choosing_local_later_reuses_a_long_paid_transcript(self):
        api=self.mock(Api());self.local()
        self.run_request(FILE,api,{'provider_options':None},duration=901)
        self.assertIn('화자 2',self.run_request(FILE,api,{'provider_options':{'gemini':{'diarizer':'local'}}},duration=901))
        self.assertEqual(self.creates(api),1)


class ReviewSettingsTests(unittest.TestCase):
    def test_longer_language_codes_are_for_gemini_only(self):
        from src.core.config.document import validate
        def settings(model):return {'stages':{'asr':{'model':model,'options':{'translation_target':'zh-Hans'}}}}
        validate(settings(TRANSLATE),Path('settings.json'))
        with self.assertRaisesRegex(ValueError,'translation_target'):validate(settings('soniox/stt-async-v6'),Path('settings.json'))

    def test_soniox_chosen_on_the_command_line_refuses_a_longer_code_from_settings(self):
        from src.core.speech.transcribers import modern
        with patch.object(modern,'stage',return_value={'options':{'translation_target':'zh-Hans'},'provider':'auto'}),\
             patch.object(modern,'get_audio_duration',return_value=10),\
             patch.object(modern.ModernTranscriber,'validate_audio_file',return_value=True),\
             patch('src.core.speech.adapters.single_request') as sent:
            with self.assertRaisesRegex(ValueError,'translation_target'):
                modern.ModernTranscriber(type('Config',(),{}),'soniox/stt-async-v6').transcribe('input.m4a')
        sent.assert_not_called()

    def test_websockets_floor_has_sync_keepalive(self):
        self.assertIn('websockets>=15',(Path(__file__).resolve().parents[1]/'requirements.txt').read_text())

    def test_discard_pending_help_covers_gemini(self):
        from src.core.presentation.cli import create_argument_parser
        action=next(a for a in create_argument_parser()._actions if '--discard-pending' in a.option_strings)
        for word in ('Gemini','Live'):self.assertIn(word,action.help)


class CliTests(unittest.TestCase):
    """`scr FILE --engine MODEL` from the argument parser to the saved transcript."""
    def repaired(self):
        from src.core.speech import repair
        config,folder=self.config,self.config.TRANSCRIPT_PATH
        config.COPY_TO_DOWNLOADS=False
        with sqlite3.connect(config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET summary_completed=1')
        with patch.object(repair,'Config',config),contextlib.redirect_stdout(io.StringIO()):self.assertEqual(repair.main(['1']),0)
        record=json.loads(next(folder.glob('*_job1_diarized_asr_status.json')).read_text(encoding='utf-8'))
        with sqlite3.connect(config.DB_PATH) as db:status=db.execute('SELECT status FROM transcription_jobs').fetchone()[0]
        return [i['code'] for i in record['issues']],status

    def run_cli(self,model,*extra,prepare=None,on_api=False):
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
        if prepare:prepare(api if on_api else live)
        self.config=config
        args=create_argument_parser().parse_args([str(audio),'--engine',model,'--no-summary','--no-translate','--no-downloads',*extra])
        settings={'stages':{'asr':{'provider':'auto','options':{'provider_options':{'gemini':{'send_speed':20,'diarizer':'builtin'}}}}}}
        with patch.object(models,'settings',return_value=settings),patch.object(modern,'credential',return_value='fixture'),\
             patch.object(gemini,'credential',return_value='fixture'),patch.object(gemini,'POLL_SECONDS',0.01),\
             patch.object(gemini,'BASE_URL',api.url+'/v1beta'),patch.object(gemini,'UPLOAD_URL',api.url+'/upload/v1beta/files'),\
             patch.object(gemini_live,'WS_URL',live.url),patch.object(gemini_live,'QUIET_SECONDS',0.3),\
             patch('src.core.presentation.cli.notion.is_configured',return_value=False),contextlib.redirect_stdout(io.StringIO()):
            # A prepared fault leaves a partial result, which the CLI reports as not successful.
            self.assertEqual(process_single_video(args.input,args,config),prepare is None)
        return (config.TRANSCRIPT_PATH/'meeting.txt').read_text(encoding='utf-8')

    def test_repair_keeps_a_partial_live_result_partial(self):
        from src.core.speech import repair
        def unfinished(live):live.unfinished=True
        self.run_cli(LIVE,prepare=unfinished)
        self.assertEqual(self.repaired(),(['unfinalized_speech'],'partial'))

    def test_repair_keeps_an_incomplete_file_result_partial(self):
        self.run_cli(FILE,prepare=lambda api:api.statuses.append('incomplete'),on_api=True)
        self.assertEqual(self.repaired(),(['incomplete_response'],'partial'))

    def test_file_model(self):
        self.assertIn('화자 2: 네, 반갑습니다.',self.run_cli(FILE,'--timestamp'))

    def test_live_transcription(self):
        self.assertEqual(self.run_cli(LIVE,'--timestamp'),'[00:00] w1. w2. w3. w4.')

    def test_live_translation(self):
        text=self.run_cli(TRANSLATE,'--translate-to','ko','--timestamp')
        self.assertIn('w4.',text);self.assertIn('  → 번1.',text)


if __name__=='__main__':unittest.main()
