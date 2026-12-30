"""Gemini API file transcription: upload, background interaction, poll, fetch, delete.

Request shapes: ai.google.dev/gemini-api/docs/transcribe, /docs/files, /api/interactions-api
and /docs/background-execution.
"""
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid
from urllib.parse import quote,quote_plus
import httpx

from src.core.providers.models import _retry_after,credential
from src.core.speech.adapters import SpeechAdapter
from src.core.speech.checkpoint import ASRResponseError,write_json
from src.core.speech.sentences import CLOSERS,TERMINATORS
from src.core.speech.soniox import SonioxAdapter,UncertainOutcome

BASE_URL='https://generativelanguage.googleapis.com/v1beta'
UPLOAD_URL='https://generativelanguage.googleapis.com/upload/v1beta/files'
API_REVISION='2026-05-20'
FILE_MODEL='google/gemini-transcribe-1'
MAX_SECONDS=8*3600
DIARIZE_MAX_SECONDS=15*60
MAX_BYTES=2*1024**3
POLL_SECONDS=3
READ_BACKOFF=(2,5)
FILE_LIFETIME=48*3600          # the Files API removes an upload by itself after this
JOB_HINT=('If Google made the job, it and its result are kept there (55 days on the paid tier, 1 on the free tier) '
          'and the API cannot list it: find and delete it at https://aistudio.google.com/logs')
MIME={'.wav':'audio/wav','.mp3':'audio/mp3','.aif':'audio/aiff','.aiff':'audio/aiff','.aac':'audio/aac',
      '.ogg':'audio/ogg','.flac':'audio/flac','.m4a':'audio/m4a','.opus':'audio/opus','.webm':'audio/webm'}


def api_key():
    key=credential('gemini')
    if not key:raise ASRResponseError('Configure providers.gemini.api_key_file (GEMINI_API_KEY)')
    return key


def redact(value):
    """Google error messages can quote the key: remove it from whatever the server sends back."""
    key=credential('gemini')
    if not key:return value
    forms=sorted({key,quote(key,safe=''),quote(key),quote_plus(key)},key=len,reverse=True)
    pattern=re.compile('|'.join(map(re.escape,forms)),re.IGNORECASE)
    def walk(item):
        if isinstance(item,str):return pattern.sub('[redacted]',item)
        if isinstance(item,dict):return {walk(k):walk(v) for k,v in item.items()}
        if isinstance(item,list):return [walk(v) for v in item]
        return item
    return walk(value)


def options_for(options):
    return (options.get('provider_options') or {}).get('gemini',{})


def cache_identity(options):
    """How fast or how long to wait does not change the result, so it must not orphan paid work."""
    identity={k:v for k,v in options.items() if k!='request_timeout_seconds'}
    if 'provider_options' in identity:
        providers=dict(identity['provider_options'] or {})
        kept={k:v for k,v in providers.pop('gemini',{}).items() if k!='send_speed'}
        if kept:providers['gemini']=kept
        identity['provider_options']=providers or None
    return identity


def prepare(model,options,diarize,duration,root):
    """Check the documented limits before anything is sent, and return the model's adapter."""
    if model!=FILE_MODEL:
        from src.core.speech.gemini_live import GeminiLiveAdapter,TRANSLATE_MODEL
        if model==TRANSLATE_MODEL and not options.get('translation_target'):
            raise ASRResponseError(model+' needs a target language: --translate-to LANG or stages.asr.options.translation_target')
        speed=options_for(options).get('send_speed',1.0)
        if isinstance(speed,bool) or not isinstance(speed,(int,float)) or not math.isfinite(speed) or speed<=0:
            raise ASRResponseError('stages.asr.options.provider_options.gemini.send_speed must be a positive number')
        return GeminiLiveAdapter(Path(root))
    if duration>MAX_SECONDS:raise ASRResponseError('Input exceeds the gemini-transcribe-1 8 hour limit; not split')
    if diarize and duration>DIARIZE_MAX_SECONDS:
        raise ASRResponseError(
            f'gemini-transcribe-1 separates speakers only up to 15 minutes (input is {duration/60:.1f} minutes); nothing was sent. '
            'Set stages.asr.options.diarize to false for a transcript without speakers, '
            'or use --engine soniox/stt-async-v6 to keep them')
    return GeminiAdapter(Path(root)/'pending.json')


