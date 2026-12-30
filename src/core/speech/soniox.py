"""Soniox asynchronous file transcription: upload, create, poll, fetch tokens, delete."""
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import quote
import httpx

from src.core.providers.models import _retry_after,credential
from src.core.speech.adapters import SpeechAdapter,UploadProgress
from src.core.speech.checkpoint import ASRResponseError,write_json

BASE_URL='https://api.soniox.com/v1'
MAX_SECONDS=300*60
POLL_SECONDS=3
READ_BACKOFF=(2,5)


class UncertainOutcome(ASRResponseError):
    """The server may or may not have acted on a request."""


def check_settings(options):
    chosen=(options.get('provider_options') or {}).get('soniox') or {}
    unknown=sorted(set(chosen)-{'diarizer'})
    if unknown:
        raise ASRResponseError(f'Unknown stages.asr.options.provider_options.soniox setting: {", ".join(unknown)}; '
                               'the valid one is diarizer')
    if chosen.get('diarizer','builtin') not in ('builtin','local'):
        raise ASRResponseError('stages.asr.options.provider_options.soniox.diarizer must be builtin or local')


def without_labels(raw):
    """A copy of a response without Soniox's speaker labels."""
    raw=json.loads(json.dumps(raw))
    for token in raw.get('tokens') or []:
        if isinstance(token,dict):token.pop('speaker',None)
    return raw


