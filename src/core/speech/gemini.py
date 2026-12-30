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
JOB_LIFETIME=55*24*3600        # and a stored interaction after this, on the paid tier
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
    return redact_key(value,credential('gemini'))


def redact_key(value,key):
    """`value` with every spelling of `key` replaced, at any depth."""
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


SETTINGS=('diarizer','save_translated_audio','send_speed')


def check_settings(options):
    unknown=sorted(set(options_for(options))-set(SETTINGS))
    if unknown:
        raise ASRResponseError(f'Unknown stages.asr.options.provider_options.gemini setting: {", ".join(unknown)}; '
                               f'the valid ones are {", ".join(SETTINGS)}')


def local_diarization(options,provider='gemini'):
    """Whether this machine separates the speakers; only when chosen, otherwise the service does."""
    value=(options.get('provider_options') or {}).get(provider,{}).get('diarizer','builtin')
    if value not in ('builtin','local'):
        raise ASRResponseError(f'stages.asr.options.provider_options.{provider}.diarizer must be builtin or local')
    return value=='local'


def speakers_for(model,options,enabled,duration):
    """Whether this recording gets speakers. Past Gemini's own limit the default is a transcript without them, said aloud."""
    check_settings(options)
    if model!=FILE_MODEL or not enabled or local_diarization(options) or duration<=DIARIZE_MAX_SECONDS:return enabled
    ways=('Set stages.asr.options.provider_options.gemini.diarizer to local (needs: scr local setup diarize), '
          'or use --engine soniox/stt-async-v6')
    limit=f'gemini-transcribe-1 separates speakers only up to 15 minutes (input is {duration/60:.1f} minutes)'
    # An explicit request is refused rather than quietly ignored.
    if options.get('diarize') is True:raise ASRResponseError(f'{limit}; nothing was sent. {ways}, or leave diarize unset')
    print(f'[WARN] {limit}; this transcript will have NO speakers. {ways}.',flush=True)
    return False


LOCAL_SPEAKERS='local-speakers.json'
RUN='speakers.json'            # who was to separate the speakers in the last run over a cached response, and what was done
OVER_LIMIT_NOTE={'code':'speakers_skipped_over_15_minutes'}
FALLBACK='local_speakers_fallback'
SERVICES={'soniox':'Soniox','daglo':'Daglo','gemini':'Gemini'}
NOTE_TEXT={OVER_LIMIT_NOTE['code']:'15분을 넘는 녹음이라 화자 없이 전사했습니다. 화자가 필요하면 '
           'stages.asr.options.provider_options.gemini.diarizer를 local로 두세요.'}


class SpeakerStepError(ASRResponseError):
    """The transcript is paid for and saved; only separating the speakers on this machine failed."""


def fallback_note(provider,reason,kept=False):
    """`kept`: an earlier result of this machine is what stays, not the service's labels."""
    note={'code':FALLBACK,'provider':provider,'reason':reason}
    if kept:note['kept']=True
    return note


def _whose_labels(note):
    text=f'화자 표시는 {SERVICES.get(note.get("provider"),note.get("provider"))}가 붙인 것입니다.'
    if note.get('provider')=='soniox':
        text+=(' 이 표시는 말하는 사람이 많으면 믿기 어렵습니다(33명이 발언한 회의에서 8명만 구분).'
               ' Soniox 문서상 녹음당 최대 15명까지 구분합니다.')
    return text


def page_notice(notes):
    """What a reader of a published transcript should know: one line, without the technical reason or commands."""
    for note in notes or []:
        if note.get('code')==FALLBACK and not note.get('kept'):
            return '[안내] 로컬 화자 분리를 실행하지 못했습니다. '+_whose_labels(note)
    return None


def note_text(note):
    """What a note recorded next to a transcript says to the user."""
    if note.get('code')!=FALLBACK:return NOTE_TEXT.get(note.get('code'),note.get('code'))
    if note.get('kept'):
        return (f'로컬 화자 분리를 실행하지 못했습니다: {note.get("reason")}\n'
                '  이전에 이 컴퓨터에서 나눈 화자를 그대로 둡니다. 같은 명령을 --force 없이 다시 실행하면 다시 시도합니다.')
    return (f'로컬 화자 분리를 실행하지 못했습니다: {note.get("reason")}\n'
            f'  {_whose_labels(note)}\n'
            '  같은 명령을 --force 없이 다시 실행하면 다시 보내지 않고 로컬 분리만 다시 시도합니다. 이 표시를 그대로 쓰려면 '
            f'stages.asr.options.provider_options.{note.get("provider")}.diarizer를 builtin으로 두세요.')


