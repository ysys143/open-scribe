"""contracts/soniox is the shared source of the sentence and layout rules; this keeps Python in step."""
import json
import unittest
from pathlib import Path

from src.core.postprocess.speaker_names import parse_summary
from src.core.postprocess.subtitles import SRTConverter
from src.core.providers.models import ASR_MODELS
from src.core.speech import sentences as rules
from src.core.speech import soniox
from src.core.speech.adapters import assemble,ElevenLabsScribeAdapter
from src.core.speech.labels import friendly_speakers,replace_names

ROOT=Path(__file__).resolve().parents[1]/'contracts/soniox'
CONTRACT=json.loads((ROOT/'contract.json').read_text(encoding='utf-8'))
CASES={p.stem:json.loads(p.read_text(encoding='utf-8')) for p in sorted((ROOT/'cases').glob('*.json'))}


def of(kind):return {name:case for name,case in CASES.items() if case['kind']==kind}


class ContractTests(unittest.TestCase):
    def test_case_count(self):
        self.assertEqual({k:len(of(k)) for k in ('common','stream','layout')},{'common':18,'stream':2,'layout':5})

    def test_rule_values_match(self):
        sentence,layout=CONTRACT['sentence'],CONTRACT['layout']
        self.assertEqual(rules.TERMINATORS,sentence['terminators'])
        self.assertEqual(rules.CLOSERS,sentence['closers'])
        self.assertEqual(rules.OPENERS,sentence['openers'])
        self.assertEqual(rules.NO_SPACE_TERMINATORS,sentence['no_space_terminators'])
        self.assertEqual(list(rules.ABBREVIATIONS),sentence['abbreviations'])
        self.assertEqual(rules.NUMBER_LIST_MAX_DIGITS,sentence['number_list_max_digits'])
        self.assertEqual(rules.MAX_OPEN_SECONDS,sentence['max_open_seconds'])
        self.assertEqual(rules.PARAGRAPH_SECONDS,layout['paragraph_seconds'])
        self.assertEqual(rules.INTERJECTION_MAX_CHARS,layout['interjection_max_chars'])
        self.assertEqual(rules.TRANSLATION_PREFIX,layout['translation_prefix'])
        self.assertIn('soniox/'+CONTRACT['models']['file'],ASR_MODELS)
        self.assertEqual(soniox.BASE_URL,CONTRACT['endpoints']['file'])
        self.assertEqual(soniox.MAX_SECONDS,CONTRACT['limits']['file_seconds'])

    def test_file_sentences(self):
        for name,case in {**of('common'),**of('layout')}.items():
            with self.subTest(name):
                got=[[s['speaker'] or '',s['src'],s['tgt']] for s in rules.sentences(case['tokens'])]
                self.assertEqual(got,case['file'])

    def test_layout_through_the_transcript_pipeline(self):
        for name,case in of('layout').items():
            with self.subTest(name):
                source=''.join(t['text'] for t in case['tokens'] if t.get('translation_status')!='translation')
                result=assemble([(0,{'text':source,'tokens':case['tokens']})],'soniox/stt-async-v6',soniox.SonioxAdapter())
                self.assertEqual(str(friendly_speakers(result)),case['layout'])

    def test_stream_cases_are_well_formed(self):
        for name,case in of('stream').items():
            with self.subTest(name):
                final=[t for message in case['messages'] for t in message if t['is_final']]
                got=[[s['speaker'] or '',s['src'],s['tgt']] for s in rules.sentences(final)]
                self.assertEqual(got,case['realtime'])


class LayoutConsumerTests(unittest.TestCase):
    """What reads the transcript afterwards must still work with paragraphs and interjections."""
    def transcript(self):
        def said(text,speaker,second):return {'text':text,'speaker':speaker,'start_ms':second*1000,'end_ms':second*1000+100}
        tokens=[said(' 저는 김민수입니다.','1',0),said(' 네.','2',3),said(' 시작하겠습니다.','1',4),
                said(' 긴 설명을 이어 가겠습니다.','1',40)]
        source=''.join(t['text'] for t in tokens)
        return friendly_speakers(assemble([(0,{'text':source,'tokens':tokens})],'soniox/stt-async-v6',soniox.SonioxAdapter()))

    def test_names_replace_labels_inside_interjections_too(self):
        value=self.transcript()
        self.assertEqual(str(value),'[00:00] 화자 1: 저는 김민수입니다. (화자 2: 네.) 시작하겠습니다.\n[00:40] 긴 설명을 이어 가겠습니다.')
        named=replace_names(value,{'chunk0/1':'김민수','chunk0/2':'이영희'})
        self.assertEqual(str(named),'[00:00] 김민수: 저는 김민수입니다. (이영희: 네.) 시작하겠습니다.\n[00:40] 긴 설명을 이어 가겠습니다.')

    def test_summary_accepts_evidence_from_a_speaker_turn(self):
        context=self.transcript().speaker_context
        proposal={'label':'chunk0/1','name':'김민수','turn_id':'chunk0:turn0','evidence':'저는 김민수입니다.','basis':'self_introduction'}
        summary=parse_summary(json.dumps({'summary':'[[speaker:chunk0/1]] 소개','speakers':[proposal]},ensure_ascii=False),context)
        self.assertEqual((summary.speaker_mapping,str(summary)),({'chunk0/1':'김민수'},'김민수 소개'))

    def test_srt_gets_one_entry_per_paragraph(self):
        srt=SRTConverter.timestamp_to_srt(str(self.transcript()))
        self.assertEqual(srt.count(' --> '),2)
        self.assertIn('00:00:40,000',srt)

    def test_scribe_words_with_spacing_events_are_laid_out(self):
        words=[]
        for index,(text,speaker) in enumerate([('Hello.','speaker_0'),('Welcome.','speaker_0'),('Thanks,','speaker_1'),('glad','speaker_1'),('to','speaker_1'),('be.','speaker_1')]):
            start=index*20
            if words:words.append({'text':' ','type':'spacing','start':start-1,'end':start,'speaker_id':speaker})
            words.append({'text':text,'type':'word','start':start,'end':start+1,'speaker_id':speaker})
        raw={'text':'Hello. Welcome. Thanks, glad to be.','words':words}
        result=friendly_speakers(assemble([(0,raw)],'elevenlabs/scribe-v2',ElevenLabsScribeAdapter()))
        self.assertEqual(str(result),'[00:00] 화자 1: Hello. Welcome.\n[00:40] 화자 2: Thanks, glad to be.')
