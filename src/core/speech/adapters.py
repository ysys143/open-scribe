"""Explicit model capabilities and transport-specific normalization."""
from dataclasses import dataclass
from pathlib import Path
import json
import httpx
from typing import TypedDict

class NormalizedTranscript(TypedDict,total=False):
    text:str
    words:list
    segments:list
    diarization_status:str

from src.core.providers.models import ASR_MODELS,credential,post
from src.core.speech.checkpoint import ASRResponseError,Checkpoint,file_sha,response_text,write_json

@dataclass(frozen=True)
class ModelSpec:
    model: str
    diarization: str
    default_provider: str='openrouter'

DIARIZING={'elevenlabs/scribe-v2':'elevenlabs','soniox/stt-async-v6':'soniox','google/gemini-transcribe-1':'gemini',
            'daglo/stt-async':'daglo'}
DIARIZING.update({m:'local' for m in ASR_MODELS if m.startswith('local/')})
REGISTRY={m:ModelSpec(m,'supported' if m in DIARIZING else ('unsupported' if 'whisper' in m else 'unverified'), DIARIZING.get(m,'auto')) for m in ASR_MODELS}
for _live in ('google/gemini-transcribe-live-1','google/gemini-4-live-translate'):
    REGISTRY[_live]=ModelSpec(_live,'unsupported','gemini')

class SpeechAdapter:
    def normalize(self,data)->NormalizedTranscript:
        if not isinstance(data,dict):raise ASRResponseError('invalid ASR response envelope')
        result=dict(data)
        for field in ('words','segments'):
            units=data.get(field)
            if isinstance(units,list):
                result[field]=[{**u,'text':u.get('text',u.get('word','')),
                    'speaker_id':next((u[k] for k in ('speaker_id','speaker','speaker_label') if u.get(k) is not None),None)} for u in units if isinstance(u,dict)]
        result['text']=response_text(result)
        for unit in result.get('words') or result.get('segments') or []:
            if unit.get('speaker_id') is not None:unit['speaker_id']=str(unit['speaker_id'])
        result['diarization_status']='present' if any(u.get('speaker_id') is not None for u in result.get('words') or result.get('segments') or []) else 'missing'
        return result

class OpenRouterSTTAdapter(SpeechAdapter):
    def request(self,path,model,options,diarize):
        import base64
        form={'model':model,'response_format':'verbose_json' if diarize else 'json'}
        if diarize:form['timestamp_granularities']=['word']
        if options.get('language'):form['language']=options['language']
        provider_options=options.get('provider_options')
        if provider_options:form['provider']={'options':provider_options,'allow_fallbacks':False}
        if diarize:
            form.setdefault('provider',{'allow_fallbacks':False}).setdefault('options',{}).setdefault('elevenlabs',{})['diarize']=True
        if path.stat().st_size>25_000_000:raise ASRResponseError('OpenRouter upload limit exceeded; select ElevenLabs direct. Not split or retried.')
        return post('openrouter','audio/transcriptions',json_body={**form,'input_audio':{'data':base64.b64encode(path.read_bytes()).decode(),'format':path.suffix.lstrip('.').lower()}})

class UploadProgress:
    def __init__(self,stream,total):self.stream=stream;self.total=total;self.sent=0;self.last=-1
    def __getattr__(self,name):return getattr(self.stream,name)
    def read(self,size=-1):
        data=self.stream.read(size);self.sent+=len(data)
        percent=min(100,int(self.sent*100/max(1,self.total)))
        if percent//10!=self.last:
            self.last=percent//10;print(f'Upload {percent}% (client bytes: {self.sent}/{self.total})',flush=True)
        return data

