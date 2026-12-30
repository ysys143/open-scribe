#!/usr/bin/env python3
"""Score recognisers and local diarizers on one long meeting whose reference is edited captions.

    python3 scripts/compare_meeting.py reference DIR
    python3 scripts/compare_meeting.py score DIR --merge PATH/local/merge.py

DIR holds what was fetched for the meeting and stays outside the repository:
  captions.json  {"smiList": [{"cc", "start", "end"}]}      no speakers
  minutes.json   [{"name", "subs": [sentence]}]             the official minutes, speakers named
  movie.json     the segment list: clock time, length and participants of each agenda segment
reference writes DIR/reference.json: caption words with a time, and a speaker where the minutes give one
beyond doubt. It also fixes the sub-window, before any recogniser result is read.

score reads DIR/api/{soniox,daglo}/*.json, DIR/api/gemini/B/*.json and DIR/local/<name>.json (as
scripts/run_local_models.py writes them), whichever exist, and writes DIR/scores.json.
Needs rapidfuzz, scipy and numpy.
"""
import argparse,importlib.util,json,random,sys
from collections import Counter
from pathlib import Path

COMMON=Path(__file__).with_name('compare_gemini_diarization.py')
spec=importlib.util.spec_from_file_location('compare_common',COMMON)
common=importlib.util.module_from_spec(spec);spec.loader.exec_module(common)

ANCHOR=4               # characters: a shorter run that captions and minutes share proves nothing
CAPTION_SHARE=0.6      # of a caption's characters must be anchored before any of its words is attributed
WORD_SHARE=0.5         # of a word's characters, all anchored to one speaker
MAX_SPEAKERS=8
MIN_WINDOW=30*60
DIARIZERS=('nemotron-3','community-1')
RECOGNISERS=('cohere-transcribe-2','cohere-transcribe-2-nano','apple-speech','tinyasr','whisper-large-v3-turbo')


def characters(words):
    """(their normalised characters in one string, the word each character belongs to)."""
    parts=[''.join(common.normalise(w['text'])) for w in words]
    return ''.join(parts),[index for index,part in enumerate(parts) for _ in part]


def attribute(captions,turns):
    """Caption words with interpolated times and the minutes' speaker, or None where it is not certain.

    captions: [{'cc','start','end'}]; turns: [(speaker, text)] in the order spoken.
    """
    from rapidfuzz.distance import Levenshtein
    words=[]
    for number,caption in enumerate(captions):
        pieces=caption['cc'].split()
        total=sum(len(p) for p in pieces) or 1;done=0
        for piece in pieces:
            start=caption['start']+(caption['end']-caption['start'])*done/total;done+=len(piece)
            words.append({'text':piece,'start':round(start,3),'caption':number,
                          'end':round(caption['start']+(caption['end']-caption['start'])*done/total,3)})
    said,owner=characters(words)
    written,speaker=characters([{'text':text} for _,text in turns])
    anchored=[None]*len(said)
    for op in Levenshtein.opcodes(said,written):
        if op.tag=='equal' and op.src_end-op.src_start>=ANCHOR:
            for offset in range(op.src_end-op.src_start):
                anchored[op.src_start+offset]=turns[speaker[op.dest_start+offset]][0]
    of_word=[[] for _ in words];of_caption=Counter();hit=Counter()
    for position,name in enumerate(anchored):
        of_word[owner[position]].append(name)
        number=words[owner[position]]['caption'];of_caption[number]+=1;hit[number]+=name is not None
    for word,names in zip(words,of_word):
        found=[n for n in names if n is not None];number=word['caption']
        sure=(found and len(set(found))==1 and len(found)>=WORD_SHARE*len(names)
              and hit[number]>=CAPTION_SHARE*of_caption[number])
        word['speaker']=found[0] if sure else None
    return words


