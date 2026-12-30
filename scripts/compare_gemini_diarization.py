"""gemini-transcribe-1's diarization against local diarizers on fixed public excerpts.

    python scripts/compare_gemini_diarization.py prepare OUT --bench DIR --ami-text FILE --zeroth PARQUET
    GEMINI_API_KEY=... python scripts/compare_gemini_diarization.py gemini OUT --cap 0.35   # billed
    python scripts/compare_gemini_diarization.py score OUT --merge PATH/local/merge.py

`prepare` writes OUT/{clip}.wav/.rttm/.uem/.words.json and manifest.json before anything is
recognised. Local systems put their full (overlapping) turns in OUT/local/<system>/<clip>.rttm and the one-speaker view that
words are joined to in OUT/local-exclusive/<system>/<clip>.rttm. `prepare` needs
pyarrow and numpy, `score` needs pyannote.metrics, rapidfuzz, scipy and numpy; no audio or
result belongs in the repository.
"""
import argparse,hashlib,importlib.util,json,os,random,re,statistics,subprocess,sys,time,unicodedata,wave
from pathlib import Path

MODEL='google/gemini-transcribe-1'
PRICE_PER_MINUTE=0.0032        # USD, ai.google.dev/gemini-api/docs/pricing on 2026-12-30
# Fixed before any result was seen. AMI: the test meetings (the dev ones tuned the local settings),
# minutes 5 to 12. Korean: the start of each composite, ended at a turn boundary.
AMI_MEETINGS=('ES2004a','IS1009c','TS3003d','EN2002a')
AMI_WINDOW=(300.0,720.0)
# name: (speakers, minutes used to generate the composite, seconds kept)
KOREAN={'ko2':(2,4,240),'ko4':(4,10,360),'ko8':(8,12,480)}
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


# Requests (billed) ------------------------------------------------------------------------------

def gemini(out,cap):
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
        for condition,diarize in (('A',True),('B',False)):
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


def segments(words):
    result=[]
    for word in words:
        if result and result[-1]['speaker']==word['speaker'] and word['start']-result[-1]['end']<=SEGMENT_GAP:
            result[-1]['end']=max(result[-1]['end'],word['end'])
        else:result.append({'start':word['start'],'end':word['end'],'speaker':word['speaker']})
    return result


def score(out,merge_path):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    spec=importlib.util.spec_from_file_location('local_merge',merge_path)
    merge=importlib.util.module_from_spec(spec);spec.loader.exec_module(merge)
    systems=sorted(p.name for p in (out/'local').iterdir() if p.is_dir())
    results={}
    for clip in json.loads((out/'manifest.json').read_text())['clips']:
        name=clip['clip'];truth=read_rttm(out/(name+'.rttm'))
        said=json.loads((out/(name+'.words.json')).read_text(encoding='utf-8'))
        reference=[(u['speaker'],u['text']) for u in said]
        a=gemini_words(out/'gemini/A'/(name+'.json'));b=gemini_words(out/'gemini/B'/(name+'.json'))
        joined={'gemini':a};timelines={'gemini segments':segments(a)}
        # Control: the text of B with Gemini's own timeline, joined by the same rule as the local ones.
        joined['gemini segments']=merge.assign_speakers(b,segments(a))
        for system in systems:
            # Words are joined to the one-speaker view, as the local engine does; DER is shown for both views.
            exclusive=read_rttm(out/'local-exclusive'/system/(name+'.rttm'))
            timelines[system]=read_rttm(out/'local'/system/(name+'.rttm'))
            timelines[system+' exclusive']=exclusive
            joined[system]=merge.assign_speakers(b,exclusive)
        row={'speakers':clip['speakers'],'text':{
                'wer_A':wer([u['text'] for u in said],[w['text'] for w in a]),
                'wer_B':wer([u['text'] for u in said],[w['text'] for w in b]),
                'A_vs_B':wer([w['text'] for w in b],[w['text'] for w in a]),
                'words_A':len(a),'words_B':len(b)},'words':{},'timeline':{}}
        for system,words in joined.items():
            error,counted,unlabelled=word_speaker_error(words,truth)
            hypothesis=[(w['speaker'],w['text']) for w in words]
            rate,length=cpwer(reference,hypothesis)
            row['words'][system]={'cpwer':rate,'reference_words':length,'word_speaker_error':error,'counted':counted,
                                  'unlabelled':unlabelled,
                                  'speakers_found':len({w['speaker'] for w in words if w['speaker'] is not None})}
            if clip['language']=='ko':
                row['words'][system]['cpcer'],row['words'][system]['reference_characters']=cpwer(reference,hypothesis,True)
        for system,turns in timelines.items():
            row['timeline'][system]={'speakers_found':len({t['speaker'] for t in turns}),
                **{f'collar_{c}':der(truth,turns,clip['seconds'],c) for c in (0.0,0.25)}}
        results[name]=row
    (out/'scores.json').write_text(json.dumps(results,indent=1),encoding='utf-8')
    report(results,systems)