class SonioxAdapter(SpeechAdapter):
    """`state` keeps the remote ids so an interrupted run resumes instead of paying twice."""
    def __init__(self,state=None):
        self.state=Path(state) if state else None
        self.remote={}

    def normalize(self,data):
        tokens=data.get('tokens') if isinstance(data,dict) else None
        if isinstance(tokens,list):
            def seconds(value):return value/1000 if isinstance(value,(int,float)) else None
            tokens=[{**t,'text':t['text'] if isinstance(t.get('text'),str) else ''} for t in tokens if isinstance(t,dict)]
            local=data.get('local_speakers')
            if local:
                from src.core.speech.gemini import apply_local_speakers
                tokens=apply_local_speakers(tokens,local['turns'])
                data={**data,'overlaps':local['overlaps'],'speaker_limit_reached':local['speaker_limit_reached']}
            source=[t for t in tokens if t.get('translation_status')!='translation']
            # Tokens are subword pieces carrying their own spaces: join them verbatim.
            data={**data,'tokens':tokens,'verbatim_spacing':True,'words':[
                {'text':t.get('text',''),'start':seconds(t.get('start_ms')),'end':seconds(t.get('end_ms')),
                 'speaker_id':t.get('speaker')} for t in source]}
            if len(source)!=len(tokens):
                data.update(text=''.join(t.get('text','') for t in source),
                            translation=''.join(t.get('text','') for t in tokens
                                                if t.get('translation_status') in ('translation','none')).strip())
        return super().normalize(data)

    def _client(self,timeout):
        key=credential('soniox')
        if not key:raise ASRResponseError('Configure providers.soniox.api_key_file (SONIOX_API_KEY)')
        return httpx.Client(headers={'Authorization':'Bearer '+key},timeout=httpx.Timeout(timeout,connect=10))

    def _post(self,client,endpoint,step,**kwargs):
        # POSTs create billable resources: only a request the server refused (429) is sent again.
        for attempt in range(len(READ_BACKOFF)+1):
            try:response=client.post(BASE_URL+endpoint,**kwargs)
            except httpx.HTTPError as error:
                raise UncertainOutcome(f'Soniox {step} outcome uncertain ({type(error).__name__}); not retried, run the same command again to resume') from None
            if response.status_code!=429 or attempt==len(READ_BACKOFF):break
            wait=_retry_after(response)
            wait=READ_BACKOFF[attempt] if wait is None else wait
            print(f'[retry] soniox {step} rate limited; retry in {wait:g}s',flush=True)
            time.sleep(wait)
        if response.status_code>=500:raise UncertainOutcome(f'Soniox {step} HTTP {response.status_code}; not retried, run the same command again to resume')
        if response.status_code>=400:raise ASRResponseError(f'Soniox {step} HTTP {response.status_code}; not retried')
        try:return response.json()['id']
        except (ValueError,KeyError,TypeError):raise UncertainOutcome(f'Soniox {step} returned no id; not retried') from None

    def _get(self,client,endpoint):
        for attempt in range(len(READ_BACKOFF)+1):
            try:
                response=client.get(BASE_URL+endpoint)
                if response.status_code!=429 and response.status_code<500:break
                reason='HTTP '+str(response.status_code)
            except httpx.HTTPError as error:reason=type(error).__name__
            if attempt==len(READ_BACKOFF):
                raise ASRResponseError(f'Soniox status check failed ({reason}); run the same command again to resume')
            print(f'[retry] soniox read failed ({reason}); retry in {READ_BACKOFF[attempt]}s',flush=True)
            time.sleep(READ_BACKOFF[attempt])
        if response.status_code==404 and self.remote:
            self._discard(client,self.remote);self._forget()
            raise ASRResponseError('Soniox transcription no longer exists; run the same command again to start over')
        if response.status_code>=400:raise ASRResponseError(f'Soniox read HTTP {response.status_code}; not retried')
        try:return response.json()
        except ValueError:raise ASRResponseError('Soniox returned an unreadable response; run again to resume') from None

    def _delete(self,client,remote):
        """Try both deletions, transcription first; return the ids still on the server."""
        left={}
        for kind,key in (('transcriptions','transcription_id'),('files','file_id')):
            if not remote.get(key):continue
            try:
                status=client.delete(f'{BASE_URL}/{kind}/{remote[key]}').status_code
                failed=status>=400 and status!=404
            except httpx.HTTPError:failed=True
            if failed:left[key]=remote[key]
        return left

    def _undeleted(self):
        # Shared by every recording, so any later Soniox run can finish the job.
        return self.state.parent.parent/'soniox-undeleted' if self.state else None

    def _discard(self,client,remote):
        """Delete what can be deleted now and remember the rest: Soniox refuses a job it is still processing."""
        left=self._delete(client,remote)
        if not left:return
        folder=self._undeleted()
        if folder:
            name=hashlib.sha256(json.dumps(left,sort_keys=True).encode()).hexdigest()
            write_json(folder/(name+'.json'),left)
        ids=', '.join(f'{key} {value}' for key,value in left.items())
        print(f'[warn] soniox did not delete {ids}; it is tried again on the next Soniox run',flush=True)

    def _retry_deletions(self,client,paths):
        for path in paths:
            try:remote=json.loads(path.read_text(encoding='utf-8'))
            except (OSError,ValueError):continue
            left=self._delete(client,remote)
            if left:write_json(path,left)
            else:path.unlink(missing_ok=True)

    def tidy(self,result):
        """Retry failed deletions, and remove the remote copy of a job whose result is already in `result`."""
        job=self._pending().get('transcription_id')
        # A stored result names the job it came from; an older result belongs to an earlier run.
        try:stored=bool(job) and json.loads(result.read_text(encoding='utf-8')).get('transcription_id')==job
        except (OSError,ValueError,AttributeError):stored=False
        folder=self._undeleted()
        waiting=sorted(folder.glob('*.json')) if folder and folder.is_dir() else []
        if not (stored or waiting) or not credential('soniox'):return
        with self._client(30) as client:
            self._retry_deletions(client,waiting)
            if stored:
                self._discard(client,self._pending());self._forget()

    def abandon(self):
        """Give up an unfinished job so the next request starts over (and is billed again)."""
        pending=self._pending()
        if not pending:return
        with self._client(30) as client:self._discard(client,pending)
        self._forget()

    def _forget(self):
        if self.state:self.state.unlink(missing_ok=True)

    def _pending(self):
        if not self.state or not self.state.is_file():return {}
        return json.loads(self.state.read_text(encoding='utf-8'))

    def request(self,path,model,options,diarize):
        timeout=options.get('request_timeout_seconds',1800)
        with self._client(timeout) as client:
            remote=self._pending()
            if remote.get('transcription_id'):print('Resuming Soniox transcription '+remote['transcription_id'],flush=True)
            else:remote=self._submit(client,path,model,options,diarize,remote.get('file_id'))
            self.remote=remote
            transcription='/transcriptions/'+remote['transcription_id']
            started=time.monotonic();reported=None
            while True:
                job=self._get(client,transcription)
                if not isinstance(job,dict):raise ASRResponseError('Soniox returned an unreadable status; run again to resume')
                status=job.get('status')
                if status=='completed':break
                if status=='error':
                    self._discard(client,remote);self._forget()
                    raise ASRResponseError(f'Soniox transcription failed: {job.get("error_type")}: {job.get("error_message")}')
                elapsed=int(time.monotonic()-started)
                if elapsed>=timeout:
                    raise ASRResponseError(f'Soniox still {status} after {timeout}s; run the same command again to resume')
                if reported is None or elapsed-reported>=15:
                    reported=elapsed;print(f'Soniox {status}: {elapsed}s',flush=True)
                time.sleep(POLL_SECONDS)
            transcript=self._get(client,transcription+'/transcript')
            # Nothing is stored or deleted for a transcript that cannot be read.
            if not isinstance(transcript,dict) or not isinstance(transcript.get('tokens'),list):
                raise ASRResponseError('Soniox returned an unreadable transcript; run again to resume')
            return {**transcript,'transcription_id':remote['transcription_id']}

    def _submit(self,client,path,model,options,diarize,file_id=None):
        if not file_id:
            with path.open('rb') as audio:
                file_id=self._post(client,'/files','upload',files={'file':(path.name,UploadProgress(audio,path.stat().st_size))})
            # Recorded at once: a run stopped here neither strands the upload nor sends it twice.
            if self.state:write_json(self.state,{'file_id':file_id})
        else:
            # The create request of an earlier run may have gone through without its answer arriving.
            found=self._find(client,file_id)
            if found:return self._record(file_id,found)
        body={'model':model.split('/',1)[1],'file_id':file_id,'enable_speaker_diarization':bool(diarize),
              'enable_language_identification':True}
        if options.get('language'):body['language_hints']=[options['language'].lower()]
        if options.get('translation_target'):
            body['translation']={'type':'one_way','target_language':options['translation_target']}
        try:transcription_id=self._post(client,'/transcriptions','create',json=body)
        except UncertainOutcome:raise  # keep the upload: the next run looks the job up before creating one
        except ASRResponseError:
            self._discard(client,{'file_id':file_id});self._forget();raise
        return self._record(file_id,transcription_id)

    def _find(self,client,file_id):
        cursor=None
        for _ in range(20):  # 20,000 jobs: a cursor that never ends must not hang the run
            page=self._get(client,'/transcriptions?limit=1000'+('&cursor='+quote(cursor,safe='') if cursor else ''))
            jobs=page.get('transcriptions') if isinstance(page,dict) else None
            if not isinstance(jobs,list):raise ASRResponseError('Soniox returned an unreadable list; run again to resume')
            for job in jobs:
                if isinstance(job,dict) and job.get('file_id')==file_id and job.get('id'):return job['id']
            cursor=page.get('next_page_cursor')
            if not cursor:break
        return None

    def _record(self,file_id,transcription_id):
        remote={'file_id':file_id,'transcription_id':transcription_id}
        if self.state:write_json(self.state,remote)
        return remote

    def finish(self):
        """Call only after the transcript is stored locally."""
        if not self.remote:return
        with self._client(30) as client:self._discard(client,self.remote)
        self._forget()
