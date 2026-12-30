"""Daglo asynchronous file transcription: upload, poll by rid, fetch words with times and speakers.

Request and response shapes: developers.daglo.ai/guide/STT-Async.html and its API reference.
The service has no delete endpoint and documents no retention period, so a user is told before every upload.
"""
import json
from pathlib import Path
import subprocess
import tempfile
import time
import httpx

from src.core.providers.models import _retry_after,credential
from src.core.speech.adapters import SpeechAdapter,UploadProgress
from src.core.speech.checkpoint import ASRResponseError,write_json
from src.core.speech.gemini import _spell,local_diarization,redact_key
from src.core.speech.soniox import SonioxAdapter,UncertainOutcome

URL='https://apis.daglo.ai/stt/v1/async/transcripts'
MAX_SECONDS=4*3600
MAX_BYTES=2_000_000_000
POLL_SECONDS=5
READ_BACKOFF=(2,5)
NOT_FOUND_LIMIT=12             # a new rid can answer 404 for a moment (seen live)
FILE_TYPES=frozenset('.'+t for t in (
    '3gp 3gpp ac3 aac aiff amr au flac m4a mp3 mxf opus ra wav weba '
    'asx avi ogm ogv m4v mov mp4 mpeg mpg wmv').split())
# Without a language Daglo assumes Korean; it is sent all the same, so that a change there cannot go unnoticed.
DEFAULT_LANGUAGE='ko-KR'
LANGUAGES={'ko':'ko-KR','en':'en-US','ja':'ja-JP','zh':'cmn-Hans-CN','de':'de-DE','fr':'fr-FR','es':'es-ES',
           'it':'it-IT','nl':'nl-NL','sv':'sv-SE','hi':'hi-IN','ru':'ru-RU','vi':'vi-VN','th':'th-TH',
           'id':'id-ID','fa':'fa-IR','cs':'cs-CZ'}
FAILED=('input_error','transcript_error','file_error')
REJECTED=('input_error','file_error')     # about the file itself: sending it again would fail again
NOTICE='[INFO] Daglo: this upload cannot be deleted, and how long it is kept is not documented.'
MAY_BE_BILLED='It may have been billed; --discard-pending sends the recording again'


def check_settings(options):
    chosen=(options.get('provider_options') or {}).get('daglo',{})
    unknown=sorted(set(chosen)-{'diarizer'})
    if unknown:
        raise ASRResponseError(f'Unknown stages.asr.options.provider_options.daglo setting: {", ".join(unknown)}; '
                               'the valid one is diarizer')
    if chosen.get('diarizer','builtin') not in ('builtin','local'):
        raise ASRResponseError('stages.asr.options.provider_options.daglo.diarizer must be builtin or local')


def language_code(options):
    value=options.get('language')
    if not value:return DEFAULT_LANGUAGE
    try:return LANGUAGES[value.lower()]
    except KeyError:
        raise ASRResponseError(f'Daglo does not take language {value}; the ones it takes are '
                               f'{", ".join(sorted(LANGUAGES))}. Nothing was sent') from None


def cache_identity(options,speakers):
    """Only what changes the paid request or what it keeps."""
    identity={'language':language_code(options)}
    if speakers and not local_diarization(options,'daglo'):identity['speakers']='builtin'
    return identity


def without_labels(raw):
    """A copy of a response without Daglo's speaker labels, for a run that must not use them."""
    raw=json.loads(json.dumps(raw))
    for result in raw.get('sttResults') or []:
        for word in result.get('words') or []:word.pop('speaker',None)
    return raw


def prepare(options,diarize,duration,source,root):
    """Check the documented limits before anything is sent, and return the adapter."""
    check_settings(options);language_code(options)
    if duration>MAX_SECONDS:raise ASRResponseError('Input exceeds the Daglo 4 hour limit; not split, nothing was sent')
    source=Path(source)
    if source.suffix.lower() in FILE_TYPES and source.stat().st_size>MAX_BYTES:
        raise ASRResponseError('Input exceeds the Daglo 2 GB limit; not split, nothing was sent')
    local=local_diarization(options,'daglo')
    if diarize and local:
        from src.core.speech.local.diarization import check_diarization
        try:check_diarization(options)
        except (ASRResponseError,RuntimeError,ValueError) as error:
            raise ASRResponseError(f'{error}. provider_options.daglo.diarizer is local; nothing was sent') from None
    return DagloAdapter(Path(root)/'pending.json',diarize and not local)


def _seconds(value):
    """{"seconds": "1", "nanos": 500000000}"""
    try:return float(value.get('seconds') or 0)+float(value.get('nanos') or 0)/1e9
    except (AttributeError,TypeError,ValueError):return None


def _pieces(result):
    """[(text, its word or None)] of one result: the words, or, where the transcript says more than they do,
    the transcript with the words placed in it and the rest belonging to no word."""
    words=[w for w in result.get('words') or [] if isinstance(w,dict) and str(w.get('word') or '')]
    transcript=str(result.get('transcript') or '').strip()
    if transcript:
        pieces=_spell(transcript,[{**w,'text':str(w['word'])} for w in words])
        if any(word is None for _,word in pieces):return pieces
    return [(str(w['word']),w) for w in words]


