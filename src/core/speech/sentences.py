"""Finished tokens to sentences to transcript paragraphs.

Reference implementation of contracts/soniox: the rules and their values live there, and
tests/test_soniox_contract.py keeps this file and the contract in step. Pure functions.
"""
import re

TERMINATORS='.?!。？！'
CLOSERS='"\'”’)]'
OPENERS='(["\'“‘'
NO_SPACE_TERMINATORS='。？！'
ABBREVIATIONS=('mr','mrs','ms','dr','prof','st','vs','etc','eg','ie','jr','sr','no')
NUMBER_LIST_MAX_DIGITS=2
MAX_OPEN_SECONDS=60
PARAGRAPH_SECONDS=30
INTERJECTION_MAX_CHARS=10
TRANSLATION_PREFIX='  → '
CONTROL_TOKEN=re.compile(r'<[A-Za-z_]+>\Z')


def ends_sentence(word,following=''):
    """word: text since the last space. following: the same speaker's text that comes after it."""
    stripped=word.rstrip()
    core=stripped.rstrip(CLOSERS)
    if not core or core[-1] not in TERMINATORS:return False
    if core[-1]!='.':return True
    bare=stripped.lstrip(OPENERS)
    if re.sub(r'[\W_]','',bare).lower() in ABBREVIATIONS:return False
    closers=f'[{re.escape(CLOSERS)}]*'
    if re.match(rf'(?:[A-Za-z]\.){{2,}}{closers}\Z',bare):return False
    if re.match(rf'[0-9]{{1,{NUMBER_LIST_MAX_DIGITS}}}\.{closers}\Z',bare):return False
    if stripped!=word:return True
    # A dot glued to the next letter or digit is inside a word: 100.5, google.com.
    rest=following.lstrip(CLOSERS+TERMINATORS)
    return not rest or rest[0].isspace()


def _speaker_runs(tokens):
    runs=[]
    for token in tokens:
        if runs and runs[-1][-1]['speaker']==token['speaker']:runs[-1].append(token)
        else:runs.append([token])
    return runs


def _clean(tokens):
    items=[];speaker=None
    for token in tokens:
        text=token.get('text','')
        if not text or CONTROL_TOKEN.match(text):continue
        status=token.get('translation_status')
        who=token.get('speaker')
        who=None if who is None or who=='' else str(who)
        if status!='translation':
            # Spacing and unattributed tokens belong to whoever was speaking.
            if who is None or not text.strip():who=speaker
            speaker=who
        items.append({'text':text,'speaker':who,'status':status,
                      'start':token.get('start_ms'),'end':token.get('end_ms')})
    return items


def _units(items):
    """Speaker runs of source tokens, each with the translation Soniox sent for it."""
    blocks=[]
    for item in items:
        if item['status']=='translation':
            if not blocks:blocks.append(([],[],False))
            blocks[-1][1].append(item)
            continue
        same=item['status']=='none'
        if not blocks or blocks[-1][1] or blocks[-1][2]!=same:blocks.append(([],[],same))
        blocks[-1][0].append(item)
    units=[];spoken=[]  # runs that can have a translation, oldest first
    labelled=any(item['speaker'] is not None for item in items if item['status']!='translation')
    for source,translation,same in blocks:
        runs=[{'speaker':run[0]['speaker'],'tokens':run,'translation':'','same':same} for run in _speaker_runs(source)]
        first=len(spoken)
        # A run of spacing alone becomes no sentence, so it cannot hold a translation.
        if not same:spoken.extend(r for r in runs if any(t['text'].strip() for t in r['tokens']))
        cursor=len(spoken);pieces={};orphaned=''
        # A translation trails its source, so pair from the end: latest words first.
        for run in reversed(_speaker_runs(translation)):
            speaker=run[0]['speaker'];text=''.join(t['text'] for t in run)
            match=next((i for i in range(cursor-1,first-1,-1) if spoken[i]['speaker']==speaker),None)
            if match is not None:cursor=match
            elif speaker is not None or not labelled:
                # Out of order within this chunk, or the tail of an earlier chunk's translation.
                match=next((i for i in range(len(spoken)-1,-1,-1) if spoken[i]['speaker']==speaker),None)
            # Where one side carries no label, only the chunk's single speaker can be meant.
            if match is None and len(spoken)-first==1 and (speaker is None or spoken[first]['speaker'] is None):match=first
            # A translation nobody matches is not guessed onto another speaker.
            if match is None:orphaned=text+orphaned
            else:pieces[match]=text+pieces.get(match,'')
        for index,text in pieces.items():spoken[index]['translation']+=text
        units.extend(runs)
        if orphaned:units.append({'speaker':None,'tokens':[],'translation':orphaned,'same':False,'orphan':True})
    return units


