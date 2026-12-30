"""Gemini Live API fed from a local file: live transcription and live translation.

Protocol shapes: ai.google.dev/api/live, /gemini-api/docs/live-api/live-transcribe and
/live-translate. The file is sent in pieces shorter than the connection limit, one session
each, cut where the audio is quiet. A finished piece is stored, so no audio is sent in two
sessions of one run and a later run continues with the first unfinished piece. Session
resumption handles are not used: the Gemini API does not say which audio a handle covers.
"""
from array import array
import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave

from src.core.speech.audio import format_timestamp
from src.core.speech.checkpoint import ASRResponseError,write_json
from src.core.speech.sentences import CLOSERS,TERMINATORS
from src.core.speech.gemini import GeminiAdapter,api_key,options_for,redact

WS_URL='wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'
TRANSCRIBE_MODEL='google/gemini-transcribe-live-1'
TRANSLATE_MODEL='google/gemini-4-live-translate'
# Connections last 10 minutes for transcription and 60 for translation.
PIECE_SECONDS={TRANSCRIBE_MODEL:5*60,TRANSLATE_MODEL:15*60}
RATE=16000
OUTPUT_RATE=24000
CHUNK=3200              # 100 ms of 16 kHz 16-bit mono
CUT_SEARCH_SECONDS=20
GO_AWAY_SECONDS=5
# A voice activity without words that ended this long before the next one began was noise.
NOISE_GAP_MS=5000
# The translation trails the speech and stops with the input, so silence follows each part.
TRAILING_SECONDS=6
SETUP_TIMEOUT=30
QUIET_SECONDS=5         # this long without words or audible audio ends a stream
DRAIN_SECONDS=120
NO_SPACE_ENDS=('。','？','！')


