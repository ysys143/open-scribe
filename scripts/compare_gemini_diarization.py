"""Speaker diarization of hosted recognisers against local diarizers, on fixed public clips.

    python scripts/compare_gemini_diarization.py prepare OUT --bench DIR --ami-text FILE --zeroth PARQUET
    GEMINI_API_KEY=... python scripts/compare_gemini_diarization.py gemini OUT --cap 0.35   # billed
    python scripts/compare_gemini_diarization.py prepare-long OUT --bench DIR --ami-text FILE --zeroth PARQUET
    SONIOX_API_KEY=... python scripts/compare_gemini_diarization.py soniox OUT --cap 0.40    # billed, USD
    python scripts/compare_gemini_diarization.py daglo OUT --dry-run                         # minutes and KRW
    DAGLO_API_KEY=... python scripts/compare_gemini_diarization.py daglo OUT --cap 3000      # billed, KRW
    python scripts/compare_gemini_diarization.py score OUT --merge PATH/local/merge.py [--alt-ref diar-forced-alignment]

`prepare` writes OUT/{clip}.wav/.rttm/.uem/.words.json and manifest.json before anything is
recognised. Local systems put their full (overlapping) turns in OUT/local/<system>/<clip>.rttm and the one-speaker view that
words are joined to in OUT/local-exclusive/<system>/<clip>.rttm. `prepare` needs
pyarrow and numpy, `score` needs pyannote.metrics, rapidfuzz, scipy and numpy; no audio or
result belongs in the repository.
"""
import argparse,hashlib,importlib.util,json,math,os,random,re,statistics,subprocess,sys,time,unicodedata,wave
from pathlib import Path

MODEL='google/gemini-transcribe-1'
PRICE_PER_MINUTE=0.0032        # USD, ai.google.dev/gemini-api/docs/pricing on 2026-12-30
SONIOX_PER_HOUR=0.10           # USD, async file, diarization included; soniox.com/pricing on 2026-12-30
# Fixed before any result was seen. AMI: the test meetings (the dev ones tuned the local settings),
# minutes 5 to 12. Korean: the start of each composite, ended at a turn boundary.
AMI_MEETINGS=('ES2004a','IS1009c','TS3003d','EN2002a')
AMI_WINDOW=(300.0,720.0)
# name: (speakers, minutes used to generate the composite, seconds kept)
KOREAN={'ko2':(2,4,240),'ko4':(4,10,360),'ko8':(8,12,480)}
DAGLO_URL='https://apis.daglo.ai/stt/v1/async/transcripts'     # apis.daglo.ai/openapi.prod.yaml
DAGLO_KRW_PER_MINUTE=10        # async STT, VAT excluded; developers.daglo.ai/pricing on 2026-12-30
VAT=1.1
DAGLO_LANGUAGE={'en':'en-US','ko':'ko-KR'}
SEGMENT_GAP=1.0                # seconds; Gemini words of one speaker this close form one segment


# Data -------------------------------------------------------------------------------------------

def read_rttm(path):
    turns=[]
    for line in Path(path).read_text().splitlines():
        fields=line.split()
        if fields:turns.append({'start':float(fields[3]),'end':float(fields[3])+float(fields[4]),'speaker':fields[7]})
    return sorted(turns,key=lambda t:(t['start'],t['end']))


def write_clip(out,name,pcm,turns,words,info):
    with wave.open(str(out/(name+'.wav')),'wb') as audio:
        audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(16000);audio.writeframes(pcm)
    seconds=len(pcm)/32000
    (out/(name+'.rttm')).write_text(''.join(
        f'SPEAKER {name} 1 {t["start"]:.3f} {t["end"]-t["start"]:.3f} <NA> <NA> {t["speaker"]} <NA> <NA>\n' for t in turns))
    (out/(name+'.uem')).write_text(f'{name} 1 0.000 {seconds:.3f}\n')
    (out/(name+'.words.json')).write_text(json.dumps(words,ensure_ascii=False,indent=1),encoding='utf-8')
    spoken=covered=0.0
    edges=sorted({x for t in turns for x in (t['start'],t['end'])})
    for low,high in zip(edges,edges[1:]):
        active=len({t['speaker'] for t in turns if t['start']<=low and t['end']>=high})
        if active:spoken+=high-low
        if active>1:covered+=high-low
    return {'clip':name,'seconds':round(seconds,3),'speakers':len({t['speaker'] for t in turns}),
            'overlap_percent_of_speech':round(100*covered/spoken,1),
            'sha256':hashlib.sha256((out/(name+'.wav')).read_bytes()).hexdigest(),**info}


