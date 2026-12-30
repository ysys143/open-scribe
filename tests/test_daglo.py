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


if __name__=='__main__':unittest.main()