def short_reason(error):
    """The first and the last line of a failure: what failed, and what the worker said."""
    lines=[line.strip() for line in str(error).splitlines() if line.strip()] or [type(error).__name__]
    return ' '.join(dict.fromkeys((lines[0],lines[-1])))[:300]


class NeedsPayment(ASRResponseError):
    """Only saved responses may be used, and none has what was asked for."""


def speaker_setting(options,model=None):
    """What was asked about speakers, as recorded next to a transcript: a change means doing that step again."""
    if options.get('diarize') is False:return 'off'
    provider=next((name for name in ('daglo','soniox') if str(model).startswith(name+'/')),'gemini')
    if not str(model).startswith('local/') and not local_diarization(options,provider):return 'builtin'
    from src.core.speech.local.diarization import diarization_options
    return 'local '+json.dumps(diarization_options(options),sort_keys=True)


def speakers_changed(recorded,options,model=None):
    """(do the speaker step again, (former, current) diarizer to tell the user about).

    A job whose speakers were made by an earlier default is not redone only because the default moved.
    """
    current=speaker_setting(options,model)
    if recorded==current:return False,None
    providers=options.get('provider_options') or {}
    chosen=providers.get('local') or {}
    if 'diarizer' not in chosen and current.startswith('local ') and recorded.startswith('local '):
        former=json.loads(recorded[6:]).get('diarizer');now=json.loads(current[6:])['diarizer']
        if former!=now:
            as_before={**options,'provider_options':{**providers,'local':{**chosen,'diarizer':former}}}
            try:unchanged=speaker_setting(as_before,model)==recorded
            except ValueError:unchanged=False
            if unchanged:return False,(former,now)
    return True,None


def record_run(folder,options,made,model=None,reason=None):
    record={'setting':speaker_setting(options,model),'made':made}
    if reason:record['reason']=reason
    write_json(Path(folder)/RUN,record)


def stored(folder,name):
    """A JSON object saved in a cache folder, or None if it is absent or unreadable."""
    try:value=json.loads((Path(folder)/name).read_text(encoding='utf-8'))
    except (OSError,ValueError):return None
    return value if isinstance(value,dict) else None


def without_labels(raw):
    """A copy of a response without Gemini's speaker labels, for a run that must not use them."""
    raw=json.loads(json.dumps(raw))
    for step in raw.get('steps') or []:
        for content in (step.get('content') or []) if isinstance(step,dict) else []:
            for note in (content.get('annotations') or []) if isinstance(content,dict) else []:
                if isinstance(note,dict):note.pop('speaker',None)
    return raw


def add_local_speakers(path,options,saved,refresh=False,transcript='Gemini transcript'):
    """Local diarization of the whole recording, kept beside the transcription response and never inside it.

    Another diarizer, setting or a failure here therefore never sends or recognises the recording again.
    """
    from src.core.speech.local.diarization import check_result,diarization_options,diarize
    from src.core.speech.overlap import overlap_intervals
    chosen=diarization_options(options)
    print('Separating speakers on this machine',flush=True)
    try:found=check_result(diarize(path,options,refresh=refresh))
    except (ASRResponseError,RuntimeError,ValueError,OSError,subprocess.SubprocessError) as error:
        again='run the same command again'+(' without --force' if refresh else '')
        failure=SpeakerStepError(f'Local diarization failed: {error}. The {transcript} is saved; {again} '
                                 'to repeat only this step, or set stages.asr.options.diarize to false')
        failure.reason=short_reason(error)
        raise failure from None
    full='channels' in found and found.get('channels_used',0)>=found['channels']
    if full:
        print(f'[WARN] {chosen["diarizer"]} used all {found["channels"]} speaker channels; speakers beyond that are merged. '
              'Use the community-1 diarizer for this recording.',flush=True)
    result={'turns':found['turns'],'speaker_limit_reached':full,
            'overlaps':overlap_intervals(found.get('overlapping_turns') or [],chosen['overlap_min_seconds'],chosen['overlap_merge_gap'])}
    if found.get('batch_sizes'):result['batch_sizes']=found['batch_sizes']
    write_json(saved,result)
    return result