def _milliseconds(value):
    """A duration string such as "1.200s"."""
    try:return round(float(str(value).removesuffix('s'))*1000)
    except ValueError:return None


def _tokens(steps):
    """word_info annotations as the token shape sentences() reads, keeping the text's own spacing."""
    tokens=[];texts=[]
    for step in steps:
        if not isinstance(step,dict) or step.get('type')!='model_output':continue
        for content in step.get('content') or []:
            if not isinstance(content,dict) or content.get('type')!='text':continue
            text=content.get('text') or '';texts.append(text)
            words=[a for a in content.get('annotations') or [] if isinstance(a,dict) and a.get('type')=='word_info']
            data=text.encode('utf-8');position=0;pieces=[]
            # start_index and end_index are UTF-8 byte offsets into content.text.
            for word in words:
                end=word.get('end_index')
                if not isinstance(end,int) or not position<end<=len(data):break
                try:pieces.append(data[position:end].decode('utf-8'))
                except UnicodeDecodeError:break
                position=end
                # Punctuation between two words belongs to the earlier one.
                if len(pieces)>1:
                    mark=pieces[-1][:len(pieces[-1])-len(pieces[-1].lstrip(CLOSERS+TERMINATORS+',;:、，…'))]
                    pieces[-2]+=mark;pieces[-1]=pieces[-1][len(mark):]
            if len(pieces)==len(words) and words:
                try:pieces[-1]+=data[position:].decode('utf-8')
                except UnicodeDecodeError:pass
            else:
                pieces=[(' ' if i else '')+str(w.get('text') or '') for i,w in enumerate(words)]
            # The text is the record: where the words do not spell it, keep it whole and say so.
            if text.strip() and ''.join(''.join(pieces).split())!=''.join(text.split()):
                speakers={w.get('speaker') for w in words}
                tokens.append({'text':(' ' if tokens else '')+text,'speaker':speakers.pop() if len(speakers)==1 else None,
                               'start_ms':_milliseconds(words[0].get('start_offset')) if words else None,
                               'end_ms':_milliseconds(words[-1].get('end_offset')) if words else None,'mismatch':True})
                continue
            if pieces and tokens and not pieces[0][:1].isspace():pieces[0]=' '+pieces[0]
            for word,piece in zip(words,pieces):
                tokens.append({'text':piece,'speaker':word.get('speaker'),
                               'start_ms':_milliseconds(word.get('start_offset')),'end_ms':_milliseconds(word.get('end_offset'))})
    return tokens,' '.join(t.strip() for t in texts if t.strip())