def composite(rows,name,speakers,minutes):
    """The `mix` recipe of the local benchmark (feat/local-engines), keeping each turn's text."""
    import numpy as np
    pool={}
    for row in rows:pool.setdefault(str(row['speaker_id']),[]).append(row)
    ranked=sorted(pool,key=lambda s:(-len(pool[s]),s))

    def decode(data):
        pcm=subprocess.run(['ffmpeg','-v','error','-i','-','-f','s16le','-ac','1','-ar','16000','-'],
                           input=data,check=True,capture_output=True).stdout
        samples=np.frombuffer(pcm,dtype='<i2')
        frames=samples[:len(samples)//320*320].reshape(-1,320).astype(np.float32)
        loud=np.flatnonzero(np.sqrt((frames**2).mean(axis=1))>330)
        return samples[loud[0]*320:(loud[-1]+1)*320]

    chooser=random.Random(name);chosen=ranked[:speakers]
    remaining={s:[] for s in chosen};pieces=[];turns=[];position=0.0;previous=None;count=0
    while position<minutes*60:
        speaker=chosen[count] if count<len(chosen) else chooser.choice([c for c in chosen if c!=previous])
        if not remaining[speaker]:remaining[speaker]=chooser.sample(pool[speaker],len(pool[speaker]))
        row=remaining[speaker].pop();samples=decode(row['audio']['bytes'])
        gap=np.zeros(int(chooser.uniform(0.2,1.0)*16000),dtype='<i2')
        pieces+=[samples.tobytes(),gap.tobytes()]
        turns.append({'start':position,'end':position+len(samples)/16000,'speaker':'zeroth'+speaker,'text':row['text']})
        position+=(len(samples)+len(gap))/16000
        previous,count=speaker,count+1
    return b''.join(pieces),turns


def prepare(out,bench,ami_text,zeroth):
    import pyarrow.parquet as parquet
    out.mkdir(parents=True,exist_ok=True)
    if (out/'manifest.json').exists():raise SystemExit('manifest.json exists: excerpts are fixed once')
    clips=[];source=json.loads(Path(ami_text).read_text());begin,end=AMI_WINDOW
    ami_audio=json.loads((bench/'source.json').read_text())
    for meeting in AMI_MEETINGS:
        with wave.open(str(bench/(meeting+'.wav')),'rb') as audio:
            audio.setpos(int(begin*16000));pcm=audio.readframes(int((end-begin)*16000))
        turns=[{'start':max(t['start'],begin)-begin,'end':min(t['end'],end)-begin,'speaker':t['speaker']}
               for t in read_rttm(bench/(meeting+'.rttm')) if t['end']>begin and t['start']<end]
        words=[{'start':round(r['begin_time']-begin,3),'speaker':r['speaker_id'],'text':r['text']}
               for r in sorted(source['rows'],key=lambda r:r['begin_time'])
               if r['meeting_id']==meeting and begin<=(r['begin_time']+r['end_time'])/2<end]
        clips.append(write_clip(out,f'{meeting}_05-12',pcm,turns,words,{
            'language':'en','synthetic':False,'window_seconds':[begin,end],
            'origin':f'AMI Meeting Corpus Mix-Headset {meeting}; audio {ami_audio["dataset"]}@{ami_audio["revision"][:10]}',
            'licence':'CC BY 4.0','reference_turns':'BUTSpeechFIT/AMI-diarization-setup only_words',
            'reference_text':f'edinburghcstr/ami@{source["revision"][:10]} ihm test, utterances with midpoint in the window'}))
    rows=parquet.read_table(zeroth).to_pylist()
    for name,(speakers,minutes,limit) in KOREAN.items():
        pcm,turns=composite(rows,name,speakers,minutes)
        existing=bench/(name+'.rttm')
        if existing.is_file():     # the rebuilt composite must be the recording the others used
            old=read_rttm(existing)
            same=len(old)==len(turns) and all(abs(a['start']-b['start'])<0.01 and a['speaker']==b['speaker'] for a,b in zip(old,turns))
            with wave.open(str(bench/(name+'.wav')),'rb') as audio:same=same and audio.readframes(audio.getnframes())==pcm
            if not same:raise SystemExit(name+': rebuilt composite differs from the benchmark recording')
        kept=[t for t in turns if t['end']<=limit]
        cut=kept[-1]['end']+0.2
        clips.append(write_clip(out,name,pcm[:int(cut*16000)*2],kept,
            [{'start':round(t['start'],3),'speaker':t['speaker'],'text':t['text']} for t in kept],{
            'language':'ko','synthetic':True,'window_seconds':[0,round(cut,3)],
            'origin':'Zeroth-Korean test split (kresnik/zeroth_korean), read sentences spliced with 0.2-1.0 s gaps, no overlap'
                     +('' if existing.is_file() else '; made for this comparison with the same recipe'),
            'licence':'CC BY 4.0','reference_turns':'splice positions','reference_text':'corpus sentence of each turn'}))
    (out/'manifest.json').write_text(json.dumps({'fixed_at':time.strftime('%Y-%m-%dT%H:%M:%S%z'),'clips':clips},
                                                ensure_ascii=False,indent=1),encoding='utf-8')
    for c in clips:print(c['clip'],f'{c["seconds"]/60:.1f} min',c['speakers'],'speakers',f'overlap {c["overlap_percent_of_speech"]}%')
    print(f'total {sum(c["seconds"] for c in clips)/60:.1f} min')


def prepare_long(out,bench,ami_text,zeroth):
    """Whole recordings: the two longest AMI test meetings and the benchmark's long composite."""
    import pyarrow.parquet as parquet
    if (out/'manifest-long.json').exists():raise SystemExit('manifest-long.json exists: clips are fixed once')
    source=json.loads(Path(ami_text).read_text());ami_audio=json.loads((bench/'source.json').read_text());clips=[]
    def length(meeting):
        with wave.open(str(bench/(meeting+'.wav')),'rb') as audio:return audio.getnframes()/16000
    for meeting in sorted(sorted(AMI_MEETINGS,key=length,reverse=True)[:2]):
        with wave.open(str(bench/(meeting+'.wav')),'rb') as audio:pcm=audio.readframes(audio.getnframes())
        words=[{'start':r['begin_time'],'speaker':r['speaker_id'],'text':r['text']}
               for r in sorted(source['rows'],key=lambda r:r['begin_time']) if r['meeting_id']==meeting]
        clips.append(write_clip(out,f'{meeting}_full',pcm,read_rttm(bench/(meeting+'.rttm')),words,{
            'language':'en','synthetic':False,
            'origin':f'AMI Meeting Corpus Mix-Headset {meeting}, whole; audio {ami_audio["dataset"]}@{ami_audio["revision"][:10]}',
            'licence':'CC BY 4.0','reference_turns':'BUTSpeechFIT/AMI-diarization-setup only_words',
            'reference_text':f'edinburghcstr/ami@{source["revision"][:10]} ihm test'}))
    pcm,turns=composite(parquet.read_table(zeroth).to_pylist(),'ko4long',4,60)
    with wave.open(str(bench/'ko4long.wav'),'rb') as audio:
        if audio.readframes(audio.getnframes())!=pcm:raise SystemExit('ko4long: rebuilt composite differs from the benchmark recording')
    clips.append(write_clip(out,'ko4long',pcm,turns,
        [{'start':round(t['start'],3),'speaker':t['speaker'],'text':t['text']} for t in turns],{
        'language':'ko','synthetic':True,
        'origin':'Zeroth-Korean test split, read sentences spliced with 0.2-1.0 s gaps, no overlap (the benchmark ko4long)',
        'licence':'CC BY 4.0','reference_turns':'splice positions','reference_text':'corpus sentence of each turn'}))
    (out/'manifest-long.json').write_text(json.dumps({'fixed_at':time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'rule':'the two longest AMI test meetings and the whole ko4long composite','clips':clips},ensure_ascii=False,indent=1),encoding='utf-8')
    for c in clips:print(c['clip'],f'{c["seconds"]/60:.1f} min',c['speakers'],'speakers',f'overlap {c["overlap_percent_of_speech"]}%')


# Requests (billed) ------------------------------------------------------------------------------

def gemini(out,cap,conditions=('A','B')):
    if not os.getenv('GEMINI_API_KEY'):raise SystemExit('GEMINI_API_KEY is not set for this process')
    work=out/'gemini';work.mkdir(exist_ok=True)
    settings=work/'settings.json'
    settings.write_text(json.dumps({'version':1,'paths':{'data':str(work/'data'),'cache':str(work/'cache')}}))
    os.environ['OPEN_SCRIBE_SETTINGS']=str(settings)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from src.core.speech.adapters import single_request
    ledger_path=work/'ledger.json'
    ledger=json.loads(ledger_path.read_text()) if ledger_path.is_file() else []
    config=type('Config',(),{'TRANSCRIPT_PATH':work/'transcripts'})
    for clip in json.loads((out/'manifest.json').read_text())['clips']:
        for condition,diarize in [(c,c=='A') for c in conditions]:      # A asks for speakers, B does not
            target=work/condition/(clip['clip']+'.json')
            if target.is_file():continue
            usd=clip['seconds']/60*PRICE_PER_MINUTE;total=sum(e['usd'] for e in ledger)
            if total+usd>cap:raise SystemExit(f'[cap] would reach ${total+usd:.3f}; stopped')
            # Counted before sending, so a failed or unknown request stays counted.
            ledger.append({'clip':clip['clip'],'condition':condition,'minutes':round(clip['seconds']/60,3),'usd':round(usd,5)})
            ledger_path.write_text(json.dumps(ledger,indent=1))
            print(f'[cost] {clip["clip"]} {condition}: ${usd:.4f}; total ${total+usd:.4f}',flush=True)
            options={'diarize':diarize,**({'provider_options':{'gemini':{'builtin_diarization':True}}} if diarize else {})}
            result=single_request(config,out/(clip['clip']+'.wav'),MODEL,options,'gemini',diarize,True)
            target.parent.mkdir(exist_ok=True)
            target.write_text((Path(result.asr_cache)/'0.json').read_text(encoding='utf-8'),encoding='utf-8')
    print(f'spent at list price ${sum(e["usd"] for e in ledger):.4f}')


def all_clips(out):
    clips=[]
    for name in ('manifest.json','manifest-long.json'):
        if (out/name).is_file():clips+=[{**c,'long':name=='manifest-long.json'} for c in json.loads((out/name).read_text())['clips']]
    return clips


def soniox(out,cap):
    if not os.getenv('SONIOX_API_KEY'):raise SystemExit('SONIOX_API_KEY is not set for this process')
    work=out/'soniox';work.mkdir(exist_ok=True)
    settings=work/'settings.json'
    settings.write_text(json.dumps({'version':1,'paths':{'data':str(work/'data'),'cache':str(work/'cache')}}))
    os.environ['OPEN_SCRIBE_SETTINGS']=str(settings)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from src.core.speech.adapters import single_request
    from src.core.speech.soniox import SonioxAdapter
    ids_path=work/'ids.json';ledger_path=work/'ledger.json'
    ids=json.loads(ids_path.read_text()) if ids_path.is_file() else []
    ledger=json.loads(ledger_path.read_text()) if ledger_path.is_file() else []
    post=SonioxAdapter._post
    def recorded(self,client,endpoint,step,**kwargs):
        made=post(self,client,endpoint,step,**kwargs)
        ids.append({'kind':endpoint.strip('/'),'id':made});ids_path.write_text(json.dumps(ids,indent=1))
        return made
    SonioxAdapter._post=recorded
    # The account also holds the user's own jobs: never list it, even to find a lost one of ours.
    def refuse(*args):raise SystemExit('a create answer was lost; not looking it up, because that lists the account')
    SonioxAdapter._find=refuse
    config=type('Config',(),{'TRANSCRIPT_PATH':work/'transcripts'})
    for clip in all_clips(out):
        target=work/(clip['clip']+'.json')
        if target.is_file():continue
        usd=clip['seconds']/3600*SONIOX_PER_HOUR;total=sum(e['usd'] for e in ledger)
        if total+usd>cap:raise SystemExit(f'[cap] would reach ${total+usd:.3f}; stopped')
        ledger.append({'clip':clip['clip'],'minutes':round(clip['seconds']/60,3),'usd':round(usd,5)})
        ledger_path.write_text(json.dumps(ledger,indent=1))
        print(f'[cost] {clip["clip"]}: ${usd:.4f}; total ${total+usd:.4f}',flush=True)
        result=single_request(config,out/(clip['clip']+'.wav'),'soniox/stt-async-v6',{},'soniox',True,True,True)
        target.write_text((Path(result.asr_cache)/'0.json').read_text(encoding='utf-8'),encoding='utf-8')
    soniox_check(ids)
    print(f'spent at list price ${sum(e["usd"] for e in ledger):.4f}')


def soniox_check(ids):
    """Ask for each thing this comparison made by its id; only 404 counts as gone."""
    import httpx
    gone=0
    for item in ids:
        status=httpx.get(f'https://api.soniox.com/v1/{item["kind"]}/{item["id"]}',
                         headers={'Authorization':'Bearer '+os.environ['SONIOX_API_KEY']},timeout=30).status_code
        if status==404:gone+=1
        else:print(f'[warn] still there or unknown: {item["kind"]} {item["id"]} HTTP {status}')
    print(f'deletion check: {gone}/{len(ids)} of the ids made here answer 404')


class UnknownOutcome(RuntimeError):
    pass


def daglo_cost(clips):
    """(audio minutes, KRW with VAT, KRW if every request were rounded up to a whole minute)."""
    minutes=sum(c['seconds'] for c in clips)/60
    return (minutes,minutes*DAGLO_KRW_PER_MINUTE*VAT,
            sum(math.ceil(c['seconds']/60) for c in clips)*DAGLO_KRW_PER_MINUTE*VAT)


def daglo_transcribe(client,audio,language,rid,record,wait=5,limit=3600):
    """One clip: upload unless `rid` is already known, then poll. Nothing is ever sent twice."""
    import httpx
    if not rid:
        config={'language':language,'speakerDiarization':{'enable':True}}      # no speaker-count hint
        try:
            with Path(audio).open('rb') as stream:
                response=client.post(DAGLO_URL,files={'file':(Path(audio).name,stream,'audio/wav'),
                                                      'sttConfig':(None,json.dumps(config),'application/json')})
        except httpx.HTTPError as error:raise UnknownOutcome(f'upload outcome unknown ({type(error).__name__})') from None
        if response.status_code>=500:raise UnknownOutcome(f'upload outcome unknown (HTTP {response.status_code})')
        if response.status_code!=200:raise RuntimeError(f'Daglo refused the upload: HTTP {response.status_code}')
        try:rid=response.json()['rid']
        except (ValueError,KeyError,TypeError):raise UnknownOutcome('upload answered without a rid') from None
        record(rid)
    started=time.monotonic();unseen=0
    while time.monotonic()-started<limit:
        response=client.get(f'{DAGLO_URL}/{rid}')
        # A new rid can answer 404 for a moment (seen live); a lasting one is an error.
        unseen=unseen+1 if response.status_code==404 else 0
        if 0<unseen<=12:time.sleep(wait);continue
        if response.status_code==204:return {'rid':rid,'status':'transcribed','sttResults':[]}
        if response.status_code==200:
            job=response.json()
            if job.get('status')=='transcribed':return job
            if job.get('status') in ('input_error','transcript_error','file_error'):
                raise RuntimeError(f'Daglo {job["status"]} for rid {rid}')
        elif response.status_code not in (429,500,502,503):raise RuntimeError(f'Daglo read HTTP {response.status_code} for rid {rid}')
        time.sleep(wait)
    raise RuntimeError(f'Daglo rid {rid} not finished after {limit}s; run again to resume')


def daglo(out,cap,dry_run=False):
    clips=all_clips(out)
    minutes,cost,rounded=daglo_cost(clips)
    print(f'{len(clips)} clips, {minutes:.2f} audio minutes: {cost:.0f} KRW with VAT '
          f'({rounded:.0f} KRW if each request is rounded up to a minute); cap {cap:.0f} KRW')
    if dry_run:return
    token=os.getenv('DAGLO_API_KEY')
    if not token:raise SystemExit('DAGLO_API_KEY is not set for this process')
    if rounded>cap:raise SystemExit('[cap] the run would exceed the cap; nothing sent')
    import httpx
    work=out/'daglo';work.mkdir(exist_ok=True)
    state_path=work/'state.json'
    state=json.loads(state_path.read_text()) if state_path.is_file() else {}
    def save():state_path.write_text(json.dumps(state,indent=1))
    with httpx.Client(headers={'Authorization':'Bearer '+token},timeout=httpx.Timeout(900,connect=10)) as client:
        for clip in clips:
            name=clip['clip'];target=work/(name+'.json')
            if target.is_file():continue
            entry=state.get(name,{})
            if entry and not entry.get('rid'):
                print(f'[skip] {name}: an earlier request has an unknown outcome and counts as billed; not sent again');continue
            if not entry:
                # Counted before sending, so a failed or unknown request stays counted.
                state[name]={'krw':math.ceil(clip['seconds']/60)*DAGLO_KRW_PER_MINUTE*VAT};save()
            def record(rid,name=name):state[name]['rid']=rid;save()
            job=daglo_transcribe(client,out/(name+'.wav'),DAGLO_LANGUAGE[clip['language']],state[name].get('rid'),record)
            target.write_text(json.dumps(job,ensure_ascii=False),encoding='utf-8')
            print(f'[ok] {name}',flush=True)
    print(f'counted as billed: {sum(e["krw"] for e in state.values()):.0f} KRW with VAT. '
          'The API has no delete endpoint; uploads and results stay at Daglo.')


# Scoring ----------------------------------------------------------------------------------------

def normalise(text):
    text=unicodedata.normalize('NFC',text).lower()
    return re.sub(r"[^\w\s']",' ',text).split()


def streams(items):
    """{speaker: words} of [(speaker, text)]. Words without a speaker belong to no stream."""
    result={}
    for speaker,text in items:
        if speaker is not None:result.setdefault(speaker,[]).extend(normalise(text))
    return result


def cpwer(reference,hypothesis,characters=False):
    """(errors over the best speaker pairing in %, reference words or characters).

    reference/hypothesis: [(speaker, text)] in time order. A word without a speaker is paired with
    nobody, so the reference word it stood for counts as missing.
    """
    import numpy as np
    from rapidfuzz.distance import Levenshtein
    from scipy.optimize import linear_sum_assignment
    def units(items):return [''.join(v) if characters else v for v in streams(items).values()]
    ref,hyp=units(reference),units(hypothesis)
    empty='' if characters else []
    size=max(len(ref),len(hyp))
    cost=np.zeros((size,size))
    for i in range(size):
        for j in range(size):
            cost[i,j]=Levenshtein.distance(ref[i] if i<len(ref) else empty,hyp[j] if j<len(hyp) else empty)
    rows,columns=linear_sum_assignment(cost)
    length=sum(len(r) for r in ref)
    return 100*cost[rows,columns].sum()/length,length


def cer(reference,hypothesis):
    """Character errors with spacing ignored."""
    from rapidfuzz.distance import Levenshtein
    ref=''.join(w for text in reference for w in normalise(text));hyp=''.join(w for text in hypothesis for w in normalise(text))
    return 100*Levenshtein.distance(ref,hyp)/max(1,len(ref))


def wer(reference,hypothesis):
    from rapidfuzz.distance import Levenshtein
    ref=[w for text in reference for w in normalise(text)];hyp=[w for text in hypothesis for w in normalise(text)]
    return 100*Levenshtein.distance(ref,hyp)/max(1,len(ref))


def speaker_pairs(words,turns):
    """([(reference speaker, given speaker)] of words with exactly one reference speaker at their
    midpoint, how many of those were given none)."""
    pairs=[]
    for word in words:
        middle=(word['start']+word['end'])/2
        active={t['speaker'] for t in turns if t['start']<=middle<t['end']}
        if len(active)==1:pairs.append((active.pop(),word['speaker']))
    return pairs,sum(h is None for _,h in pairs)


def word_speaker_error(words,turns):
    """(share of those words given the wrong speaker or none, words counted, words given none)."""
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    pairs,unlabelled=speaker_pairs(words,turns)
    named=[(r,str(h)) for r,h in pairs if h is not None]
    refs=sorted({r for r,_ in named});hyps=sorted({h for _,h in named})
    table=np.zeros((len(refs),len(hyps)))
    for r,h in named:table[refs.index(r),hyps.index(h)]+=1
    rows,columns=linear_sum_assignment(table,maximize=True)
    return 100*(1-table[rows,columns].sum()/max(1,len(pairs))),len(pairs),unlabelled


def der(truth,turns,seconds,collar):
    from pyannote.core import Annotation,Segment,Timeline
    from pyannote.metrics.diarization import DiarizationErrorRate
    def annotation(items):
        result=Annotation()
        for index,turn in enumerate(items):
            if turn['end']>turn['start']:result[Segment(turn['start'],turn['end']),index]=str(turn['speaker'])
        return result
    # pyannote's collar is the whole width around a boundary: twice the per-side value.
    parts=DiarizationErrorRate(collar=2*collar,skip_overlap=False)(
        annotation(truth),annotation(turns),uem=Timeline([Segment(0,seconds)]),detailed=True)
    total=parts['total']
    return {'der':100*parts['diarization error rate'],'miss':100*parts['missed detection']/total,
            'false_alarm':100*parts['false alarm']/total,'confusion':100*parts['confusion']/total,
            'reference_seconds':total}


def gemini_words(path):
    from src.core.speech.gemini import _tokens
    tokens,_=_tokens(json.loads(Path(path).read_text(encoding='utf-8'))['steps'])
    if any(t.get('mismatch') for t in tokens):raise SystemExit(f'{path}: the annotations do not spell the text')
    return [{'text':t['text'],'start':t['start_ms']/1000,'end':t['end_ms']/1000,'speaker':t['speaker']} for t in tokens]


def soniox_words(raw):
    """Soniox sends pieces of words with their own spacing: a word ends where the next space begins."""
    words=[];open_=False
    for token in raw['tokens']:
        text=token.get('text') or ''
        if re.match(r'<[A-Za-z_]+>\Z',text) or token.get('translation_status')=='translation':continue
        if not text.strip():open_=False;continue
        speaker=token.get('speaker');speaker=None if speaker in (None,'') else str(speaker)
        start,end=token['start_ms']/1000,token['end_ms']/1000
        if open_ and not text[:1].isspace() and words[-1]['speaker']==speaker:
            words[-1]['text']+=text;words[-1]['end']=max(words[-1]['end'],end)
        else:words.append({'text':text.strip(),'start':start,'end':end,'speaker':speaker})
        open_=not text[-1:].isspace()
    return words


def daglo_words(response):
    def seconds(value):return float(value.get('seconds') or 0)+float(value.get('nanos') or 0)/1e9
    words=[]
    for result in response.get('sttResults') or []:
        for word in result.get('words') or []:
            text=str(word.get('word') or '').strip()
            if not text:continue
            speaker=word.get('speaker')
            words.append({'text':text,'start':seconds(word['startTime']),'end':seconds(word['endTime']),
                          'speaker':None if speaker in (None,'') else str(speaker)})
    return words


def segments(words):
    result=[]
    for word in words:
        if word['speaker'] is None:continue
        if result and result[-1]['speaker']==word['speaker'] and word['start']-result[-1]['end']<=SEGMENT_GAP:
            result[-1]['end']=max(result[-1]['end'],word['end'])
        else:result.append({'start':word['start'],'end':word['end'],'speaker':word['speaker']})
    return result


def recognisers(out,name):
    """{recogniser: (words with its own speakers, words that local turns are joined to)}."""
    found={}
    gemini_a=out/'gemini/A'/(name+'.json')
    if gemini_a.is_file():found['gemini']=(gemini_words(gemini_a),gemini_words(out/'gemini/B'/(name+'.json')))
    for recogniser,parse in (('soniox',soniox_words),('daglo',daglo_words)):
        path=out/recogniser/(name+'.json')
        if path.is_file():
            words=parse(json.loads(path.read_text(encoding='utf-8')));found[recogniser]=(words,words)
    return found


def thirds(words,turns,seconds):
    """Word speaker error and speakers heard in the first and the last third, under one mapping for
    the whole recording, so that a speaker who is renamed halfway through shows up."""
    mapping=speaker_mapping(speaker_pairs(words,turns)[0])
    result={}
    for label,low,high in (('first',0,seconds/3),('last',seconds*2/3,seconds+1)):
        part=[w for w in words if low<=(w['start']+w['end'])/2<high]
        pairs,_=speaker_pairs(part,turns)
        right=sum(h is not None and mapping.get(str(h))==r for r,h in pairs)
        result[label]={'word_speaker_error':100*(1-right/max(1,len(pairs))),'counted':len(pairs),
                       'speakers':len({w['speaker'] for w in part if w['speaker'] is not None})}
    return result


def speaker_mapping(pairs):
    """{given speaker: reference speaker}, one to one, keeping the most words right."""
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    named=[(r,str(h)) for r,h in pairs if h is not None]
    refs=sorted({r for r,_ in named});hyps=sorted({h for _,h in named})
    table=np.zeros((len(refs),len(hyps)))
    for r,h in named:table[refs.index(r),hyps.index(h)]+=1
    rows,columns=linear_sum_assignment(table,maximize=True)
    return {hyps[c]:refs[r] for r,c in zip(rows,columns) if table[r,c]}


def forced_turns(folder,clip):
    """The same stretch of an AMI meeting under the forced-alignment reference, or None.

    `only_words` counts short pauses between words as speech; this reference does not.
    """
    path=folder/'AMI/test'/(clip['clip'].split('_')[0]+'.rttm') if folder else None
    if not path or not path.is_file():return None
    low,high=clip.get('window_seconds') or (0.0,clip['seconds'])
    return [{'start':max(t['start'],low)-low,'end':min(t['end'],high)-low,'speaker':t['speaker']}
            for t in read_rttm(path) if t['end']>low and t['start']<high]


def score(out,merge_path,alt_ref=None):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    spec=importlib.util.spec_from_file_location('local_merge',merge_path)
    merge=importlib.util.module_from_spec(spec);spec.loader.exec_module(merge)
    systems=sorted(p.name for p in (out/'local').iterdir() if p.is_dir())
    results={}
    for clip in all_clips(out):
        name=clip['clip'];truth=read_rttm(out/(name+'.rttm'))
        said=json.loads((out/(name+'.words.json')).read_text(encoding='utf-8'))
        reference=[(u['speaker'],u['text']) for u in said];flat=[u['text'] for u in said]
        local={}
        for system in systems:
            if (out/'local'/system/(name+'.rttm')).is_file():
                local[system]=(read_rttm(out/'local'/system/(name+'.rttm')),read_rttm(out/'local-exclusive'/system/(name+'.rttm')))
        columns={};timelines={};text={}
        for recogniser,(own,base) in recognisers(out,name).items():
            columns[recogniser]=own
            # Control: the same words with the recogniser's own timeline, joined like the local ones.
            columns[recogniser+' segments']=merge.assign_speakers(base,segments(own))
            timelines[recogniser+' segments']=segments(own)
            for system,(_,exclusive) in local.items():columns[f'{recogniser}+{system}']=merge.assign_speakers(base,exclusive)
            for label,words in ([('gemini A',own),('gemini B',base)] if recogniser=='gemini' else [(recogniser,own)]):
                said_back=[w['text'] for w in words]
                gaps=[b['start']-a['end'] for a,b in zip(words,words[1:])]
                text[label]={'wer':wer(flat,said_back),'cer':cer(flat,said_back),'words':len(words),
                             'median_word_seconds':statistics.median(w['end']-w['start'] for w in words),
                             'median_gap_seconds':statistics.median(gaps) if gaps else 0}
        for system,(full,exclusive) in local.items():
            timelines[system]=full;timelines[system+' exclusive']=exclusive
        row={'speakers':clip['speakers'],'long':clip['long'],'language':clip['language'],'seconds':clip['seconds'],
             'text':text,'words':{},'timeline':{}}
        for column,words in columns.items():
            error,counted,unlabelled=word_speaker_error(words,truth)
            hypothesis=[(w['speaker'],w['text']) for w in words]
            rate,length=cpwer(reference,hypothesis)
            entry={'cpwer':rate,'reference_words':length,'word_speaker_error':error,'counted':counted,'unlabelled':unlabelled,
                   'speakers_found':len({w['speaker'] for w in words if w['speaker'] is not None})}
            if clip['language']=='ko':entry['cpcer'],entry['reference_characters']=cpwer(reference,hypothesis,True)
            if clip['long']:entry['thirds']=thirds(words,truth,clip['seconds'])
            row['words'][column]=entry
        for system,turns in timelines.items():
            row['timeline'][system]={'speakers_found':len({t['speaker'] for t in turns}),
                **{f'collar_{c}':der(truth,turns,clip['seconds'],c) for c in (0.0,0.25)}}
        forced=forced_turns(alt_ref,clip)
        row['timeline_forced']={system:{f'collar_{c}':der(forced,turns,clip['seconds'],c) for c in (0.0,0.25)}
                                for system,turns in timelines.items()} if forced else {}
        results[name]=row
    (out/'scores.json').write_text(json.dumps(results,indent=1),encoding='utf-8')
    report(results)


def table(rows,columns,cell):
    print('| clip | '+' | '.join(columns)+' |\n|---|'+'---|'*len(columns))
    for name,row in rows.items():print(f'| {name} ({row["speakers"]}) | '+' | '.join(cell(row,c) for c in columns)+' |')


def difference(rows,metric,first,second):
    """Per-clip `first` minus `second`: mean, 95% t interval and on how many clips first is lower."""
    paired=[r['words'][first][metric]-r['words'][second][metric] for r in rows.values()
            if first in r['words'] and second in r['words']]
    if len(paired)<2:return
    mean=statistics.mean(paired);deviation=statistics.stdev(paired)
    t={2:12.71,3:4.30,4:3.18,5:2.78,6:2.57,7:2.45,8:2.36,9:2.31,10:2.26}.get(len(paired),2.2)
    half=t*deviation/len(paired)**0.5
    print(f'{metric}: {first} minus {second}: mean {mean:+.1f}, 95% CI [{mean-half:+.1f}, {mean+half:+.1f}], '
          f'lower on {sum(p<0 for p in paired)}/{len(paired)}')


def report(results):
    for title,long in (('excerpts',False),('long recordings',True)):
        rows={n:r for n,r in results.items() if r['long']==long}
        if not rows:continue
        columns=list(dict.fromkeys(c for r in rows.values() for c in r['words']))
        value=lambda key:lambda r,c:f'{r["words"][c][key]:.1f}' if c in r['words'] and key in r['words'][c] else '-'
        for metric in ('cpwer','word_speaker_error','cpcer'):
            print(f'\n=== {title}: {metric} (%)');table(rows,columns,value(metric))
        print(f'\n=== {title}: speakers in the words / reference')
        table(rows,columns,lambda r,c:f'{r["words"][c]["speakers_found"]}' if c in r['words'] else '-')
        print(f'\n=== {title}: denominators (reference words; words counted, without speaker)')
        table(rows,columns,lambda r,c:f'{r["words"][c]["reference_words"]}; {r["words"][c]["counted"]}, {r["words"][c]["unlabelled"]}' if c in r['words'] else '-')
        if long:
            print(f'\n=== {title}: word speaker error first third -> last third (speakers heard)')
            table(rows,columns,lambda r,c:'{first[word_speaker_error]:.1f} -> {last[word_speaker_error]:.1f} ({first[speakers]}/{last[speakers]})'.format(**r['words'][c]['thirds']) if c in r['words'] else '-')
        lines=list(dict.fromkeys(s for r in rows.values() for s in r['timeline']))
        for collar in ('collar_0.0','collar_0.25'):
            print(f'\n=== {title}: DER (miss/false alarm/confusion), {collar}')
            table(rows,lines,lambda r,c:'{der:.1f} ({miss:.1f}/{false_alarm:.1f}/{confusion:.1f})'.format(**r['timeline'][c][collar]) if c in r['timeline'] else '-')
        print(f'\n=== {title}: reference speech seconds (DER denominator, collar 0 / 0.25)')
        for n,r in rows.items():
            first=next(iter(r['timeline'].values()));print(n,f'{first["collar_0.0"]["reference_seconds"]:.1f} / {first["collar_0.25"]["reference_seconds"]:.1f}')
        forced={n:r for n,r in rows.items() if r['timeline_forced']}
        for collar in ('collar_0.0','collar_0.25') if forced else ():
            print(f'\n=== {title}: DER against the forced-alignment reference, {collar}')
            table(forced,lines,lambda r,c:'{der:.1f} ({miss:.1f}/{false_alarm:.1f}/{confusion:.1f})'.format(**r['timeline_forced'][c][collar]) if c in r['timeline_forced'] else '-')
        print(f'\n=== {title}: mean DER collar 0 / 0.25, only_words or splice reference, then forced alignment')
        for language in ('en','ko'):
            for line in lines:
                for key in ('timeline','timeline_forced'):
                    have=[r[key][line] for r in rows.values() if r['language']==language and line in r[key]]
                    if have:print(language,line,key,*(f'{statistics.mean(h[c]["der"] for h in have):.1f}' for c in ('collar_0.0','collar_0.25')))
        labels=list(dict.fromkeys(s for r in rows.values() for s in r['text']))
        print(f'\n=== {title}: recognition only, WER / CER (%), words; median word and gap seconds')
        table(rows,labels,lambda r,c:'{wer:.1f} / {cer:.1f}, {words}; {median_word_seconds:.2f} {median_gap_seconds:.2f}'.format(**r['text'][c]) if c in r['text'] else '-')
        print(f'\n=== {title}: means')
        for language in ('en','ko'):
            part={n:r for n,r in rows.items() if r['language']==language}
            if not part:continue
            for column in columns:
                have=[r['words'][column] for r in part.values() if column in r['words']]
                if have:print(language,column,*(f'{statistics.mean(h[m] for h in have):.1f}' for m in ('cpwer','word_speaker_error')))
        print(f'\n=== {title}: paired differences over clips')
        recognised=[c for c in columns if ' ' not in c and '+' not in c]
        for metric in ('cpwer','word_speaker_error'):
            for name in recognised:
                for column in columns:
                    if column.startswith((name+'+',name+' ')):difference(rows,metric,column,name)
            for other in recognised[1:]:difference(rows,metric,other,recognised[0])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('prepare','prepare-long','gemini','soniox','daglo','score'))
    parser.add_argument('out',type=Path)
    parser.add_argument('--bench',type=Path);parser.add_argument('--ami-text',type=Path);parser.add_argument('--zeroth',type=Path)
    parser.add_argument('--alt-ref',type=Path);parser.add_argument('--cap',type=float,help='USD for gemini and soniox, KRW for daglo');parser.add_argument('--dry-run',action='store_true');parser.add_argument('--conditions',nargs='+',choices=('A','B'),default=['A','B'],help='gemini only');parser.add_argument('--merge',type=Path)
    args=parser.parse_args()
    if args.action=='prepare':prepare(args.out,args.bench,args.ami_text,args.zeroth)
    elif args.action=='prepare-long':prepare_long(args.out,args.bench,args.ami_text,args.zeroth)
    elif args.action=='soniox':soniox(args.out,0.40 if args.cap is None else args.cap)
    elif args.action=='daglo':daglo(args.out,3000 if args.cap is None else args.cap,args.dry_run)
    elif args.action=='gemini':gemini(args.out,0.35 if args.cap is None else args.cap,args.conditions)
    else:score(args.out,args.merge,args.alt_ref)


if __name__=='__main__':main()
