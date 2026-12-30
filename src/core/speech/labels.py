"""Request-scoped ASR labels and replacement restricted to recorded label spans."""
import hashlib
import json
from pathlib import Path

from src.core.speech.sentences import join,paragraphs,render,sentences,turns


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class DiarizedText(str):
    def __new__(cls,text,context):
        value=super().__new__(cls,text)
        value.speaker_context=context
        return value


def with_translation(rendered,source,translation):
    translation=(translation or '').strip()
    return rendered+'\n  → '+translation if translation and translation!=source.strip() else rendered


def _tokens(data):
    """Provider words or segments in the token shape sentences() reads."""
    if isinstance(data.get('tokens'),list):return data['tokens']
    units=data.get('words') or data.get('segments') or []
    explicit_spacing=data.get('verbatim_spacing') or any(u.get('type')=='spacing' or u.get('text','').isspace() for u in units)
    def milliseconds(value):return value*1000 if isinstance(value,(int,float)) else None
    result=[]
    for unit in units:
        text=unit.get('text','')
        # Scribe includes explicit spacing events; segment-only responses may not.
        if text and result and not explicit_spacing:text=' '+text
        result.append({'text':text,'speaker':unit.get('speaker_id',unit.get('speaker')),
                       'start_ms':milliseconds(unit.get('start')),'end_ms':milliseconds(unit.get('end'))})
    return result


def label_units(data,index,offset,timestamps,stamp,speakers=True):
    """(text, speaker turns, label spans) laid out in paragraphs, or None to keep the plain text."""
    units=data.get('words') or data.get('segments') or []
    if speakers and not any(u.get('speaker_id',u.get('speaker')) is not None for u in units):return None
    if not speakers and not any(isinstance(u.get('start'),(int,float)) for u in units):return None
    # Do not drop source text when the provider's units are incomplete.
    if ''.join(''.join(u.get('text','') for u in units).split())!=''.join(data['text'].split()):return None
    tokens=_tokens(data)
    if not speakers:tokens=[{**t,'speaker':None} for t in tokens]
    spoken=sentences(tokens)
    if not spoken:return None
    def label(speaker):return None if speaker is None else f'chunk{index}/{speaker}'
    text,spans=render(paragraphs(spoken),label,(lambda ms:stamp(offset+ms/1000)) if timestamps else None)
    records=[{'id':f'chunk{index}:turn{number}','speaker':label(turn[0]['speaker']),'text':join([s['src'] for s in turn])}
             for number,turn in enumerate(turns(spoken))]
    return text,records,[{'start':start,'end':end,'label':label(speaker)} for start,end,speaker in spans]


def save_context(path,text):
    context=getattr(text,'speaker_context',None)
    if context:Path(path).write_text(json.dumps(context,ensure_ascii=False,indent=2),encoding='utf-8')


def restore_context(path,text,engine):
    try:
        context=json.loads(Path(path).read_text(encoding='utf-8'))
        if context['engine']==engine and context['text_sha256']==digest(text):return DiarizedText(text,context)
    except (OSError,ValueError,KeyError,TypeError):pass
    return text


def replace_names(text,mapping):
    context=getattr(text,'speaker_context',None)
    if not context or context['text_sha256']!=digest(text):raise ValueError('speaker context does not match transcript')
    result=str(text)
    for span in sorted(context['spans'],key=lambda s:s['start'],reverse=True):
        start,end,label=span['start'],span['end'],span['label']
        if result[start:end]!=label:raise ValueError('speaker label span changed')
        identity=span.get('speaker',label)
        if identity in mapping:result=result[:start]+mapping[identity]+result[end:]
    return result


def friendly_speakers(value):
    """Readable labels for one request, retaining stable IDs for name attribution."""
    import copy
    context=getattr(value,'speaker_context',None)
    if not context:return value
    context=copy.deepcopy(context)
    identities=list(dict.fromkeys(t['speaker'] for t in context['turns'] if t.get('speaker')))
    # A speaker "?" is words nobody could be named for, not one more person.
    names={identity:f'화자 {i+1}' for i,identity in enumerate(i for i in identities if not i.endswith('/?'))}
    names.update({identity:'화자 ?' for identity in identities if identity.endswith('/?')})
    parts=[];cursor=0;length=0;spans=[]
    for span in context['spans']:
        start,end,label=span['start'],span['end'],span['label']
        if value[start:end]!=label:raise ValueError('speaker label span changed')
        prefix=value[cursor:start];parts.append(prefix);length+=len(prefix)
        identity=span.get('speaker',label);display=names[identity]
        spans.append({'start':length,'end':length+len(display),'label':display,'speaker':identity})
        parts.append(display);length+=len(display);cursor=end
    parts.append(value[cursor:]);text=''.join(parts)
    context.update(version=3,spans=spans,display_labels=names,text_sha256=digest(text))
    result=DiarizedText(text,context)
    result.asr_issues=getattr(value,'asr_issues',[])
    return result