def longest_window(words,limit=MAX_SPEAKERS,minimum=MIN_WINDOW):
    """The longest run of whole captions with at most `limit` attributed speakers; the earliest of
    equals. None if it is shorter than `minimum` seconds."""
    captions={}
    for word in words:
        entry=captions.setdefault(word['caption'],{'start':word['start'],'end':word['end'],'speakers':set()})
        entry['end']=word['end']
        if word['speaker'] is not None:entry['speakers'].add(word['speaker'])
    rows=[captions[key] for key in sorted(captions)]
    best=None;first=0;present=Counter()
    for last,row in enumerate(rows):
        present.update(row['speakers'])
        while len(present)>limit:
            present.subtract(rows[first]['speakers']);present=+present;first+=1
        if first<=last:
            length=row['end']-rows[first]['start']
            if not best or length>best['end']-best['start']:
                best={'start':rows[first]['start'],'end':row['end'],'speakers':len(present)}
    return best if best and best['end']-best['start']>=minimum else None


def segment_list(movie,names):
    """[(start second, end second, speakers named in the title)] on the recording's clock."""
    def clock(text):
        h,m,s=map(int,text.split(':'));return h*3600+m*60+s
    zero=clock(movie['movieList'][0]['realTime'])
    result=[]
    for part in movie['movieList'][0]['subList']:
        start=clock(part['realTime'])-zero
        result.append((start,start+clock(part['playTime']),{n for n in names if n in part['movieTitle']},
                       part['movieTitle']))
    return result


def reference(folder):
    captions=json.loads((folder/'captions.json').read_text(encoding='utf-8'))['smiList']
    rows=json.loads((folder/'minutes.json').read_text(encoding='utf-8'))
    turns=[(r['name'],' '.join(r['subs'])) for r in rows if r.get('name')]
    words=attribute(captions,turns)
    names={name for name,_ in turns}
    segments=segment_list(json.loads((folder/'movie.json').read_text(encoding='utf-8')),names)
    chair=turns[0][0]
    def present(word,slack=15):
        middle=(word['start']+word['end'])/2
        return set().union(*(s[2] for s in segments if s[0]-slack<=middle<s[1]+slack))
    sure=[w for w in words if w['speaker'] is not None]
    agree=sum(w['speaker']==chair or w['speaker'] in present(w) for w in sure)
    chosen=longest_window(words)
    data={'rule':f'longest run of whole captions with at most {MAX_SPEAKERS} attributed speakers, at least '
                 f'{MIN_WINDOW//60} minutes, earliest of equals','window':chosen,'words':words,
          'summary':{'captions':len(captions),'words':len(words),'attributed':len(sure),
                     'attributed_share':len(sure)/len(words),
                     'attributed_character_share':sum(len(w['text']) for w in sure)/sum(len(w['text']) for w in words),
                     'speakers':len({w['speaker'] for w in sure}),'speakers_in_minutes':len(names),
                     'in_segment_or_chair':agree/len(sure),
                     'chair_share':sum(w['speaker']==chair for w in sure)/len(sure)}}
    (folder/'reference.json').write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(data['summary'],indent=1));print('window',chosen)
    # Thirty captions to read against the segment list; printed here, never written into the repository.
    whole=sorted({w['caption'] for w in sure})
    for number in sorted(random.Random(30).sample(whole,min(30,len(whole)))):
        part=[w for w in words if w['caption']==number]
        second=part[0]['start']
        titles=[s[3] for s in segments if s[0]-15<=second<s[1]+15]
        print(f'{second:7.0f}s {"/".join(sorted({w["speaker"] or "?" for w in part}))} | '
              f'{captions[number]["cc"]} | {" // ".join(titles)}')


# Scoring ----------------------------------------------------------------------------------------