class ElevenLabsScribeAdapter(SpeechAdapter):
    def request(self,path,model,options,diarize):
        key=credential('elevenlabs')
        if not key:raise ASRResponseError('Configure providers.elevenlabs.api_key_file (ELEVENLABS_API_KEY)')
        if path.stat().st_size>3_000_000_000:raise ASRResponseError('ElevenLabs input exceeds 3 GB; not split')
        form={'model_id':'scribe_v2','diarize':str(diarize).lower(),'timestamps_granularity':'word'}
        for k in ('tag_audio_events','no_verbatim'):
            value=(options.get('provider_options') or {}).get('elevenlabs',{}).get(k,False)
            form[k]=str(value).lower()
        if options.get('language'):form['language_code']=options['language']
        try:
            with path.open('rb') as audio,httpx.Client(timeout=httpx.Timeout(options.get('request_timeout_seconds',1800),connect=10)) as client:
                response=client.post('https://api.elevenlabs.io/v1/speech-to-text',headers={'xi-api-key':key},data=form,files={'file':(path.name,UploadProgress(audio,path.stat().st_size))})
            if response.status_code>=400:raise ASRResponseError('ElevenLabs HTTP '+str(response.status_code)+'; not retried')
            return response.json()
        except httpx.HTTPError:raise ASRResponseError('ElevenLabs request outcome uncertain; not retried') from None

def adapter_for(provider):
    if provider=='local':
        from src.core.speech.local.adapter import LocalAdapter
        return LocalAdapter()
    if provider=='soniox':
        from src.core.speech.soniox import SonioxAdapter
        return SonioxAdapter()
    if provider=='gemini':
        from src.core.speech.gemini import GeminiAdapter
        return GeminiAdapter()
    if provider=='daglo':
        from src.core.speech.daglo import DagloAdapter
        return DagloAdapter()
    return ElevenLabsScribeAdapter() if provider=='elevenlabs' else OpenRouterSTTAdapter()

def policy(model,options,provider='auto'):
    spec=REGISTRY[model]
    if provider=='auto':provider=spec.default_provider
    old=(options.get('provider_options') or {}).get('elevenlabs',{}).get('diarize') if model=='elevenlabs/scribe-v2' else None
    enabled=options.get('diarize')
    if enabled is not None and old is not None and enabled!=old:raise ASRResponseError('Conflicting diarization options')
    enabled=enabled if enabled is not None else (old if old is not None else spec.diarization=='supported')
    if enabled and spec.diarization!='supported':raise ASRResponseError('Diarization not supported or unverified for '+model)
    allowed={'openrouter','auto'}
    if model=='elevenlabs/scribe-v2':allowed={'openrouter','elevenlabs'}
    if model=='soniox/stt-async-v6':allowed={'soniox'}
    if model.startswith('google/'):allowed={'gemini'}
    if model.startswith('daglo/'):allowed={'daglo'}
    if model in ('openai/gpt-transcribe','openai/whisper-1'):allowed.add('openai')
    if model.startswith('local/'):allowed={'local'}
    if provider not in allowed:raise ASRResponseError('Unsupported model/provider binding: '+model+'/'+provider)
    if provider=='elevenlabs' and model!='elevenlabs/scribe-v2':raise ASRResponseError('Model not supported by ElevenLabs adapter')
    return spec,provider,enabled