def _tokens(results):
    """Daglo words in the token shape sentences() reads. A word carries the space before it (seen live) or
    after it (documented): the words joined are the transcript either way. Text that no word accounts for is
    kept without a time and marked 'mismatch'."""
    tokens=[]
    for result in results:
        if not isinstance(result,dict):continue
        labelled=any(isinstance(w,dict) and w.get('speaker') not in (None,'') for w in result.get('words') or [])
        for number,(text,word) in enumerate(_pieces(result)):
            if number==0 and tokens and not text[:1].isspace() and not tokens[-1]['text'][-1:].isspace():text=' '+text
            if word is None:
                tokens.append({'text':text,'speaker':'?' if labelled else None,'start_ms':None,'end_ms':None,'mismatch':True})
                continue
            start,end=_seconds(word.get('startTime')),_seconds(word.get('endTime'))
            tokens.append({'text':text,'speaker':None if word.get('speaker') in (None,'') else str(word['speaker']),
                           'start_ms':None if start is None else round(start*1000),
                           'end_ms':None if end is None else round(end*1000)})
    return tokens


def _rejected(status,rid):
    return ASRResponseError(f'Daglo {status} for request {rid}: Daglo rejected this file, so it is not sent again on '
                            'its own; it may have been billed. Fix the file, or use --discard-pending to send the '
                            'same one again')


def report_missing_words(result):
    """Add to a finished transcript what is wrong with the saved response it was made from."""
    raw=json.loads((Path(result.asr_cache)/'0.json').read_text(encoding='utf-8'))
    found=DagloAdapter().issues(raw)
    if found:print('[WARN] daglo: some text came without word times or speakers; the transcript keeps it, '
                   'check it against the recording',flush=True)
    result.asr_issues+=found


