"""Offline replay of cached ASR responses. Never submits inference or publication."""
import argparse,json,sqlite3,subprocess,shlex
from pathlib import Path
from src.core.config.settings import Config
from src.core.speech.checkpoint import file_sha,write_json
from src.core.speech.adapters import assemble,adapter_for
from src.core.speech.labels import save_context,digest
from src.core.presentation.files import sanitize_filename,copy_to_downloads

def recorded_cache(transcript):
    """The cache the job's transcript came from; one file can have several (options, translation)."""
    if not transcript:return None
    path=Path(transcript)
    try:recorded=json.loads(path.with_name(path.stem+'_asr_status.json').read_text(encoding='utf-8'))['cache_path']
    except (OSError,ValueError,KeyError):return None
    return Path(recorded) if recorded and Path(recorded).is_dir() else None


def main(argv):
    parser=argparse.ArgumentParser(prog='scr repair');parser.add_argument('job',type=int);parser.add_argument('--cache',type=Path)
    args=parser.parse_args(argv)
    with sqlite3.connect(Config.DB_PATH.as_uri()+'?mode=ro',uri=True) as c:
        c.row_factory=sqlite3.Row;row=c.execute('SELECT * FROM transcription_jobs WHERE id=?',(args.job,)).fetchone()
    if row is None:raise ValueError('Unknown job')
    row=dict(row);source=Path(row['url'])
    if not source.is_file():raise ValueError('Local source file required to verify cache identity')
    for line in subprocess.check_output(['ps','-axo','command'],text=True).splitlines():
        try:parts=shlex.split(line)
        except ValueError:continue
        if str(source) in parts and any(p.endswith('/main.py') for p in parts):raise ValueError('Transcription process still running; repair deferred')
    sha=file_sha(source);candidates=[]
    cache=args.cache or recorded_cache(row['transcript_path'])
    for p in ([cache] if cache else (Config.TRANSCRIPT_PATH/'.asr-cache').glob('*')):
        try:meta=json.loads((p/'source.json').read_text())
        except (OSError,ValueError):continue
        if meta['source_sha256']==sha and meta['contract']['model']==row['engine']:candidates.append((p,meta))
    if len(candidates)!=1:raise ValueError('Select exactly one matching cache with --cache')
    cache,meta=candidates[0];raws=[(int(p.stem),json.loads(p.read_text())) for p in cache.glob('*.json') if p.stem.isdigit()];raws.sort()
    if not raws:raise ValueError('No cached ASR responses')
    status=json.loads((cache/'status.json').read_text()) if (cache/'status.json').exists() else {}
    expected=status.get('total_chunks',len(raws))
    if [n for n,_ in raws]!=list(range(expected)):raise ValueError('Incomplete cache; no inference started')
    contract=meta['contract'];adapter=adapter_for(contract['provider'])
    # Gemini, Daglo: speakers only where the run had them, from the service or from the saved local diarization.
    speakers=True
    if contract['provider'] in ('gemini','local','daglo','soniox'):
        from src.core.speech.gemini import replayed
        raws,speakers=replayed(contract,raws,cache)
    text=assemble(raws,row['engine'],adapter,True,speakers,contract.get('chunk_seconds',30))
    # What the adapter found wrong with a response is still wrong when it is replayed.
    for _,raw in raws:text.asr_issues+=getattr(adapter,'issues',lambda raw:[])(raw)
    base=Config.TRANSCRIPT_PATH/f'{sanitize_filename(row["title"])}_job{args.job}_diarized';target=Path(str(base)+'.txt')
    target.parent.mkdir(parents=True,exist_ok=True);target.write_text(str(text),encoding='utf-8');save_context(str(base)+'_diarization.json',text)
    record={'text_sha256':digest(text),'issues':text.asr_issues,'cache_path':str(cache),'summary_regenerated':False}
    previous={}
    if row['transcript_path']:
        saved=Path(row['transcript_path'])
        try:previous=json.loads(saved.with_name(saved.stem+'_asr_status.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):pass
    language=previous.get('language') or (contract.get('options',{}).get('language') or '').lower()
    if language:record['language']=language
    if contract['provider'] in ('gemini','local','daglo','soniox'):
        from src.core.speech.gemini import OVER_LIMIT_NOTE,RUN,stored,fallback_note,note_text
        run=stored(cache,RUN)
        if run:
            # Missing speakers are done again by the next ordinary run.
            missing=any(issue['code']=='diarization_missing' for issue in text.asr_issues)
            record['speakers']='pending' if missing else run['setting']
            if run['made']=='over_limit':record['notes']=[OVER_LIMIT_NOTE]
            if run['made']=='fallback':
                record['speakers']='fallback';record['notes']=[fallback_note(contract['provider'],run.get('reason'))]
                print('[WARN] '+note_text(record['notes'][0]))
    # Without it a later --translate-to would think this transcript has no translation.
    target_language=contract.get('options',{}).get('translation_target')
    if target_language:record['translation_target']=target_language
    write_json(str(base)+'_asr_status.json',record)
    overall='partial' if text.asr_issues or not row['summary_completed'] else 'completed'
    with sqlite3.connect(Config.DB_PATH) as c:
        updated=c.execute('UPDATE transcription_jobs SET transcript_path=?,status=? WHERE id=? AND status=? AND transcript_path IS ?',(str(target),overall,args.job,row['status'],row['transcript_path']))
        if updated.rowcount!=1:raise ValueError('Job changed; repair output retained but job not modified')
    if Config.COPY_TO_DOWNLOADS:copy_to_downloads(target,Config.DOWNLOADS_PATH)
    print(f'{target}에 있는 화자 정보를 갱신했습니다. 요약·Notion은 재호출하지 않았습니다.')
    return 0