def assemble(raws,model,adapter,timestamps=True,diarize=True,chunk_seconds=30):
    from src.core.speech.labels import label_units,DiarizedText,digest,with_translation
    from src.core.speech.audio import format_timestamp
    from src.core.speech.checkpoint import ASRResult
    parts=[];turns=[];spans=[];issues=[];position=0;overlaps=None
    for index,raw in raws:
        data=adapter.normalize(raw);text=data['text'];offset=index*chunk_seconds
        if not text.strip():
            issues.append({'chunk':index,'start':offset,'code':'empty_asr_response'})
            rendered=f'[{format_timestamp(offset)}] [미전사 구간: 인식 결과 없음; 확인 필요]'
            labelled=None
        else:
            labelled=label_units(data,index,offset,timestamps,format_timestamp,speakers=diarize)
            rendered=labelled[0] if labelled else with_translation(
                (f'[{format_timestamp(offset)}] ' if timestamps else '')+text,text,data.get('translation'))
        if labelled and diarize and data.get('overlaps') is not None:
            # Only engines with a local diarizer report overlaps; for the others nothing here runs.
            from src.core.speech.overlap import mark
            timed=[w for w in data.get('words') or [] if w.get('start') is not None and w.get('end') is not None]
            marked,marked_spans=mark(labelled[0],labelled[2],timed,data['overlaps'],
                                     (lambda seconds:format_timestamp(offset+seconds)) if timestamps else None)
            rendered=marked;labelled=(marked,labelled[1],marked_spans)
            overlaps=(overlaps or [])+[{'start':offset+o['start'],'end':offset+o['end'],
                                        'speakers':[f'chunk{index}/{s}' for s in o['speakers']]} for o in data['overlaps']]
        if labelled and diarize:
            turns.extend(labelled[1]);spans.extend({**s,'start':s['start']+position,'end':s['end']+position} for s in labelled[2])
        else:
            turns.append({'id':f'chunk{index}:unlabelled','speaker':None,'text':rendered})
            if diarize and text.strip():issues.append({'code':'diarization_missing','chunk':index})
        if data.get('speaker_limit_reached'):issues.append({'code':'speaker_limit_reached','chunk':index})
        parts.append(rendered);position+=len(rendered)+1
    text='\n'.join(parts)
    result=DiarizedText(text,{'version':2,'engine':model,'text_sha256':digest(text),'turns':turns,'spans':spans}) if spans else ASRResult(text)
    result.asr_issues=issues
    if overlaps is not None and spans:result.speaker_context['overlaps']=overlaps
    return result


# Settings of the speaker step on this machine: no service receives them or bills again for them.
ON_DEVICE_SETTINGS=('local','soniox')


def hosted_options(options):
    """Without the settings of the speaker step on this machine."""
    providers=options.get('provider_options')
    if not providers or not set(providers)&set(ON_DEVICE_SETTINGS):return options
    return {**options,'provider_options':{k:v for k,v in providers.items() if k not in ON_DEVICE_SETTINGS} or None}


def soniox_identity(options):
    """What of the options makes the Soniox cache key: not who separates the speakers, of this or another service."""
    identity={k:v for k,v in options.items() if k!='request_timeout_seconds'}
    if identity.get('provider_options'):
        providers={}
        for name,chosen in identity['provider_options'].items():
            if name in ON_DEVICE_SETTINGS:continue
            if name in ('daglo','gemini') and isinstance(chosen,dict):
                chosen={k:v for k,v in chosen.items() if k!='diarizer'}
                if not chosen:continue
            providers[name]=chosen
        identity['provider_options']=providers or None
    return identity


def stored_soniox(root,source,contract):
    """The contract of this request's response or unfinished job: `contract`, or one it is the same request as.

    Keys made before held settings that send nothing differently: other services' speakers, diarize said as true.
    """
    def held(folder):return (folder/'0.json').is_file() or (folder/'pending.json').is_file()
    def request(options):
        return {k:v for k,v in soniox_identity(options).items() if not (k=='diarize' and v in (None,True))}
    if held(Checkpoint.locate(root,source,contract)) or not (Path(root)/'.asr-cache').is_dir():return contract
    sha=file_sha(source);found=[]
    for state in Path(root).glob('.asr-cache/*/source.json'):
        try:
            meta=json.loads(state.read_text(encoding='utf-8'));other=meta['contract']
            same=(meta['source_sha256']==sha and other['provider']=='soniox' and other['model']==contract['model']
                  and request(other['options'])==request(contract['options']))
        except (OSError,ValueError,KeyError,TypeError):continue
        if same and held(state.parent):found.append((state.parent.stat().st_mtime_ns,state.parent.name,other))
    return max(found)[2] if found else contract