def align(reference_words,words):
    """(for each reference word the hypothesis word that wrote most of it correctly, or None;
    for each hypothesis word the reference word it stands at)."""
    from rapidfuzz.distance import Levenshtein
    ref,ref_owner=characters(reference_words);hyp,hyp_owner=characters(words)
    votes=[Counter() for _ in reference_words];stands=[None]*len(words)
    for op in Levenshtein.opcodes(ref,hyp):
        if op.tag not in ('equal','replace'):continue
        for offset in range(op.src_end-op.src_start):
            r,h=ref_owner[op.src_start+offset],hyp_owner[op.dest_start+offset]
            if stands[h] is None:stands[h]=r
            if op.tag=='equal':votes[r][h]+=1
    before=0
    for index,at in enumerate(stands):          # an inserted word goes where the word before it went
        if at is None:stands[index]=before
        else:before=at
    return [v.most_common(1)[0][0] if v else None for v in votes],stands


def within(reference_words,intervals):
    """Indices of the words whose middle falls in one of the [(start, end)] intervals."""
    return {i for i,w in enumerate(reference_words) if any(a<=(w['start']+w['end'])/2<b for a,b in intervals)}


def spoken(words,by_speaker=False):
    """[(speaker, text)] of the units in `words`, with a unit marked `glued` written onto the one before
    it: some engines send syllables or halves of a word, which are not words of their own."""
    result=[]
    for word in words:
        speaker=word.get('speaker')
        if result and word.get('glued') and (not by_speaker or result[-1][0]==speaker):
            result[-1]=(result[-1][0],result[-1][1]+word['text'])
        else:result.append((speaker,word['text']))
    return result


def mark_glued(units):
    """Units that carry their own spacing: one that starts without it continues the unit before."""
    return [{**unit,'glued':index>0 and not unit['text'][:1].isspace()} for index,unit in enumerate(units)]


def score_part(reference_words,words,matched,stands,chosen,mapping=None,missed=frozenset()):
    """The numbers for the reference words whose index is in `chosen` (a set). A word in `missed` was
    never transcribed: it counts as a speaker error, not as a word left out of the count."""
    part=[reference_words[i] for i in sorted(chosen)]
    heard=[(i,w) for i,w in enumerate(words) if stands[i] in chosen]
    said=[text for _,text in spoken([w for _,w in heard])];truth=[w['text'] for w in part]
    result={'wer':common.wer(truth,said),'cer':common.cer(truth,said),'reference_words':len(part),'words':len(heard)}
    if not any(w.get('speaker') is not None for w in words):return result
    pairs=[(reference_words[i]['speaker'],None if i in missed else words[matched[i]].get('speaker'))
           for i in sorted(chosen)
           if reference_words[i]['speaker'] is not None and (i in missed or matched[i] is not None)]
    mapping=mapping if mapping is not None else common.speaker_mapping(pairs)
    right=sum(h is not None and mapping.get(str(h))==r for r,h in pairs)
    attributed=sum(reference_words[i]['speaker'] is not None for i in chosen)
    streams=[(w['speaker'],w['text']) for w in part if w['speaker'] is not None]
    hypothesis=spoken([w for i,w in heard if reference_words[stands[i]]['speaker'] is not None],True)
    result.update(word_speaker_error=100*(1-right/max(1,len(pairs))),counted=len(pairs),attributed=attributed,
                  unlabelled=sum(h is None for _,h in pairs),
                  cpcer=common.cpwer(streams,hypothesis,True)[0],cpwer=common.cpwer(streams,hypothesis)[0],
                  speakers_found=len({w.get('speaker') for _,w in heard if w.get('speaker') is not None}),
                  speakers_reference=len({w['speaker'] for w in part if w['speaker'] is not None}))
    return result


def score_words(reference_words,window,words,seconds,not_transcribed=()):
    matched,stands=align(reference_words,words)
    missed=within(reference_words,not_transcribed)
    everything=set(range(len(reference_words)))
    def between(low,high):
        return within(reference_words,[(low,high)])
    # One speaker mapping for the whole recording judges its thirds, so that a renamed speaker shows.
    pairs=[(reference_words[i]['speaker'],words[matched[i]].get('speaker')) for i in sorted(everything)
           if reference_words[i]['speaker'] is not None and matched[i] is not None and i not in missed]
    mapping=common.speaker_mapping(pairs)
    parts={'full':(everything,mapping),'first_third':(between(0,seconds/3),mapping),
           'last_third':(between(seconds*2/3,seconds+1),mapping)}
    if window:parts['window']=(between(window['start'],window['end']),None)
    return {name:score_part(reference_words,words,matched,stands,chosen,m,missed) for name,(chosen,m) in parts.items()}


