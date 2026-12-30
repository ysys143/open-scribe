"""Soniox asynchronous file transcription: upload, create, poll, fetch tokens, delete."""
import json
from pathlib import Path
import time
import httpx

from src.core.providers.models import credential
from src.core.speech.adapters import SpeechAdapter,UploadProgress
from src.core.speech.checkpoint import ASRResponseError,write_json

BASE_URL='https://api.soniox.com/v1'
MAX_SECONDS=300*60
POLL_SECONDS=3
READ_BACKOFF=(2,5)


class SonioxAdapter(SpeechAdapter):
    """`state` keeps the remote job id so an interrupted run resumes instead of paying twice."""
    def __init__(self,state=None,refresh=False):
        self.state=Path(state) if state else None
        self.refresh=refresh
        self.remote={}

    def normalize(self,data):
        tokens=data.get('tokens') if isinstance(data,dict) else None
        if isinstance(tokens,list):
            def seconds(value):return value/1000 if isinstance(value,(int,float)) else None
            tokens=[t for t in tokens if isinstance(t,dict)]
            translated=any(t.get('translation_status')=='translation' for t in tokens)
            words=[];translation=[]
            # Tokens are subword pieces carrying their own spaces: join them verbatim.
            for t in tokens:
                text=t.get('text','');speaker=t.get('speaker');status=t.get('translation_status')
                if status=='translation':
                    # Trails its source chunk with zeroed timing: keep it with the same speaker's words.
                    owner=next((w for w in reversed(words) if w['status']=='original' and w['speaker_id']==speaker),
                               words[-1] if words else None)
                    if owner:owner['translation']+=text
                    translation.append(text)
                    continue
                # Speech already in the target language stands as its own translation.
                copied=text if translated and status=='none' else ''
                translation.append(copied)
                words.append({'text':text,'start':seconds(t.get('start_ms')),'end':seconds(t.get('end_ms')),
                              'speaker_id':speaker,'status':status,'translation':copied})
            data={**data,'verbatim_spacing':True,'words':words}
            if translated:data.update(text=''.join(w['text'] for w in words),translation=''.join(translation).strip())
        return super().normalize(data)

    def _client(self,timeout):
        key=credential('soniox')
        if not key:raise ASRResponseError('Configure providers.soniox.api_key_file (SONIOX_API_KEY)')
        return httpx.Client(headers={'Authorization':'Bearer '+key},timeout=httpx.Timeout(timeout,connect=10))

    def _post(self,client,endpoint,step,**kwargs):
        # POSTs create billable resources, so they are never repeated automatically.
        try:response=client.post(BASE_URL+endpoint,**kwargs)
        except httpx.HTTPError as error:
            raise ASRResponseError(f'Soniox {step} outcome uncertain ({type(error).__name__}); not retried') from None
        if response.status_code>=400:raise ASRResponseError(f'Soniox {step} HTTP {response.status_code}; not retried')
        try:return response.json()['id']
        except (ValueError,KeyError,TypeError):raise ASRResponseError(f'Soniox {step} returned no id; not retried') from None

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
        if response.status_code==404:
            self._forget()
            raise ASRResponseError('Soniox transcription no longer exists; run the same command again to start over')
        if response.status_code>=400:raise ASRResponseError(f'Soniox read HTTP {response.status_code}; not retried')
        try:return response.json()
        except ValueError:raise ASRResponseError('Soniox returned an unreadable response; run again to resume') from None

    def _delete(self,client,remote):
        # Transcription first: its file must outlive a running job.
        for kind,key in (('transcriptions','transcription_id'),('files','file_id')):
            if not remote.get(key):continue
            try:
                status=client.delete(f'{BASE_URL}/{kind}/{remote[key]}').status_code
                failed=status>=400 and status!=404
            except httpx.HTTPError:failed=True
            if failed:print(f'[warn] soniox {kind}/{remote[key]} was not deleted; delete it in the Soniox console',flush=True)

    def _forget(self):
        if self.state:self.state.unlink(missing_ok=True)

    def _pending(self):
        if not self.state or not self.state.is_file():return {}
        return json.loads(self.state.read_text(encoding='utf-8'))

    def request(self,path,model,options,diarize):
        timeout=options.get('request_timeout_seconds',1800)
        with self._client(timeout) as client:
            remote=self._pending()
            if remote and self.refresh:
                self._delete(client,remote);self._forget();remote={}
            if remote:print('Resuming Soniox transcription '+remote['transcription_id'],flush=True)
            else:remote=self._submit(client,path,model,options,diarize)
            self.remote=remote
            transcription='/transcriptions/'+remote['transcription_id']
            started=time.monotonic();reported=None
            while True:
                job=self._get(client,transcription)
                status=job.get('status')
                if status=='completed':break
                if status=='error':
                    self._delete(client,remote);self._forget()
                    raise ASRResponseError(f'Soniox transcription failed: {job.get("error_type")}: {job.get("error_message")}')
                elapsed=int(time.monotonic()-started)
                if elapsed>=timeout:
                    raise ASRResponseError(f'Soniox still {status} after {timeout}s; run the same command again to resume')
                if reported is None or elapsed-reported>=15:
                    reported=elapsed;print(f'Soniox {status}: {elapsed}s',flush=True)
                time.sleep(POLL_SECONDS)
            return self._get(client,transcription+'/transcript')

    def _submit(self,client,path,model,options,diarize):
        with path.open('rb') as audio:
            file_id=self._post(client,'/files','upload',files={'file':(path.name,UploadProgress(audio,path.stat().st_size))})
        body={'model':model.split('/',1)[1],'file_id':file_id,'enable_speaker_diarization':bool(diarize)}
        if options.get('language'):body['language_hints']=[options['language'].lower()]
        if options.get('translation_target'):
            body.update(enable_language_identification=True,
                        translation={'type':'one_way','target_language':options['translation_target']})
        try:transcription_id=self._post(client,'/transcriptions','create',json=body)
        except ASRResponseError:
            self._delete(client,{'file_id':file_id});raise
        remote={'file_id':file_id,'transcription_id':transcription_id}
        if self.state:write_json(self.state,remote)
        return remote

    def finish(self):
        """Call only after the transcript is stored locally."""
        if not self.remote:return
        try:
            with self._client(30) as client:self._delete(client,self.remote)
        finally:self._forget()
