"""Billed check of the three Gemini engines with synthetic speech (macOS `say`), under a spend cap.

    GEMINI_API_KEY=... python scripts/gemini_live_check.py --out DIR [--cap 0.9] [--stage file ...]

Every request is counted at list price before it is sent, so failed and unknown outcomes stay
counted. The tally lives in DIR/ledger.json and accumulates across runs. Own settings are written
into DIR; the user's settings, recordings and transcripts are not read. The key is never printed.
"""
import argparse,json,os,subprocess,sys,time,wave
from pathlib import Path

# USD per audio minute, ai.google.dev/gemini-api/docs/pricing on 2026-12-30.
PRICE={'google/gemini-transcribe-1':0.0032,'google/gemini-transcribe-live-1':0.0064,'google/gemini-4-live-translate':0.0368}
ENGLISH=[('Samantha','Good morning. We will review the release schedule today. The first item is the audio pipeline.'),
         ('Daniel','Thanks. I finished the upload path yesterday, and it costs about one hundred dollars a month.'),
         ('Samantha','Great. Can you send the report to the team by Friday?'),
         ('Daniel','Yes, I will send it on Friday afternoon.')]
KOREAN=[('Yuna','안녕하세요. 오늘은 배포 일정을 점검하겠습니다. 첫 번째 안건은 음성 처리 과정입니다.'),
        ('Yuna','업로드 경로는 어제 마무리했습니다. 금요일까지 보고서를 보내 주세요.')]


def synthesize(out,name,lines,minutes=0):
    """A 16 kHz mono wav of the lines, repeated until it is at least `minutes` long."""
    target=out/(name+'.wav')
    if target.is_file():return target
    frames=b''
    for number,(voice,text) in enumerate(lines):
        part=out/f'{name}-{number}.wav'
        subprocess.run(['say','-v',voice,'-o',str(part),'--data-format=LEI16@16000',text],check=True)
        with wave.open(str(part),'rb') as stream:frames+=stream.readframes(stream.getnframes())
        frames+=b'\0'*32000          # one second between turns
        part.unlink()
    wanted=int(minutes*60*32000)
    while len(frames)<wanted:frames+=frames
    if wanted:frames=frames[:wanted]
    with wave.open(str(target),'wb') as stream:
        stream.setnchannels(1);stream.setsampwidth(2);stream.setframerate(16000);stream.writeframes(frames)
    return target


def seconds(path):
    with wave.open(str(path),'rb') as stream:return stream.getnframes()/stream.getframerate()


class Ledger:
    def __init__(self,path,cap):
        self.path=path;self.cap=cap
        self.entries=json.loads(path.read_text()) if path.is_file() else []

    def total(self):return sum(e['usd'] for e in self.entries)

    def charge(self,model,audio_seconds,note):
        usd=audio_seconds/60*PRICE[model]
        if self.total()+usd>self.cap:raise SystemExit(f'[cap] {note} would take the estimate to ${self.total()+usd:.3f} (cap ${self.cap}); not sent')
        self.entries.append({'note':note,'model':model,'minutes':round(audio_seconds/60,3),'usd':round(usd,5)})
        self.path.write_text(json.dumps(self.entries,indent=1))
        print(f'[cost] {note}: {audio_seconds/60:.2f} min, ${usd:.4f}; total ${self.total():.4f}',flush=True)