def hypotheses(folder,merge):
    """({column: words with text and speaker}, {column: intervals it did not transcribe},
    {diarizer: speakers in its turns}) for whatever results are present."""
    found={};gaps={}
    api=folder/'api'
    for recogniser,parse in (('soniox',common.soniox_words),('daglo',common.daglo_words)):
        for path in sorted(api.glob(recogniser+'/assembly.json')):
            found[recogniser]=parse(json.loads(path.read_text(encoding='utf-8')))
    gemini=api/'gemini/B/assembly.json'
    if gemini.is_file():
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        found['gemini']=mark_glued(common.gemini_words(gemini))
    for recogniser in RECOGNISERS:
        path=folder/'local'/(recogniser+'.json')
        if path.is_file():
            data=json.loads(path.read_text(encoding='utf-8'))
            # A recording given in pieces is not the same condition as a single pass: the column says so.
            name=recogniser+(' in 5-minute pieces' if 'planned_pieces' in data else '')
            found[name]=mark_glued([{**unit,'speaker':None} for unit in merge.spaced_words(data['text'],data['words'])[1]])
            gaps[name]=data.get('not_transcribed') or []
    turns={name:json.loads((folder/'local'/(name+'.json')).read_text(encoding='utf-8'))['turns']
           for name in DIARIZERS if (folder/'local'/(name+'.json')).is_file()}
    columns={};missed={}
    for recogniser,words in found.items():
        columns[recogniser]=words;missed[recogniser]=gaps.get(recogniser,[])
        for name,own in turns.items():
            columns[f'{recogniser}+{name}']=merge.assign_speakers(words,own);missed[f'{recogniser}+{name}']=missed[recogniser]
    return columns,missed,{name:len({t['speaker'] for t in own}) for name,own in turns.items()}


def score(folder,merge_path):
    spec=importlib.util.spec_from_file_location('local_merge',merge_path)
    merge=importlib.util.module_from_spec(spec);spec.loader.exec_module(merge)
    data=json.loads((folder/'reference.json').read_text(encoding='utf-8'))
    words=data['words'];seconds=json.loads((folder/'api/manifest.json').read_text())['clips'][0]['seconds']
    columns,missed,diarizers=hypotheses(folder,merge)
    results={'diarizer_speakers':diarizers,
             'columns':{name:score_words(words,data['window'],hyp,seconds,missed[name]) for name,hyp in columns.items()}}
    (folder/'scores.json').write_text(json.dumps(results,indent=1),encoding='utf-8')
    print('speakers in the diarizer turns:',diarizers)
    for part in ('full','window','first_third','last_third'):
        print(f'\n=== {part}\n| system | CER | WER | cpCER | cpWER | word speaker error | speakers found/reference | words counted |')
        print('|---|---|---|---|---|---|---|---|')
        for name,row in results['columns'].items():
            if part not in row:continue
            r=row[part]
            speaker=(f'{r["cpcer"]:.1f} | {r["cpwer"]:.1f} | {r["word_speaker_error"]:.1f} | '
                     f'{r["speakers_found"]}/{r["speakers_reference"]} | {r["counted"]}/{r["attributed"]}'
                     if 'cpcer' in r else '- | - | - | - | -')
            print(f'| {name} | {r["cer"]:.1f} | {r["wer"]:.1f} | {speaker} |')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action',choices=('reference','score'))
    parser.add_argument('folder',type=Path);parser.add_argument('--merge',type=Path)
    args=parser.parse_args(argv)
    if args.action=='reference':reference(args.folder)
    else:score(args.folder,args.merge)


if __name__=='__main__':main()