def _energy(block):
    samples=array('h',block[:len(block)//2*2])
    if sys.byteorder=='big':samples.byteswap()
    return sum(map(abs,samples))/max(1,len(samples))


def quiet_cut(stream,low,high):
    """Byte offset of the quietest 100 ms in [low, high); the latest one among equals."""
    stream.seek(low);best=None;offset=low
    while offset<high:
        block=stream.read(min(CHUNK,high-offset))
        if not block:break
        value=_energy(block)
        if best is None or value<=best[0]:best=(value,offset+len(block))
        offset+=len(block)
    return best[1] if best else high


def target_code(value):
    """BCP-47 casing, for example zh-Hans and pt-BR."""
    head,*rest=value.split('-')
    return '-'.join([head.lower()]+[p.title() if len(p)==4 else p.upper() for p in rest])


def _ends(text):
    return text.rstrip().rstrip(CLOSERS)[-1:] in tuple(TERMINATORS)


def _count(text):
    """Sentences in text, an unfinished last one included."""
    parts=re.split(r'[。？！]+|[.?!]+(?=\s|["\'”’)\]]|$)',text)
    return sum(any(c.isalnum() for c in part) for part in parts)


def translation_missing(events,target):
    """Signs that speech in another language was left without its translation.

    The service pairs nothing, so this cannot see every loss: a translation that stops at the end
    of one of its own sentences after all the speech had arrived looks complete.
    """
    def primary(code):return str(code or '').split('-')[0].lower()
    inputs=[i for i,e in enumerate(events) if e['type']=='input' and primary(e.get('language'))!=primary(target)]
    if not inputs:return False
    outputs=[i for i,e in enumerate(events) if e['type']=='output']
    if not outputs:return True
    finished=_ends(events[outputs[-1]]['text'])
    if inputs[-1]>outputs[-1]:
        # A final may simply arrive after its translation: then the sentences are all there.
        said=_count(' '.join(events[i]['text'] for i in inputs))
        return not (finished and _count(' '.join(events[i]['text'] for i in outputs))>=said)
    return _ends(events[inputs[-1]]['text']) and not finished


def setup_message(model,options):
    name='models/'+model.split('/',1)[1]
    hints={'languageCodes':[options['language'].lower()]} if options.get('language') else {}
    setup={'model':name,'inputAudioTranscription':hints}
    if model==TRANSLATE_MODEL:
        setup['inputAudioTranscription']={}
        setup['outputAudioTranscription']={}
        setup['generationConfig']={'responseModalities':['AUDIO'],'translationConfig':{
            'targetLanguageCode':target_code(options['translation_target']),'echoTargetLanguage':False}}
    else:setup['generationConfig']={'responseModalities':['TEXT']}
    return {'setup':setup}


def connect(url,key):
    from websockets.sync.client import connect as open_socket
    return open_socket(url,additional_headers={'x-goog-api-key':key},max_size=None,open_timeout=10,close_timeout=5)


def _closed(error):
    frame=getattr(error,'rcvd',None)
    return redact(f'close {frame.code} {frame.reason}'.strip()) if frame else type(error).__name__


class Session:
    """One connection: send [start, end) of the audio and collect what comes back."""
    def __init__(self,model,options,stream,start,end,audio_out=None):
        self.model=model;self.options=options;self.stream=stream
        self.start=start;self.end=end;self.position=start;self.audio_out=audio_out
        self.events=[];self.interim='';self.usage=None;self.last=0.0;self.shown=''
        self.go_away=False;self.voices=[];self.silence=bytearray()
        self.issues=[]

    def _stamp(self,value):
        try:return round(self.start/32+float(str(value).removesuffix('s'))*1000)
        except ValueError:return None

    def _activity(self):
        """(start of the activity this final belongs to, whether that is a guess).

        The service names no activity in a final. The oldest one still open is taken; it is certain
        only when it is the only one or words were heard while it was the latest.
        """
        def noise(here,after):
            return (not here['spoken'] and None not in (here['end'],after['start'])
                    and after['start']-here['end']>NOISE_GAP_MS)
        self.voices=[v for i,v in enumerate(self.voices) if i+1==len(self.voices) or not noise(v,self.voices[i+1])]
        if not self.voices:return None,False
        first=self.voices.pop(0)
        doubt=first['doubt'] or bool(self.voices) and not first['spoken']
        if doubt and self.voices:self.voices[0]['doubt']=True
        return first['start'],doubt

    def handle(self,raw):
        message=redact(json.loads(raw))
        if 'goAway' in message and not self.go_away:
            self.go_away=True
            low=self.position;high=min(self.end,low+GO_AWAY_SECONDS*RATE*2)
            here=self.stream.tell();self.end=quiet_cut(self.stream,low,high) if high>low else low;self.stream.seek(here)
            print('[live] server is closing the connection; continuing on a new one',flush=True)
        # Finals carry no offsets; the voice activity signal says where the utterance began.
        voice=message.get('voiceActivity') or {}
        if voice.get('type')=='ACTIVITY_START':
            self.voices.append({'start':self._stamp(voice.get('audioOffset')),'end':None,'spoken':False,'doubt':False})
        elif voice.get('type')=='ACTIVITY_END' and self.voices:
            self.voices[-1]['end']=self._stamp(voice.get('audioOffset'))
        if message.get('usageMetadata'):self.usage=message['usageMetadata']
        content=message.get('serverContent') or {}
        interim=(content.get('interimInputTranscription') or {}).get('text')
        if interim:
            self.interim=interim;self.last=time.monotonic()
            # Words are being heard for the latest activity: unlike noise, it will get a final.
            if self.voices:self.voices[-1]['spoken']=True
            if sys.stdout.isatty():print('\r\033[K  '+interim[-70:],end='',flush=True)
        for field,kind in (('inputTranscription','input'),('outputTranscription','output')):
            value=content.get(field)
            if not value:continue
            self.last=time.monotonic()
            if kind=='input':self.interim=''
            if not value.get('text'):continue
            event={'type':kind,'text':value['text'],'start_ms':self._stamp(value.get('startOffset')),
                   'end_ms':self._stamp(value.get('endOffset'))}
            if kind=='input':
                event['language']=value.get('languageCode')
                began,doubt=self._activity()
                if event['start_ms'] is None and began is not None:
                    event.update(start_ms=began,end_ms=began)
                    if doubt:event['approximate']=True
            # With no server time at all, the audio position on arrival is the closest known one.
            if event['start_ms'] is None:
                event.update(start_ms=self.position//32,end_ms=self.position//32,approximate=True)
            self.events.append(event)
            self._show(kind,value['text'])
        for part in (content.get('modelTurn') or {}).get('parts') or []:
            data=(part.get('inlineData') or {}).get('data')
            if not data:continue
            data=base64.b64decode(data)
            # The translator keeps sending digital silence after the speech has ended: it neither
            # holds the stream open nor ends up at the end of the saved audio.
            if not any(data):
                if self.audio_out:self.silence+=data
                continue
            self.last=time.monotonic()
            if self.audio_out:
                self.audio_out.write(self.silence+data);self.silence.clear()

    def _show(self,kind,text):
        if sys.stdout.isatty():print('\r\033[K',end='')
        arrow='  → ' if kind=='output' else ''
        print(f'[live {format_timestamp(self.position/32000)}] {arrow}{text.strip()}',flush=True)

    def run(self):
        from websockets.exceptions import ConnectionClosed,WebSocketException
        try:socket=connect(WS_URL,api_key())
        except (OSError,WebSocketException,TimeoutError) as error:
            status=getattr(getattr(error,'response',None),'status_code',None)
            raise ASRResponseError(f'Gemini Live connection failed ({"HTTP "+str(status) if status else type(error).__name__}); no audio was sent') from None
        with socket:
            try:
                socket.send(json.dumps(setup_message(self.model,self.options)))
                deadline=time.monotonic()+SETUP_TIMEOUT
                while 'setupComplete' not in json.loads(socket.recv(timeout=max(0,deadline-time.monotonic()))):pass
            except (ConnectionClosed,TimeoutError) as error:
                raise ASRResponseError(f'Gemini Live setup failed ({_closed(error)}); no audio was sent') from None
            ended=False
            try:
                interval=CHUNK/(RATE*2)/float(options_for(self.options).get('send_speed',1.0))
                due=time.monotonic();self.stream.seek(self.start)
                def send(block,due):
                    socket.send(json.dumps({'realtimeInput':{'audio':{
                        'data':base64.b64encode(block).decode('ascii'),'mimeType':f'audio/pcm;rate={RATE}'}}}))
                    while True:
                        try:self.handle(socket.recv(timeout=max(0,due-time.monotonic())))
                        except TimeoutError:return
                        if time.monotonic()>=due:return
                while self.position<self.end:
                    block=self.stream.read(min(CHUNK,self.end-self.position))
                    if not block:break
                    self.position+=len(block);due+=interval
                    send(block,due)
                for _ in range(int(TRAILING_SECONDS*RATE*2/CHUNK) if self.model==TRANSLATE_MODEL else 0):
                    due+=interval;send(bytes(CHUNK),due)
                socket.send(json.dumps({'realtimeInput':{'audioStreamEnd':True}}));ended=True
                self.last=time.monotonic();limit=self.last+DRAIN_SECONDS
                while True:
                    wait=min(self.last+QUIET_SECONDS,limit)-time.monotonic()
                    if wait<=0:
                        if self.last+QUIET_SECONDS>limit:self.issues.append('drain_timeout')
                        break
                    try:self.handle(socket.recv(timeout=wait))
                    except TimeoutError:pass
            except ConnectionClosed as error:
                frame=error.rcvd
                if ended and frame and frame.code==1000:pass
                # Only a close the server announced after the whole stream, with nothing still being
                # recognised, leaves a part worth keeping. Anything else is sent again by the next run.
                elif ended and frame and self.events and not self.interim:self.issues.append('connection_closed_early')
                else:
                    raise ASRResponseError(
                        f'Gemini Live connection lost ({_closed(error)}) after sending {format_timestamp((self.position-self.start)/32000)} '
                        f'of the part starting at {format_timestamp(self.start/32000)}; not retried. It may have been billed. '
                        'Run the same command again to continue from that part') from None
        if self.model==TRANSLATE_MODEL and translation_missing(self.events,self.options['translation_target']):
            self.issues.append('translation_missing')
        return {'start':self.start,'end':self.position,'events':self.events,'usage':self.usage,
                'unfinalized':self.interim,'issues':self.issues}


def tokens_of(raw):
    """Stored pieces as the token shape sentences() reads. Interim text is never among them."""
    translate=raw.get('model')==TRANSLATE_MODEL
    tokens=[];last={}
    for piece in raw['pieces']:
        fresh=set()
        for event in piece['events']:
            kind=event['type'];text=event['text'];previous=last.get(kind,'')
            # Transcription finals are whole utterances; translation fragments carry their own spacing
            # except where one session's text meets the next one's.
            if (previous and not previous[-1:].isspace() and not text[:1].isspace()
                    and not previous.endswith(NO_SPACE_ENDS) and (not translate or kind not in fresh)):
                text=' '+text
            fresh.add(kind);last[kind]=text
            tokens.append({'text':text,'speaker':None,'start_ms':event.get('start_ms'),'end_ms':event.get('end_ms'),
                           'translation_status':'translation' if kind=='output' else 'original'})
    return tokens


class GeminiLiveAdapter(GeminiAdapter):
    """`root/segments` holds the finished pieces until the whole transcript is stored."""
    streams=True
    def __init__(self,root=None):
        super().__init__(None)
        self.folder=Path(root)/'segments' if root else None
        self.translated=None

    def _undeleted(self):
        return self.folder.parent.parent/'gemini-undeleted' if self.folder else None

    def tidy(self,result):
        self._retry_deletions()
        # Only pieces that are already inside the stored transcript go; a stopped --force run keeps its own.
        try:stored=json.loads(result.read_text(encoding='utf-8'))['pieces']==self._pieces()
        except (OSError,ValueError,KeyError,TypeError):stored=False
        if stored:self._clear()

    def abandon(self):self._clear()

    def finish(self):self._clear()

    def _clear(self):
        if self.folder:shutil.rmtree(self.folder,ignore_errors=True)

    def _pieces(self):
        if not self.folder or not self.folder.is_dir():return []
        return [json.loads(p.read_text(encoding='utf-8')) for p in sorted(self.folder.glob('*.json'))]

    def request(self,path,model,options,diarize):
        api_key()
        keep_audio=model==TRANSLATE_MODEL and bool(options_for(options).get('save_translated_audio'))
        with tempfile.TemporaryDirectory(prefix='scribe-gemini-live-') as temporary:
            temporary=Path(temporary);pcm=temporary/'audio.pcm'
            subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(path),'-vn','-ac','1','-ar',str(RATE),
                            '-f','s16le',str(pcm)],check=True,capture_output=True,timeout=3600)
            total=pcm.stat().st_size//2*2
            if not total:raise ASRResponseError('No audio in the input')
            folder=self.folder or temporary/'segments';folder.mkdir(parents=True,exist_ok=True)
            self.folder=folder
            pieces=self._pieces();position=pieces[-1]['end'] if pieces else 0
            if position:print(f'Resuming Gemini Live at {format_timestamp(position/32000)}',flush=True)
            limit=int(PIECE_SECONDS[model]*RATE)*2
            print(f'Streaming {format_timestamp(total/32000)} of audio to {model} at '
                  f'{float(options_for(options).get("send_speed",1.0)):g}x real time',flush=True)
            with pcm.open('rb') as stream:
                while position<total:
                    end=total
                    if total-position>limit:
                        end=quiet_cut(stream,position+limit-int(CUT_SEARCH_SECONDS*RATE)*2,position+limit)
                    audio=folder/f'{len(pieces):05d}.pcm'
                    with (audio.open('wb') if keep_audio else _Nothing()) as out:
                        piece=Session(model,options,stream,position,end,out if keep_audio else None).run()
                    if piece['end']<=position:raise ASRResponseError('Gemini Live closed before any audio was accepted')
                    write_json(folder/f'{len(pieces):05d}.json',piece)
                    pieces.append(piece);position=piece['end']
                    if piece['unfinalized']:
                        print(f'[warn] the server did not finalize the last words before {format_timestamp(position/32000)}; '
                              'they are not in the transcript',flush=True)
                    for code in piece['issues']:
                        print(f'[warn] {code} in the part ending at {format_timestamp(position/32000)}; '
                              'the transcript is marked partial',flush=True)
            if keep_audio:self.translated=self._save_audio(folder)
        return {'model':model,'pieces':pieces}

    def _save_audio(self,folder):
        parts=sorted(folder.glob('*.pcm'))
        if not parts:return None
        target=folder.parent/'translated.wav'
        with wave.open(str(target),'wb') as out:
            out.setnchannels(1);out.setsampwidth(2);out.setframerate(OUTPUT_RATE)
            for part in parts:
                with part.open('rb') as stream:
                    for block in iter(lambda:stream.read(1024*1024),b''):out.writeframes(block)
        print(f'Translated audio saved: {target}',flush=True)
        return target


class _Nothing:
    def __enter__(self):return None
    def __exit__(self,*args):return False