def has_labels(adapter,raw):
    """Whether a stored response carries the service's own speaker labels."""
    return any(word.get('speaker_id') is not None for word in adapter.normalize(raw).get('words') or [])


def prefer_labelled(labelled,plain):
    """Whether the response with the service's labels serves this run rather than the one without.

    The same request copied over counts as the same; of two different ones the later one is meant.
    """
    if not labelled.is_file():return False
    if not plain.is_file():return True
    def name(path):
        data=json.loads(path.read_text(encoding='utf-8'))
        return data.get('rid') or data.get('id')
    return name(labelled)==name(plain) or labelled.stat().st_mtime_ns>=plain.stat().st_mtime_ns


def single_request(config,source,model,options,provider,enabled,timestamps,refresh=False,discard_pending=False,
                   cached_only=False,on_response=None):
    import json
    from src.core.speech.audio import get_audio_duration
    from src.core.speech.checkpoint import Checkpoint
    import time,threading
    duration=get_audio_duration(str(source))
    if duration>36000:raise ASRResponseError('Input exceeds 10 hour limit; not split')
    # These read their local speaker settings here and leave them out of the cache identity themselves.
    if provider not in ('local','gemini','daglo','soniox'):options=hosted_options(options)
    identity=options
    local_speakers=False
    if provider=='soniox':
        from src.core.speech import gemini
        from src.core.speech.soniox import SonioxAdapter,MAX_SECONDS,check_settings
        check_settings(options)
        if duration>MAX_SECONDS:raise ASRResponseError('Input exceeds the Soniox 300 minute limit; not split')
        local_speakers=enabled and gemini.local_diarization(options,'soniox')
        if local_speakers:
            from src.core.speech.local.diarization import check_diarization
            try:check_diarization(options)
            except (ASRResponseError,RuntimeError,ValueError) as error:
                raise ASRResponseError(f'{error}. provider_options.soniox.diarizer is local; nothing was sent') from None
        # A longer wait must still find the pending job, so it is not part of the cache identity.
        identity=soniox_identity(options)
    elif provider=='local':
        # Refuse before hashing or caching anything; a changed model or setting is a new result.
        language=adapter_for(provider).preflight(model,options,enabled)[1]
        # Only what decides the recognised words; who spoke them is kept and keyed separately.
        identity={'language':language,'local':adapter_for(provider).identity(model,options)}
    elif provider=='gemini':
        from src.core.speech import gemini
        from src.core.speech.gemini import cache_identity,speakers_for,FILE_MODEL
        asked,enabled=enabled,speakers_for(model,options,enabled,duration)
        over_limit=asked and not enabled
        identity=cache_identity(model,options,enabled,duration)
    elif provider=='daglo':
        from src.core.speech import daglo
        daglo.check_settings(options)
        identity=daglo.cache_identity(options,enabled)
    contract={'version':2,'provider':provider,'model':model,'options':identity,'mode':'single'}
    if provider=='soniox':contract=stored_soniox(config.TRANSCRIPT_PATH,source,contract)
    cache=Checkpoint(config.TRANSCRIPT_PATH,source,contract)
    if provider=='soniox':
        adapter=SonioxAdapter(cache.root/'pending.json');adapter.tidy(cache.root/'0.json')
        if discard_pending:adapter.abandon()
    elif provider=='gemini':
        from src.core.speech.gemini import prepare
        adapter=prepare(model,options,enabled,duration,cache.root);adapter.tidy(cache.root/'0.json')
        if discard_pending:adapter.abandon()
    elif provider=='daglo':
        adapter=daglo.prepare(options,enabled,duration,source,cache.root);adapter.tidy(cache.root/'0.json')
        if discard_pending:adapter.abandon()
    else:adapter=adapter_for(provider)
    if provider=='daglo' or provider=='gemini' and model==FILE_MODEL:
        # A response with the service's labels has the same words: it serves a run that does not use them, and a
        # run that separates the speakers here keeps its labels for when it cannot.
        from src.core.speech import gemini
        module=daglo if provider=='daglo' else gemini
        local_speakers=enabled and gemini.local_diarization(options,provider)
        plain={key:value for key,value in identity.items() if key!='speakers'}
        kept=Checkpoint.locate(config.TRANSCRIPT_PATH,source,{**contract,'options':{**identity,'speakers':'builtin'}})
        other=Checkpoint.locate(config.TRANSCRIPT_PATH,source,{**contract,'options':plain})
        if local_speakers and not refresh:
            # A request given up was made without labels too: what follows it is a new, labelled one.
            if discard_pending and other!=kept:type(adapter)(other/'pending.json').abandon()
            if not (other/'0.json').is_file() and not (other/'pending.json').is_file():
                gemini.finish_pending(type(adapter)(kept/'pending.json',True),kept/'0.json',source,model,options,discard_pending)
            waiting=(other/'pending.json').is_file() and not (kept/'0.json').is_file() and not (kept/'pending.json').is_file()
            if prefer_labelled(kept/'0.json',other/'0.json'):folder={**identity,'speakers':'builtin'}
            elif (other/'0.json').is_file() or waiting:folder=plain
            else:folder=identity
            if folder!=identity:
                cache=Checkpoint(config.TRANSCRIPT_PATH,source,{**contract,'options':folder})
                adapter.state=cache.root/'pending.json';adapter.tidy(cache.root/'0.json')
                if discard_pending:adapter.abandon()
        elif identity.get('speakers')!='builtin' and not refresh and not cache.has(0):
            gemini.finish_pending(type(adapter)(kept/'pending.json',True),kept/'0.json',source,model,options,discard_pending)
            if (kept/'0.json').is_file():
                print(f'Using the words of the saved {provider.title()} response; nothing is sent',flush=True)
                cache.write(0,module.without_labels(json.loads((kept/'0.json').read_text(encoding='utf-8'))))
    print('Single request; transcript streaming disabled. ASR progress: '+str(cache.root),flush=True)
    if cache.has(0) and not refresh:raw=cache.read(0)
    else:
        if cached_only:
            from src.core.speech.gemini import NeedsPayment
            raise NeedsPayment('The saved result of this engine is not there (the engine, language or checkpoint changed); '
                               'the saved transcript is unchanged. Add --force to transcribe again.' if provider=='local' else
                               f'These speakers need a new {provider.title()} request, which is billed; the saved '
                               'transcript is unchanged. Add --force to send it.')
        done=threading.Event();started=time.monotonic()
        def waiting():
            # A live adapter shows the words as they arrive instead.
            while not done.wait(5) and not getattr(adapter,'streams',False):
                print(f'Local engine running: {int(time.monotonic()-started)}s' if provider=='local' else
                      f'Server response pending: {int(time.monotonic()-started)}s (server percentage unavailable)',flush=True)
        thread=threading.Thread(target=waiting,daemon=True);thread.start()
        try:raw=adapter.request(source,model,hosted_options(options) if provider=='soniox' else options,enabled)
        finally:done.set();thread.join()
        # Noted before it is stored, so no moment has the response on disk and the saved transcript unmarked.
        if on_response and provider in ('gemini','local','daglo','soniox'):on_response(cache.root/'0.json',raw)
        cache.write(0,raw)
        # Speakers found for an earlier response do not belong to this one.
        if provider in ('gemini','local','daglo','soniox'):
            from src.core.speech import gemini
            (cache.root/gemini.LOCAL_SPEAKERS).unlink(missing_ok=True)
        if provider in ('soniox','gemini','daglo'):adapter.finish()
    note=None
    # Labels are there to fall back on only in a response that was asked for them.
    asked=provider=='soniox' or provider in ('gemini','daglo') and local_speakers and cache.root==kept
    # What an earlier run over this same response ended with, when that was this machine's speakers.
    previous=None
    if provider in ('gemini','daglo','soniox') and local_speakers:
        previous=gemini.stored(cache.root,gemini.RUN)
        if not (previous and previous.get('made')=='local' and gemini.stored(cache.root,gemini.LOCAL_SPEAKERS)):previous=None
    def separate(raw,transcript,made,label=None):
        """The speakers of this machine beside `raw`; if it cannot, the earlier ones, or else `raw` with the service's."""
        try:
            found=gemini.add_local_speakers(source,options,cache.root/gemini.LOCAL_SPEAKERS,refresh,transcript)
        except gemini.SpeakerStepError as error:
            if not asked or not has_labels(adapter,raw):raise
            if previous:
                return ({**raw,'local_speakers':gemini.stored(cache.root,gemini.LOCAL_SPEAKERS)},
                        gemini.fallback_note(provider,error.reason,kept=True))
            gemini.record_run(cache.root,options,'fallback',label,error.reason)
            return raw,gemini.fallback_note(provider,error.reason)
        gemini.record_run(cache.root,options,made,label)
        return {**raw,'local_speakers':found},None
    if provider=='gemini' and model==gemini.FILE_MODEL:
        # Recorded before the local step, so that a failure there still says local speakers were wanted.
        if not previous:
            gemini.record_run(cache.root,options,'over_limit' if over_limit else 'off' if not enabled else 'local' if local_speakers else 'builtin')
        if local_speakers:raw,note=separate(raw,'Gemini transcript','local')
    if provider=='local':
        from src.core.speech import gemini
        gemini.record_run(cache.root,options,'local' if enabled else 'off',model)
        if enabled and raw.get('words'):
            print(f'[{model}] separating speakers',flush=True)
            raw,_=separate(raw,'transcript','local',model)
    if provider in ('daglo','soniox'):
        if not previous:
            gemini.record_run(cache.root,options,'off' if not enabled else 'local' if local_speakers else 'builtin',model)
        if local_speakers:raw,note=separate(raw,f'{gemini.SERVICES[provider]} transcript','local',model)
    result=assemble([(0,raw)],model,adapter,timestamps,enabled)
    if provider in ('gemini','daglo'):result.asr_issues+=adapter.issues(raw)
    if provider=='daglo' and any(issue['code']=='word_annotations_mismatch' for issue in result.asr_issues):
        print('[WARN] daglo: some text came without word times or speakers; the transcript keeps it, '
              'check it against the recording',flush=True)
    if provider in ('gemini','daglo'):
        for issue in result.asr_issues:
            if issue['code']=='diarization_missing':print('[warn] no speaker labels came back; the transcript is marked partial',flush=True)
    if all(i.get('code')=='empty_asr_response' for i in result.asr_issues) and not adapter.normalize(raw)['text'].strip():raise ASRResponseError('No ASR text; original response saved at '+str(cache.root))
    if provider=='local':
        from src.core.speech.local.adapter import warning_text
        found=adapter.issues(raw);result.asr_issues+=found
        for issue in found:print('[WARN] '+warning_text(model,issue),flush=True)
    from src.core.speech.labels import friendly_speakers
    result=friendly_speakers(result)
    if provider in ('local','daglo','soniox'):
        result.speaker_setting=gemini.speaker_setting(options,model)
    if provider=='gemini' and model==gemini.FILE_MODEL:
        result.speaker_setting=gemini.speaker_setting(options)
        result.asr_notes=[gemini.OVER_LIMIT_NOTE] if over_limit else []
    if note:
        # Not the setting that was asked for, so that the next run tries the local step again.
        result.speaker_setting='fallback';result.asr_notes=[note]
        if note.get('kept'):result.speaker_setting=previous['setting'];result.kept_local=True
    result.asr_cache=str(cache.root)
    result.translation_target=options.get('translation_target')
    print(str(result),flush=True)
    if note:print('\n[WARN] '+gemini.note_text(note),flush=True)
    return result