def shape(value):
    """A server message without audio bytes, for reading what the service really sends."""
    if isinstance(value,dict):return {k:(f'<{len(v)} chars>' if k=='data' and isinstance(v,str) else shape(v)) for k,v in value.items()}
    if isinstance(value,list):return [shape(v) for v in value]
    return value


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--cap',type=float,default=0.9)
    parser.add_argument('--stage',nargs='+',default=['file','live','translate','files'],
                        choices=['file','file-long','live','live-fast','live-pieces','live-long','live-goaway','translate','translate-ko','translate-pieces','files'])
    args=parser.parse_args()
    if not os.getenv('GEMINI_API_KEY'):raise SystemExit('GEMINI_API_KEY is not set for this process')
    args.out.mkdir(parents=True,exist_ok=True)
    settings=args.out/'settings.json'
    settings.write_text(json.dumps({'version':1,'paths':{'data':str(args.out/'data'),'cache':str(args.out/'cache')}}))
    os.environ['OPEN_SCRIBE_SETTINGS']=str(settings)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import httpx
    from src.core.speech import gemini,gemini_live
    from src.core.speech.adapters import policy,single_request

    ledger=Ledger(args.out/'ledger.json',args.cap)
    wire=(args.out/'wire.jsonl').open('a',encoding='utf-8')
    config=type('Config',(),{'TRANSCRIPT_PATH':args.out/'transcripts'})

    original=gemini_live.Session.handle
    def handle(session,raw):
        wire.write(json.dumps({'t':round(time.monotonic(),2),'sent_s':session.position/32000,'message':shape(gemini.redact(json.loads(raw)))},ensure_ascii=False)+'\n');wire.flush()
        return original(session,raw)
    gemini_live.Session.handle=handle

    def run(model,source,options=None,label=''):
        label=label or model.split('/')[1]
        print(f'\n=== {label}: {source.name}, {seconds(source):.1f}s',flush=True)
        billed=seconds(source)
        if model==gemini_live.TRANSLATE_MODEL:     # plus the silence that follows every part
            billed+=gemini_live.TRAILING_SECONDS*(int(billed//gemini_live.PIECE_SECONDS[model])+1)
        ledger.charge(model,billed,label)
        started=time.monotonic()
        try:
            options=options or {}
            if model==gemini.FILE_MODEL:options={**options,'provider_options':{'gemini':{'builtin_diarization':True}}}
            result=single_request(config,source,model,options,'gemini',policy(model,options)[2],True,True)
        except Exception as error:
            print(f'[fail] {type(error).__name__}: {error}',flush=True);return None
        print(f'[ok] {time.monotonic()-started:.0f}s elapsed; issues {result.asr_issues}; cache {result.asr_cache}',flush=True)
        raw=json.loads((Path(result.asr_cache)/'0.json').read_text(encoding='utf-8'))
        (args.out/f'{label}.json').write_text(json.dumps(raw,ensure_ascii=False,indent=1),encoding='utf-8')
        return raw

    def options(**gemini_options):return {'provider_options':{'gemini':gemini_options}} if gemini_options else {}

    two=synthesize(args.out,'english-two-voices',ENGLISH)
    for stage in args.stage:
        if stage=='file':
            raw=run('google/gemini-transcribe-1',two)
            if raw:
                headers={'x-goog-api-key':os.environ['GEMINI_API_KEY'],'Api-Revision':gemini.API_REVISION}
                status=httpx.get(f'{gemini.BASE_URL}/interactions/{raw["id"]}',headers=headers,timeout=30).status_code
                print('interaction after delete: HTTP',status)
        elif stage=='file-long':
            source=synthesize(args.out,'korean-16min',KOREAN,16)
            ledger.charge('google/gemini-transcribe-1',seconds(source),'file-long (no speakers)')
            result=single_request(config,source,'google/gemini-transcribe-1',{'language':'ko'},'gemini',False,True,True)
            print('[ok] long file; issues',result.asr_issues,'lines',len(result.splitlines()))
        elif stage=='live':
            run('google/gemini-transcribe-live-1',two)
        elif stage=='live-fast':
            run('google/gemini-transcribe-live-1',two,options(send_speed=4),label='live-4x')
        elif stage=='live-pieces':
            gemini_live.PIECE_SECONDS['google/gemini-transcribe-live-1']=15;gemini_live.CUT_SEARCH_SECONDS=8
            run('google/gemini-transcribe-live-1',two,label='live-pieces')
        elif stage=='live-long':
            gemini_live.PIECE_SECONDS['google/gemini-transcribe-live-1']=5*60;gemini_live.CUT_SEARCH_SECONDS=20
            run('google/gemini-transcribe-live-1',synthesize(args.out,'english-11min',ENGLISH,11),label='live-long')
        elif stage=='live-goaway':   # one connection past its 10 minute limit, to see goAway handled
            gemini_live.PIECE_SECONDS['google/gemini-transcribe-live-1']=60*60
            run('google/gemini-transcribe-live-1',synthesize(args.out,'english-11min',ENGLISH,11),label='live-goaway')
        elif stage=='translate':
            run('google/gemini-4-live-translate',two,{'translation_target':'ko',**options(save_translated_audio=True)})
        elif stage=='translate-ko':
            run('google/gemini-4-live-translate',synthesize(args.out,'korean',KOREAN),{'translation_target':'en'},label='translate-ko-en')
        elif stage=='translate-pieces':
            gemini_live.PIECE_SECONDS['google/gemini-4-live-translate']=60;gemini_live.CUT_SEARCH_SECONDS=20
            run('google/gemini-4-live-translate',synthesize(args.out,'english-150s',ENGLISH,2.5),{'translation_target':'ko'},label='translate-pieces')
        elif stage=='files':
            response=httpx.get(gemini.BASE_URL+'/files?pageSize=100',headers={'x-goog-api-key':os.environ['GEMINI_API_KEY']},timeout=30)
            files=response.json().get('files',[]) if response.status_code==200 else None
            if files is None:print('[fail] file list HTTP',response.status_code)
            else:
                ours=[f['name'] for f in files if f['name'].startswith('files/scribe-')]
                print(f'\nfiles listing: {len(files)} in the project, {len(ours)} uploaded by open-scribe {ours}')
    print(f'\nestimated spend at list price: ${ledger.total():.4f}')
    for entry in ledger.entries:print(f"  {entry['note']:28} {entry['minutes']:7.2f} min  ${entry['usd']:.4f}")


if __name__=='__main__':main()