# Written without spaces between words: each token is taken as a word of its own.
UNSPACED=re.compile('[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff'
                    '\uf900-\ufaff\uff66-\uff9f\U00020000-\U0003ffff]')
HANGUL=re.compile('[\uac00-\ud7a3]')


def _by_word(tokens):
    """Tokens can be pieces of a word (Soniox). White space starts a word, and so does another speaker
    heard by the service; punctuation belongs to the word before."""
    words=[];previous=speaker=None          # the latest token that had letters; the latest known label in this word
    for token in tokens:
        text=token.get('text') or ''
        letters=any(character.isalnum() for character in text)
        before=(words[-1][-1].get('text') or '') if words else ''
        if (not words or text[:1].isspace() or before.strip() and before[-1:].isspace()
                or letters and previous is not None and any(c.isalnum() for t in words[-1] for c in t.get('text') or '')
                and (UNSPACED.search(text) or UNSPACED.search(previous) and not HANGUL.search(text)
                     or speaker and token.get('speaker') not in (None,'?',speaker))):
            words.append([token]);speaker=None
        else:words[-1].append(token)
        if letters:
            previous=text
            if token.get('speaker') not in (None,'?'):speaker=token['speaker']
    return words


def _span(word):
    """(start, end) in seconds of a word, from its letters where they have times; None without any time."""
    timed=[t for t in word if t.get('start_ms') is not None]
    timed=[t for t in timed if any(c.isalnum() for c in t.get('text') or '')] or timed
    if not timed:return None
    return (min(t['start_ms'] for t in timed)/1000,
            max(t['end_ms'] if t.get('end_ms') is not None else t['start_ms'] for t in timed)/1000)


def apply_local_speakers(tokens,turns):
    """Give the transcribed words their local speakers, before any layout. Words without a time stay unknown.

    A speaker is given to a whole word, by the time the whole word takes.

    A translation has no times of its own: it follows the latest words the service gave the same label.
    """
    from src.core.speech.local.merge import assign_speakers
    spoken=[t for t in tokens if t.get('translation_status')!='translation']
    words=[(word,span) for word,span in ((word,_span(word)) for word in _by_word(spoken)) if span]
    found=assign_speakers([{'start':start,'end':end} for _,(start,end) in words],turns)
    service=[t.get('speaker') for t in tokens]
    for token in spoken:token['speaker']='?' if turns else None
    for (word,_),heard in zip(words,found):
        for token in word:token['speaker']=heard['speaker']
    heard={};latest=None
    for token,label in zip(tokens,service):
        if token.get('translation_status')=='translation':token['speaker']=heard.get(label,latest)
        else:heard[label]=latest=token['speaker']
    return tokens


def replayed(contract,raws,cache):
    """(raws, whether to label speakers) for a stored result, without running anything.

    Labels are asked for and absent when the local step failed or its file is gone, so that the result says so.
    """
    if contract.get('provider')=='local':
        if (stored(cache,RUN) or {}).get('made')=='off':return raws,False
        local=stored(cache,LOCAL_SPEAKERS)
        # Without the file the words stay unlabelled and the result says so; older caches hold their speakers.
        if local and {'turns','overlaps','speaker_limit_reached'}<=set(local):
            raws=[(index,{**raw,'local_speakers':local}) for index,raw in raws]
        return raws,True
    strip=without_labels
    provider=contract.get('provider')
    if provider=='daglo':from src.core.speech.daglo import without_labels as strip
    elif provider=='soniox':from src.core.speech.soniox import without_labels as strip
    elif contract['model']!=FILE_MODEL:return raws,False
    made=(stored(cache,RUN) or {}).get('made')
    if made in ('off','over_limit') and provider!='soniox':return raws,False
    # Soniox is always asked for its labels; so are Daglo and Gemini unless the identity says otherwise.
    labelled=provider=='soniox' or contract.get('options',{}).get('speakers')=='builtin'
    if labelled and made!='local':return raws,True
    local=stored(cache,LOCAL_SPEAKERS)
    if local and {'turns','overlaps','speaker_limit_reached'}<=set(local):
        return [(index,{**raw,'local_speakers':local}) for index,raw in raws],True
    # Without the local result the service's labels are not passed off as it.
    return [(index,strip(raw)) for index,raw in raws],labelled or made=='local'