def sentences(tokens):
    """[{speaker, start, end, src, tgt}] from a finished token stream; times are milliseconds."""
    units=_units(_clean(tokens))
    done=[];open_={}

    # "What follows" stays inside one chunk: nothing like 100.5 spans a translation.
    def following(chunk,index):
        text=''
        for token in chunk[index+1:]:
            text+=token['text']
            if text.lstrip(CLOSERS+TERMINATORS):break
        return text

    def closer_follows(chunk,index):
        if index+1>=len(chunk):return False
        text=chunk[index+1]['text']
        return not text[:1].isspace() and bool(text.strip()) and not text.strip().strip(CLOSERS+TERMINATORS)

    def finished(chunk,index):
        word=open_['src'][len(open_['src'].rstrip()):]
        word=(open_['src'].split() or [''])[-1]+word
        return ends_sentence(word,following(chunk,index)) and not closer_follows(chunk,index)

    def add(token):
        nonlocal open_
        if not open_:open_={'speaker':token['speaker'],'start':None,'end':None,'src':'','tgt':''}
        open_['src']+=token['text']
        if token['text'].strip():
            if open_['start'] is None:open_['start']=token['start']
            open_['end']=token['end']

    def close():
        nonlocal open_
        if open_ and open_['src'].strip():
            done.append({**open_,'src':open_['src'].strip(),'tgt':open_['tgt'].strip()})
        open_={}

    for unit in units:
        if unit.get('orphan'):
            close()
            previous=done[-1] if done else {'start':0,'end':0}
            done.append({'speaker':None,'start':previous['start'],'end':previous['end'],'src':'','tgt':unit['translation'].strip()})
            continue
        if open_ and open_['speaker']!=unit['speaker']:close()
        if unit['translation']:
            # A translated chunk cannot be cut: its translation is not aligned word by word.
            for token in unit['tokens']:add(token)
            open_['tgt']+=unit['translation']
            if finished(unit['tokens'],len(unit['tokens'])-1):close()
            continue
        for index,token in enumerate(unit['tokens']):
            text=token['text']
            if (open_ and open_['start'] is not None and token['start'] is not None
                    and token['start']-open_['start']>=MAX_OPEN_SECONDS*1000
                    and (text[:1].isspace() or ' ' not in open_['src'].strip())):
                close()
            add(token)
            if unit['same']:open_['tgt']+=text
            if finished(unit['tokens'],index):close()
    close()
    return done


def join(pieces):
    """Sentences are separated by a space, except after 。？！ which need none."""
    result=''
    for piece in pieces:
        if result and result.rstrip(CLOSERS)[-1:] not in tuple(NO_SPACE_TERMINATORS):result+=' '
        result+=piece
    return result


def turns(items):
    result=[]
    for item in items:
        if result and result[-1][0]['speaker']==item['speaker']:result[-1].append(item)
        else:result.append([item])
    return result


def paragraphs(items):
    """[{start, speaker, label, parts: [(inserted_speaker_or_None, sentence)]}]"""
    def short(turn):
        return turn[0]['speaker'] is not None and len(re.sub(r'\s','',''.join(s['src'] for s in turn)))<=INTERJECTION_MAX_CHARS
    grouped=turns(items);result=[];current={};index=0

    def start(sentence,label):
        nonlocal current
        current={'start':sentence['start'],'speaker':sentence['speaker'],'label':label,'parts':[]}
        result.append(current)

    while index<len(grouped):
        turn=grouped[index]
        if current and current['speaker'] is not None and turn[0]['speaker']!=current['speaker'] and short(turn):
            after=index
            while after<len(grouped) and grouped[after][0]['speaker']!=current['speaker'] and short(grouped[after]):after+=1
            if after<len(grouped) and grouped[after][0]['speaker']==current['speaker']:
                for other in grouped[index:after]:
                    current['parts'].extend((other[0]['speaker'],s) for s in other)
                index=after
                continue
        for sentence in turn:
            if not current or sentence['speaker']!=current['speaker']:start(sentence,True)
            elif (sentence['start'] is not None and current['start'] is not None
                    and sentence['start']-current['start']>=PARAGRAPH_SECONDS*1000):start(sentence,False)
            current['parts'].append((None,sentence))
        index+=1
    return result


def render(layout,name,stamp=None):
    """Text plus [(start, end, speaker)] for every speaker label written into it.

    name(speaker) gives the label (None writes no label); stamp(milliseconds) gives the timestamp.
    """
    text='';spans=[]

    def write(value,speaker=None):
        nonlocal text
        if speaker is not None:spans.append((len(text),len(text)+len(value),speaker))
        text+=value

    def line(paragraph,field):
        groups=[]
        for inserted,sentence in paragraph['parts']:
            if not sentence[field]:continue
            if inserted is not None and groups and groups[-1][0]==inserted:groups[-1][1].append(sentence[field])
            elif inserted is None and groups and groups[-1][0] is None:groups[-1][1].append(sentence[field])
            else:groups.append((inserted,[sentence[field]]))
        mark=len(text)
        for inserted,values in groups:
            written=text[mark:]
            if written and written.rstrip(CLOSERS)[-1:] not in tuple(NO_SPACE_TERMINATORS):write(' ')
            body=join(values)
            if inserted is None:write(body)
            else:
                label=name(inserted)
                write('(')
                if label is not None:
                    write(label,inserted);write(': ')
                write(body+')')

    for number,paragraph in enumerate(layout):
        if number:write('\n')
        source=[s['src'] for _,s in paragraph['parts'] if s['src']]
        if not source:
            write(TRANSLATION_PREFIX);line(paragraph,'tgt')
            continue
        if stamp and paragraph['start'] is not None:write(f'[{stamp(paragraph["start"])}] ')
        label=name(paragraph['speaker']) if paragraph['label'] else None
        if label is not None:
            write(label,paragraph['speaker']);write(': ')
        line(paragraph,'src')
        translated=[s['tgt'] for _,s in paragraph['parts'] if s['tgt']]
        if translated and join(translated)!=join(source):
            write('\n'+TRANSLATION_PREFIX)
            line(paragraph,'tgt')
    return text,spans