class DagloAdapter(SpeechAdapter):
    """`state` keeps the rid so an interrupted run resumes instead of paying twice."""
    def __init__(self,state=None,builtin=False):
        self.state=Path(state) if state else None
        self.builtin=builtin

    def normalize(self,data):
        if not (isinstance(data,dict) and isinstance(data.get('sttResults'),list)):return super().normalize(data)
        tokens=_tokens(data['sttResults'])
        if not tokens:return super().normalize({'text':''})
        local=data.get('local_speakers')
        if local:
            from src.core.speech.gemini import apply_local_speakers
            tokens=apply_local_speakers(tokens,local['turns'])
        source=''.join(t['text'] for t in tokens).strip()
        result=SonioxAdapter().normalize({'tokens':tokens,'text':source,'verbatim_spacing':True})
        if local:result.update(overlaps=local['overlaps'],speaker_limit_reached=local['speaker_limit_reached'])
        return result

    def issues(self,raw):
        results=raw.get('sttResults') if isinstance(raw,dict) else None
        missing=isinstance(results,list) and any(t.get('mismatch') for t in _tokens(results))
        return [{'code':'word_annotations_mismatch'}] if missing else []

    def _client(self,timeout):
        key=credential('daglo')
        if not key:raise ASRResponseError('Configure providers.daglo.api_key_file (DAGLO_API_KEY)')
        return httpx.Client(headers={'Authorization':'Bearer '+key},timeout=httpx.Timeout(timeout,connect=10))

    def _pending(self):
        if not self.state or not self.state.is_file():return {}
        return json.loads(self.state.read_text(encoding='utf-8'))

    def _remember(self,value):
        if self.state:write_json(self.state,value)

    def _forget(self):
        if self.state:self.state.unlink(missing_ok=True)

    def tidy(self,result):
        """Forget a request whose answer is already in `result`."""
        rid=self._pending().get('rid')
        try:stored=bool(rid) and json.loads(result.read_text(encoding='utf-8')).get('rid')==rid
        except (OSError,ValueError,AttributeError):stored=False
        if stored:self._forget()

    def abandon(self):
        """Give up an unfinished request so the next one starts over (and is billed again)."""
        pending=self._pending()
        if not pending:return
        print(f'[warn] giving up Daglo request {pending.get("rid") or "with an unknown outcome"}; '
              'what was uploaded stays at Daglo',flush=True)
        self._forget()

    def finish(self):
        """Call only after the transcript is stored locally."""
        self._forget()

    def _submit(self,client,path,language):
        config={'language':language}
        if self.builtin:config['speakerDiarization']={'enable':True}
        with tempfile.TemporaryDirectory(prefix='scribe-daglo-') as temporary:
            if path.suffix.lower() not in FILE_TYPES:
                converted=Path(temporary)/'audio.flac'
                subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(path),'-vn','-ac','1','-ar','16000',str(converted)],
                               check=True,capture_output=True,timeout=3600)
                path=converted
            size=path.stat().st_size
            if size>MAX_BYTES:raise ASRResponseError('Input exceeds the Daglo 2 GB limit; not split, nothing was sent')
            print(NOTICE,flush=True)
            # Written before the request: a run stopped from here on must not send it again on its own.
            self._remember({'uploading':True})
            for attempt in range(len(READ_BACKOFF)+1):
                try:
                    with path.open('rb') as audio:
                        response=client.post(URL,files={'file':(path.name,UploadProgress(audio,size)),
                                                        'sttConfig':(None,json.dumps(config),'application/json')})
                except (httpx.ConnectError,httpx.ConnectTimeout) as error:
                    self._forget()
                    raise ASRResponseError(f'Daglo could not be reached ({type(error).__name__}); nothing was sent') from None
                except httpx.HTTPError as error:
                    raise UncertainOutcome(f'Daglo upload outcome unknown ({type(error).__name__}); not retried. '
                                           +MAY_BE_BILLED) from None
                if response.status_code!=429 or attempt==len(READ_BACKOFF):break
                wait=_retry_after(response)
                wait=READ_BACKOFF[attempt] if wait is None else wait
                print(f'[retry] daglo upload rate limited; retry in {wait:g}s',flush=True)
                time.sleep(wait)
        if response.status_code>=500:
            raise UncertainOutcome(f'Daglo upload HTTP {response.status_code}; not retried. '+MAY_BE_BILLED)
        if response.status_code>=400:
            self._forget()
            raise ASRResponseError(f'Daglo upload HTTP {response.status_code}{_reason(response)}; not retried')
        try:rid=str(response.json()['rid'])
        except (ValueError,KeyError,TypeError):
            raise UncertainOutcome('Daglo upload answered without a rid; not retried. '+MAY_BE_BILLED) from None
        self._remember({'rid':rid})
        return rid

    def _get(self,client,rid):
        for attempt in range(len(READ_BACKOFF)+1):
            try:
                response=client.get(f'{URL}/{rid}')
                if response.status_code!=429 and response.status_code<500:return response
                reason='HTTP '+str(response.status_code)
            except httpx.HTTPError as error:reason=type(error).__name__
            if attempt==len(READ_BACKOFF):
                raise ASRResponseError(f'Daglo status check failed ({reason}); run the same command again to resume')
            print(f'[retry] daglo read failed ({reason}); retry in {READ_BACKOFF[attempt]}s',flush=True)
            time.sleep(READ_BACKOFF[attempt])

    def request(self,path,model,options,diarize):
        path=Path(path);timeout=options.get('request_timeout_seconds',1800)
        language=language_code(options)
        with self._client(timeout) as client:
            pending=self._pending()
            if pending.get('failed'):raise _rejected(pending['failed'],pending.get('rid'))
            if pending.get('rid'):
                rid=pending['rid'];print('Resuming Daglo request '+rid,flush=True)
            elif pending:
                raise ASRResponseError('An earlier Daglo upload of this file has an unknown outcome; not sent again. '
                                       +MAY_BE_BILLED)
            else:
                if not options.get('language'):
                    print('[INFO] no language set: Daglo is told Korean (ko-KR); pass --language for another one',flush=True)
                rid=self._submit(client,path,language)
            started=time.monotonic();reported=None;unseen=0
            while True:
                response=self._get(client,rid)
                if response.status_code==204:return {'rid':rid,'status':'transcribed','sttResults':[]}
                status='not visible yet'
                if response.status_code==404:
                    unseen+=1
                    if unseen>NOT_FOUND_LIMIT:
                        raise ASRResponseError(f'Daglo does not know request {rid}; nothing was sent again. '
                                               +MAY_BE_BILLED)
                elif response.status_code>=400:
                    raise ASRResponseError(f'Daglo read HTTP {response.status_code}{_reason(response)}; '
                                           'run the same command again to resume')
                else:
                    unseen=0
                    try:job=redact_key(response.json(),credential('daglo'));status=job['status']
                    except (ValueError,KeyError,TypeError):
                        raise ASRResponseError('Daglo returned an unreadable status; run again to resume') from None
                    if status=='transcribed':break
                    if status in REJECTED:
                        self._remember({'rid':rid,'failed':status})
                        raise _rejected(status,rid)
                    if status in FAILED:
                        self._forget()
                        raise ASRResponseError(f'Daglo {status} for request {rid}; it may have been billed, and running '
                                               'the command again sends the recording again')
                elapsed=int(time.monotonic()-started)
                if time.monotonic()-started>=timeout:
                    raise ASRResponseError(f'Daglo still {status} after {timeout}s; run the same command again to resume')
                if reported is None or elapsed-reported>=15:
                    reported=elapsed;print(f'Daglo {status}: {elapsed}s',flush=True)
                time.sleep(POLL_SECONDS)
            # Nothing is stored for a result that cannot be read; the rid stays for another try.
            if not isinstance(job.get('sttResults'),list):
                raise ASRResponseError('Daglo returned an unreadable transcript; run again to resume')
            return {**job,'rid':rid}


def _reason(response):
    """The server's own error message, without the key and then shortened."""
    try:return ': '+redact_key(str(response.json()['error']),credential('daglo'))[:300]
    except (ValueError,KeyError,TypeError):return ''