def asks_labels(options,duration):
    """Whether the file model is asked for speakers. Also when this machine separates them, as far as Gemini can:
    measured over seven clips it cost 0.14% more tokens, and the labels are what is left when this machine cannot."""
    return not local_diarization(options) or duration is not None and duration<=DIARIZE_MAX_SECONDS


def cache_identity(model,options,speakers,duration=None):
    """Only what changes the paid request or what it keeps. Anything else must not make the recording paid again."""
    from src.core.speech.gemini_live import TRANSLATE_MODEL
    identity={}
    if options.get('language'):identity['language']=options['language'].lower()
    if model==TRANSLATE_MODEL:
        if options.get('translation_target'):identity['translation_target']=options['translation_target'].lower()
        if options_for(options).get('save_translated_audio'):identity['save_translated_audio']=True
    if model==FILE_MODEL and speakers and asks_labels(options,duration):identity['speakers']='builtin'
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
    local=local_diarization(options)
    if diarize and local:
        from src.core.speech.local.diarization import check_diarization
        try:check_diarization(options)
        except (ASRResponseError,RuntimeError,ValueError) as error:
            raise ASRResponseError(f'{error}. provider_options.gemini.diarizer is local; nothing was sent') from None
    return GeminiAdapter(Path(root)/'pending.json',diarize and asks_labels(options,duration))


def finish_pending(adapter,result,path,model,options,discard=False):
    """Wait for a request with the service's labels that an earlier run left unfinished: it has the words.

    For the Gemini and Daglo file adapters. `adapter` holds that request's state and `result` is where its
    response belongs. A request of unknown outcome raises, as it does for the run that made it.
    """
    if result.is_file():return
    if discard:return adapter.abandon()
    # An upload with no request made yet (Gemini keeps only its file name) has cost nothing.
    if not set(adapter._pending())-{'file'}:return
    write_json(result,adapter.request(path,model,options,True))
    adapter.finish()


def _milliseconds(value):
    """A duration string such as "1.200s"."""
    try:return round(float(str(value).removesuffix('s'))*1000)
    except ValueError:return None


def _spoken(data):
    return any(c.isalnum() for c in data.decode('utf-8','ignore'))


def _spell(text,words):
    """[(piece of text, its annotation or None)]; the pieces are the text, nothing added or lost.

    start_index and end_index are UTF-8 byte offsets. A word whose range does not hold it is taken
    where it follows directly, or where it occurs only once; otherwise its stretch has no owner.
    """
    data=text.encode('utf-8');position=0;pieces=[]
    marks=CLOSERS+TERMINATORS+',;:、，…'
    for word in words:
        needle=str(word.get('text') or '').strip().encode('utf-8')
        if not needle:continue
        start,end=word.get('start_index'),word.get('end_index')
        if not (isinstance(start,int) and isinstance(end,int) and position<=start<end<=len(data)
                and data[start:end].strip()==needle):
            start=data.find(needle,position)
            if start<0 or _spoken(data[position:start]) and data.find(needle,start+1)>=0:continue
            end=start+len(needle)
        gap=data[position:start].decode('utf-8','ignore')
        if _spoken(data[position:start]):
            pieces.append((gap.rstrip(),None));gap=gap[len(gap.rstrip()):]
        # Punctuation right after a word belongs to it.
        rest=data[end:].decode('utf-8','ignore')
        tail=rest[:len(rest)-len(rest.lstrip(marks))]
        piece=gap+data[start:end].decode('utf-8','ignore')+tail
        pieces.append((piece,word));position=end+len(tail.encode('utf-8'))
    rest=data[position:]
    if _spoken(rest):pieces.append((rest.decode('utf-8','ignore'),None))
    elif rest and pieces:pieces[-1]=(pieces[-1][0]+rest.decode('utf-8','ignore'),pieces[-1][1])
    return pieces