class GeminiAdapter(SpeechAdapter):
    """`state` keeps the remote ids so an interrupted run resumes instead of paying twice."""
    def __init__(self,state=None):
        self.state=Path(state) if state else None
        self.remote={}

    def normalize(self,data):
        if isinstance(data,dict) and 'pieces' in data:
            from src.core.speech.gemini_live import tokens_of
            tokens=tokens_of(data)
        elif isinstance(data,dict) and isinstance(data.get('steps'),list):
            tokens,text=_tokens(data['steps'])
            if not tokens:return super().normalize({'text':text})
        else:return super().normalize(data)
        if not tokens:return super().normalize({'text':''})
        source=''.join(t['text'] for t in tokens if t.get('translation_status')!='translation')
        return SonioxAdapter().normalize({'tokens':tokens,'text':source,'verbatim_spacing':True})

    def issues(self,raw):
        if not isinstance(raw,dict):return []
        status=raw.get('status')
        found=[{'code':'incomplete_response','status':status}] if status in ('incomplete','requires_continuation') else []
        if isinstance(raw.get('steps'),list) and any(t.get('mismatch') for t in _tokens(raw['steps'])[0]):
            found.append({'code':'word_annotations_mismatch'})
        for piece in raw.get('pieces') or []:
            codes=(['unfinalized_speech'] if piece.get('unfinalized') else [])+piece.get('issues',[])
            found+=[{'code':code,'start':piece['start']/32000,'end':piece['end']/32000} for code in codes]
        return found

    def _client(self,timeout):
        api_key()
        return httpx.Client(timeout=httpx.Timeout(timeout,connect=10))

    def _headers(self):
        return {'x-goog-api-key':api_key(),'Api-Revision':API_REVISION}

    def _send(self,client,step,method,url,headers,content=None,json_body=None):
        """A request that creates something: sent again only when the server refused it (429)."""
        for attempt in range(len(READ_BACKOFF)+1):
            try:response=client.request(method,url,headers=headers,content=content() if content else None,json=json_body)
            except httpx.HTTPError as error:
                raise UncertainOutcome(f'Gemini {step} outcome uncertain ({type(error).__name__}); not retried') from None
            if response.status_code!=429 or attempt==len(READ_BACKOFF):break
            wait=_retry_after(response)
            wait=READ_BACKOFF[attempt] if wait is None else wait
            print(f'[retry] gemini {step} rate limited; retry in {wait:g}s',flush=True)
            time.sleep(wait)
        if response.status_code>=500:raise UncertainOutcome(f'Gemini {step} HTTP {response.status_code}; not retried')
        if response.status_code>=400:raise ASRResponseError(f'Gemini {step} HTTP {response.status_code}{_reason(response)}; not retried')
        return response

    def _get(self,client,url):
        for attempt in range(len(READ_BACKOFF)+1):
            try:
                response=client.get(url,headers=self._headers())
                if response.status_code!=429 and response.status_code<500:break
                reason='HTTP '+str(response.status_code)
            except httpx.HTTPError as error:reason=type(error).__name__
            if attempt==len(READ_BACKOFF):
                raise ASRResponseError(f'Gemini status check failed ({reason}); run the same command again to resume')
            print(f'[retry] gemini read failed ({reason}); retry in {READ_BACKOFF[attempt]}s',flush=True)
            time.sleep(READ_BACKOFF[attempt])
        return response

    def _delete(self,client,remote):
        """Try both deletions, interaction first; return what is still on the server."""
        left={}
        for key,prefix in (('interaction_id','interactions/'),('file','')):
            if not remote.get(key):continue
            try:
                status=client.delete(f'{BASE_URL}/{prefix}{remote[key]}',headers=self._headers()).status_code
                failed=status>=400 and status!=404    # 403 is a missing permission: the data may still be there
            except httpx.HTTPError:failed=True
            if failed:left[key]=remote[key]
        return left

    def _undeleted(self):
        # Shared by every recording, so any later Gemini run can finish the job.
        return self.state.parent.parent/'gemini-undeleted' if self.state else None

    def _discard(self,client,remote):
        left=self._delete(client,remote)
        if not left:return
        folder=self._undeleted()
        if folder:
            write_json(folder/(hashlib.sha256(json.dumps(left,sort_keys=True).encode()).hexdigest()+'.json'),
                       {**left,'since':time.time()})
        ids=', '.join(f'{key} {value}' for key,value in left.items())
        print(f'[warn] gemini did not delete {ids}; it is tried again on the next Gemini run',flush=True)

    def _pending(self):
        if not self.state or not self.state.is_file():return {}
        return json.loads(self.state.read_text(encoding='utf-8'))

    def _remember(self,value):
        if self.state:write_json(self.state,value)

    def _forget(self):
        if self.state:self.state.unlink(missing_ok=True)

    def _retry_deletions(self):
        folder=self._undeleted()
        waiting=sorted(folder.glob('*.json')) if folder and folder.is_dir() else []
        if not waiting or not credential('gemini'):return
        with self._client(30) as client:
            for path in waiting:
                try:record=json.loads(path.read_text(encoding='utf-8'));since=record.get('since') or time.time()
                except (OSError,ValueError,AttributeError):continue
                left=self._delete(client,record)
                if time.time()-since>FILE_LIFETIME:left.pop('file',None)
                if left:write_json(path,{**left,'since':since})
                else:path.unlink(missing_ok=True)

    def tidy(self,result):
        """Retry failed deletions, and remove the remote copy of a job whose result is already in `result`."""
        pending=self._pending();job=pending.get('interaction_id')
        try:stored=bool(job) and json.loads(result.read_text(encoding='utf-8')).get('id')==job
        except (OSError,ValueError,AttributeError):stored=False
        self._retry_deletions()
        if not stored or not credential('gemini'):return
        with self._client(30) as client:
            self._discard(client,pending);self._forget()

    def abandon(self):
        """Give up an unfinished job so the next request starts over (and is billed again)."""
        pending=self._pending()
        if not pending:return
        with self._client(30) as client:
            if pending.get('interaction_id'):
                try:client.post(f'{BASE_URL}/interactions/{pending["interaction_id"]}/cancel',headers=self._headers())
                except httpx.HTTPError:pass
            self._discard(client,pending)
        self._forget()

    def finish(self):
        """Call only after the transcript is stored locally."""
        if not self.remote:return
        with self._client(30) as client:self._discard(client,self.remote)
        self._forget()

    def _upload(self,client,path,mime):
        size=path.stat().st_size
        if size>MAX_BYTES:raise ASRResponseError('Gemini Files API input exceeds 2 GB; not split')
        # The name is chosen here so an upload whose answer is lost can still be deleted.
        name='files/scribe-'+uuid.uuid4().hex[:24]
        self._remember({'file':name})
        try:
            start=self._send(client,'upload','POST',UPLOAD_URL,
                {'x-goog-api-key':api_key(),'X-Goog-Upload-Protocol':'resumable','X-Goog-Upload-Command':'start',
                 'X-Goog-Upload-Header-Content-Length':str(size),'X-Goog-Upload-Header-Content-Type':mime},
                json_body={'file':{'name':name,'display_name':'open-scribe'}})
        except UncertainOutcome:
            self._discard(client,{'file':name});self._forget();raise
        except ASRResponseError:
            self._forget();raise      # refused: no file was made
        try:
            url=start.headers.get('x-goog-upload-url')
            if not url:raise UncertainOutcome('Gemini upload returned no upload URL')
            def body():
                sent=0;last=-1
                with path.open('rb') as stream:
                    for block in iter(lambda:stream.read(1024*1024),b''):
                        sent+=len(block);percent=int(sent*100/max(1,size))
                        if percent//10!=last:
                            last=percent//10;print(f'Upload {percent}% (client bytes: {sent}/{size})',flush=True)
                        yield block
            response=self._send(client,'upload','POST',url,
                {'Content-Length':str(size),'X-Goog-Upload-Offset':'0','X-Goog-Upload-Command':'upload, finalize'},content=body)
            try:info=response.json()['file'];info['uri']
            except (ValueError,KeyError,TypeError):raise UncertainOutcome('Gemini upload returned no file') from None
            started=time.monotonic()
            while info.get('state')=='PROCESSING':
                if time.monotonic()-started>300:raise ASRResponseError('Gemini file still processing after 300s')
                time.sleep(POLL_SECONDS)
                response=self._get(client,f'{BASE_URL}/{name}')
                if response.status_code>=400:
                    raise ASRResponseError(f'Gemini file check HTTP {response.status_code}{_reason(response)}')
                try:info=response.json();info['uri']
                except (ValueError,KeyError,TypeError):raise ASRResponseError('Gemini returned an unreadable file state') from None
            if info.get('state')=='FAILED':raise ASRResponseError('Gemini could not process the uploaded file')
        except ASRResponseError:
            # No inference was requested yet: remove what may be there and start over next time.
            self._discard(client,{'file':name});self._forget();raise
        return info

    def _create(self,client,path,model,options,diarize):
        with tempfile.TemporaryDirectory(prefix='scribe-gemini-') as temporary:
            mime=MIME.get(path.suffix.lower())
            if not mime:
                converted=Path(temporary)/'audio.flac'
                subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(path),'-vn','-ac','1','-ar','16000',str(converted)],
                               check=True,capture_output=True,timeout=3600)
                path=converted;mime='audio/flac'
            info=self._upload(client,path,mime)
        mode={'type':'verbatim','timestamp_granularities':['word']}
        if diarize:mode['diarization_mode']='speaker'
        config={'mode':mode}
        if options.get('language'):config['language_codes']=[options['language'].lower()]
        body={'model':model.split('/',1)[1],
              'input':[{'type':'audio','uri':info['uri'],'mime_type':info.get('mimeType') or mime}],
              'generation_config':{'transcription_config':config},'background':True,'store':True}
        remote={'file':info.get('name') or self._pending()['file']}
        # Written before the request: a run stopped here must not send it a second time on its own.
        self._remember({**remote,'creating':True})
        try:
            response=self._send(client,'create','POST',BASE_URL+'/interactions',self._headers(),json_body=body)
            try:job=response.json();remote['interaction_id']=str(job['id']).removeprefix('interactions/')
            except (ValueError,KeyError,TypeError):raise UncertainOutcome('Gemini create returned no id; not retried') from None
        except UncertainOutcome as error:
            # The job cannot be looked up, so nothing is left to resume: remove the recording, keep the marker.
            self._discard(client,remote);self._remember({'creating':True})
            raise ASRResponseError(f'{error}. It may have been billed; --discard-pending sends it again. {JOB_HINT}') from None
        except ASRResponseError:
            self._discard(client,remote);self._forget();raise
        self._remember(remote)
        return remote

    def request(self,path,model,options,diarize):
        timeout=options.get('request_timeout_seconds',1800)
        with self._client(timeout) as client:
            pending=self._pending()
            if pending.get('interaction_id'):
                print('Resuming Gemini interaction '+pending['interaction_id'],flush=True);remote=pending
            elif pending.get('creating'):
                if pending.get('file'):self._discard(client,pending);self._remember({'creating':True})
                raise ASRResponseError('An earlier Gemini request for this file has an unknown outcome and may have been billed; '
                                       'not sent again. Use --discard-pending to send it again. '+JOB_HINT)
            else:
                if pending.get('file'):self._discard(client,pending);self._forget()
                remote=self._create(client,path,model,options,diarize)
            self.remote=remote
            url=f'{BASE_URL}/interactions/{remote["interaction_id"]}'
            started=time.monotonic();reported=None
            while True:
                response=self._get(client,url)
                if response.status_code==404:
                    self._discard(client,remote);self._forget()
                    raise ASRResponseError('Gemini interaction no longer exists; run the same command again to start over')
                if response.status_code>=400:
                    raise ASRResponseError(f'Gemini read HTTP {response.status_code}{_reason(response)}; run the same command again to resume')
                try:job=redact(response.json());status=job['status']
                except (ValueError,KeyError,TypeError):raise ASRResponseError('Gemini returned an unreadable status; run again to resume') from None
                if status in ('completed','incomplete','requires_continuation'):break
                # Only a known failure removes the paid job; anything else is waited for and kept.
                if status in ('failed','cancelled'):
                    self._discard(client,remote);self._forget()
                    raise ASRResponseError(f'Gemini transcription {status}: {job.get("error")}')
                elapsed=int(time.monotonic()-started)
                if elapsed>=timeout:
                    raise ASRResponseError(f'Gemini still {status} after {timeout}s; run the same command again to resume')
                if reported is None or elapsed-reported>=15:
                    reported=elapsed;print(f'Gemini {status}: {elapsed}s',flush=True)
                time.sleep(POLL_SECONDS)
            # Nothing is stored or deleted for a result that cannot be read.
            if not isinstance(job.get('steps'),list):raise ASRResponseError('Gemini returned an unreadable transcript; run again to resume')
            return {**job,'id':remote['interaction_id']}


def _reason(response):
    """The server's own error message, without the key and then shortened."""
    try:return ': '+redact(str(response.json()['error']['message']))[:300]
    except (ValueError,KeyError,TypeError):return ''