def report(results,systems):
    names=['gemini','gemini segments',*systems]
    for metric in ('word_speaker_error','cpwer'):
        print(f'\n{metric} (%)\n| clip | ref spk | '+' | '.join(names)+' |')
        print('|---|---|'+'---|'*len(names))
        for clip,row in results.items():
            print(f'| {clip} | {row["speakers"]} | '+' | '.join(
                f'{row["words"][s][metric]:.1f}' if s in row['words'] else '-' for s in names)+' |')
        for system in systems:
            paired=[row['words'][system][metric]-row['words']['gemini'][metric] for row in results.values() if system in row['words']]
            if len(paired)<2:continue
            mean=statistics.mean(paired);deviation=statistics.stdev(paired)
            # Two-sided 95% Student t for n-1 degrees of freedom.
            t={2:12.71,3:4.30,4:3.18,5:2.78,6:2.57,7:2.45,8:2.36}.get(len(paired),2.2)
            half=t*deviation/len(paired)**0.5
            print(f'{system} minus gemini: mean {mean:+.1f}, sd {deviation:.1f}, 95% CI [{mean-half:+.1f}, {mean+half:+.1f}], '
                  f'gemini lower on {sum(p>0 for p in paired)}/{len(paired)} clips')
    print('\ndenominators\n| clip | reference words (cpWER) | words counted for word error, without a speaker | reference speech s (DER, collar 0 / 0.25) |')
    for clip,row in results.items():
        timeline=next(iter(row['timeline'].values()))
        print(f'| {clip} | {row["words"]["gemini"]["reference_words"]} | '
              +', '.join(f'{s} {v["counted"]}, {v["unlabelled"]}' for s,v in row['words'].items())
              +f' | {timeline["collar_0.0"]["reference_seconds"]:.1f} / {timeline["collar_0.25"]["reference_seconds"]:.1f} |')
    print('\nDER (%) miss/false alarm/confusion, speakers found')
    for clip,row in results.items():
        for system,value in row['timeline'].items():
            print(f'| {clip} | {system} | '+' | '.join(
                f'{v["der"]:.1f} ({v["miss"]:.1f}/{v["false_alarm"]:.1f}/{v["confusion"]:.1f})'
                for v in (value['collar_0.0'],value['collar_0.25']))+f' | {value["speakers_found"]}/{row["speakers"]} |')
    print('\ntext\n| clip | WER A | WER B | A against B | words A/B | speakers found in words |')
    for clip,row in results.items():
        t=row['text']
        print(f'| {clip} | {t["wer_A"]:.1f} | {t["wer_B"]:.1f} | {t["A_vs_B"]:.1f} | {t["words_A"]}/{t["words_B"]} | '
              +', '.join(f'{s} {v["speakers_found"]}' for s,v in row['words'].items())+' |')
    print('\nmean over clips: word speaker error, cpWER, DER collar 0 and 0.25')
    for language in ('en','ko'):
        rows=[r for n,r in results.items() if n.startswith('ko')==(language=='ko')]
        for s in names:
            print(language,s,*(f'{statistics.mean(r["words"][s][m] for r in rows):.1f}' for m in ('word_speaker_error','cpwer')))
        for s in rows[0]['timeline']:
            print(language,'DER',s,*(f'{statistics.mean(r["timeline"][s][c]["der"] for r in rows):.1f}' for c in ('collar_0.0','collar_0.25')))
    for clip,row in results.items():
        if 'cpcer' in row['words']['gemini']:
            print(clip,'cpCER',{s:round(v['cpcer'],1) for s,v in row['words'].items()},
                  'counted words',row['words']['gemini']['counted'])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('prepare','gemini','score'))
    parser.add_argument('out',type=Path)
    parser.add_argument('--bench',type=Path);parser.add_argument('--ami-text',type=Path);parser.add_argument('--zeroth',type=Path)
    parser.add_argument('--cap',type=float,default=0.35);parser.add_argument('--merge',type=Path)
    args=parser.parse_args()
    if args.action=='prepare':prepare(args.out,args.bench,args.ami_text,args.zeroth)
    elif args.action=='gemini':gemini(args.out,args.cap)
    else:score(args.out,args.merge)


if __name__=='__main__':main()