def _tokens(steps):
    """word_info annotations as the token shape sentences() reads, keeping the text's own spacing."""
    tokens=[];texts=[]
    for step in steps:
        if not isinstance(step,dict) or step.get('type')!='model_output':continue
        for content in step.get('content') or []:
            if not isinstance(content,dict) or content.get('type')!='text':continue
            text=content.get('text') or '';texts.append(text)
            words=[a for a in content.get('annotations') or [] if isinstance(a,dict) and a.get('type')=='word_info']
            labelled=any(w.get('speaker') is not None for w in words)
            pieces=_spell(text,words) if text.strip() else [((' ' if i else '')+str(w.get('text') or ''),w) for i,w in enumerate(words)]
            if pieces and tokens and not pieces[0][0][:1].isspace():pieces[0]=(' '+pieces[0][0],pieces[0][1])
            for piece,word in pieces:
                if word is None:
                    # Text no annotation accounts for: kept, and shown as nobody's in particular.
                    tokens.append({'text':piece,'speaker':'?' if labelled or any(x['speaker'] for x in tokens) else None,
                                   'start_ms':None,'end_ms':None,'mismatch':True})
                else:
                    tokens.append({'text':piece,'speaker':word.get('speaker'),
                                   'start_ms':_milliseconds(word.get('start_offset')),'end_ms':_milliseconds(word.get('end_offset'))})
    return tokens,' '.join(t.strip() for t in texts if t.strip())


class GeminiAdapter(SpeechAdapter):
    """`state` keeps the remote ids so an interrupted run resumes instead of paying twice."""
    def __init__(self,state=None,builtin=False):
        self.state=Path(state) if state else None
        self.remote={};self.builtin=builtin

    def normalize(self,data):
        if isinstance(data,dict) and 'pieces' in data:
            from src.core.speech.gemini_live import tokens_of
            tokens=tokens_of(data)
        elif isinstance(data,dict) and isinstance(data.get('steps'),list):
            tokens,text=_tokens(data['steps'])
            if not tokens:return super().normalize({'text':text})
        else:return super().normalize(data)
        local=data.get('local_speakers')
        if local:tokens=apply_local_speakers(tokens,local['turns'])
        if not tokens:return super().normalize({'text':''})
        source=''.join(t['text'] for t in tokens if t.get('translation_status')!='translation')
        result=SonioxAdapter().normalize({'tokens':tokens,'text':source,'verbatim_spacing':True})
        if local:result.update(overlaps=local['overlaps'],speaker_limit_reached=local['speaker_limit_reached'])
        return result

    def issues(self,raw):
        if not isinstance(raw,dict):return []
        status=raw.get('status')
        found=[{'code':'incomplete_response','status':status}] if status in ('incomplete','requires_continuation') else []
        if isinstance(raw.get('steps'),list) and any(t.get('mismatch') for t in _tokens(raw['steps'])[0]):
            found.append({'code':'word_annotations_mismatch'})
        local=raw.get('local_speakers')
        if local and local.get('turns') and isinstance(raw.get('steps'),list):
            tokens=_tokens(raw['steps'])[0]
            if tokens and all(t['start_ms'] is None for t in tokens):found.append({'code':'speaker_times_missing'})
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
                if time.time()-since>JOB_LIFETIME and left.get('interaction_id'):
                    print(f'[warn] gemini interaction {left.pop("interaction_id")} could not be deleted and is past the '
                          '55 day retention; no longer retried',flush=True)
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
        if self.builtin:mode['diarization_mode']='speaker'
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
                    hint='' if status=='in_progress' else ', or --discard-pending to give it up and send it again (billed again)'
                    raise ASRResponseError(f'Gemini still {status} after {timeout}s; run the same command again to resume{hint}')
                if reported is None or elapsed-reported>=15:
                    reported=elapsed;print(f'Gemini {status}: {elapsed}s',flush=True)
                time.sleep(POLL_SECONDS)
            # Nothing is stored or deleted for a result that cannot be read.
            if not isinstance(job.get('steps'),list):raise ASRResponseError('Gemini returned an unreadable transcript; run again to resume')
            result={**job,'id':remote['interaction_id']}
            return result


def _reason(response):
    """The server's own error message, without the key and then shortened."""
    try:return ': '+redact(str(response.json()['error']['message']))[:300]
    except (ValueError,KeyError,TypeError):return ''
