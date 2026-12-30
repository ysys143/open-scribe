"""One segment an on-device engine cannot handle must not lose the recording. The models are mocked."""
import contextlib,io,json,sys,tempfile,types,unittest
from pathlib import Path
from unittest.mock import MagicMock,patch

from test_local_review import Folder,LOCAL,run_script,write_wav
from src.core.speech.adapters import single_request
from src.core.speech.local import chunks,diarization,runtime

SEGMENTS=[(0.0,35.0,'첫 구간'),(35.0,70.0,'반복 반복 반복'),(70.0,90.0,'끝 구간')]
RECORDS=[{'start':35.0,'end':70.0,'kind':'unaligned'}]


class CohereWorkerTests(Folder):
    def run_worker(self,bad):
        alignment=types.ModuleType('alignment')

        class WordAligner:
            def align(self,text,language,logits,boundary_logits,length,offset=0.0):
                if offset in bad:raise ValueError("Not enough audio frames for the transcript's CTC labels")
                return [{'word':word,'start':offset+i,'end':offset+i+0.5} for i,word in enumerate(text.split())]
        alignment.WordAligner=WordAligner

        def generate(audio,**options):
            segments=[{'start':start,'end':end,'text':text,
                       'words':alignment.WordAligner().align(text,'ko',None,None,0,start)} for start,end,text in SEGMENTS]
            return types.SimpleNamespace(text=' '.join(s['text'] for s in segments),segments=segments)
        stt=MagicMock();stt.load.return_value.generate.side_effect=generate
        package=types.ModuleType('cohere_asr_v2');package.alignment=alignment
        modules={'huggingface_hub':MagicMock(),'mlx_audio':MagicMock(),'mlx_audio.stt':stt,
                 'mlx_audio.stt.models':MagicMock(),'mlx_audio.stt.models.cohere_asr_v2':package,
                 'mlx_audio.stt.models.cohere_asr_v2.alignment':alignment}
        request={'audio':'a','language':'ko','checkpoint':'c','revision':'r','output':str(self.root/'out.json')}
        return run_script(LOCAL/'workers/cohere.py',request,modules)

    def test_a_segment_that_cannot_be_aligned_keeps_its_text_and_the_others(self):
        data,said=self.run_worker({35.0})
        self.assertEqual(data['failed_segments'],RECORDS)
        self.assertEqual(data['text'],'첫 구간 [확인 필요: 단어 시각 없음] 반복 반복 반복 끝 구간')
        self.assertEqual([(w['start'],w['end']) for w in data['words']],
                         [(0.0,0.5),(1.0,1.5),(35.0,70.0),(70.0,70.5),(71.0,71.5)])
        self.assertIn('35.0',said)

    def test_a_clean_run_is_unchanged(self):
        data,_=self.run_worker(set())
        self.assertEqual((data['text'],data['failed_segments'],len(data['words'])),('첫 구간 반복 반복 반복 끝 구간',[],7))


class WhisperSegmentTests(Folder):
    def run_worker(self,bad):
        write_wav(self.root/'a.wav',1)
        numpy=MagicMock();numpy.abs.return_value.max.return_value=1.0
        whisper=MagicMock();heard=[]

        def transcribe(piece,**options):
            heard.append(1)
            if len(heard) in bad:raise ValueError('decoder broke')
            return {'text':f' w{len(heard)}','segments':[{'words':[{'word':f' w{len(heard)}','start':0.5,'end':1.0}]}]}
        whisper.transcribe.side_effect=transcribe
        modules={'numpy':numpy,'mlx':MagicMock(),'mlx.core':MagicMock(),'mlx_whisper':whisper,
                 'mlx_whisper.transcribe':whisper.transcribe_module,'mlx_whisper.audio':MagicMock(),'huggingface_hub':MagicMock()}
        request={'audio':str(self.root/'a.wav'),'language':'ko','checkpoint':'c','revision':'r',
                 'chunks':[[0,10],[10,20],[20,30]],'output':str(self.root/'out.json')}
        return run_script(LOCAL/'workers/whisper.py',request,modules)

    def test_a_piece_that_fails_is_marked_as_a_gap(self):
        data,_=self.run_worker({2})
        self.assertEqual(data['failed_segments'],[{'start':10,'end':20,'kind':'not_transcribed'}])
        self.assertEqual(data['text'],' w1 [전사 실패 구간: 확인 필요] w3')
        self.assertEqual([(w['start'],w['end']) for w in data['words']],[(0.5,1.0),(10,20),(20.5,21.0)])

    def test_nothing_transcribed_is_an_error(self):
        with self.assertRaisesRegex(ValueError,'decoder broke'):self.run_worker({1,2,3})


class AdapterTests(Folder):
    def request(self,diarize):
        source=self.root/'input.m4a';source.write_bytes(b'fixture')
        config=type('Config',(),{'TRANSCRIPT_PATH':self.root/'out'})

        def worker(name,argv,request,timeout=None):
            if name==runtime.DIARIZE:return {'turns':[{'start':0,'end':90,'speaker':'A'}],'overlapping_turns':[]}
            marked='[확인 필요: 단어 시각 없음] 반복'
            return {'text':'첫 '+marked+' 끝','language':'ko','failed_segments':RECORDS,
                    'words':[{'word':'첫','start':1,'end':2},{'word':marked,'start':35.0,'end':70.0},
                             {'word':'끝','start':71,'end':72}]}
        with patch.object(runtime,'ready',return_value={}),patch.object(runtime,'run_worker',worker), \
             patch.object(diarization,'decode_audio'),patch.object(chunks,'quiet_chunks',return_value=[]), \
             patch.object(runtime,'worker_limit',return_value=7), \
             patch.object(diarization,'load_settings',return_value={'paths':{'transcript':str(self.root/'o')}}), \
             patch('src.core.speech.audio.get_audio_duration',return_value=90), \
             contextlib.redirect_stdout(io.StringIO()) as said:
            result=single_request(config,source,'local/cohere-transcribe-2-nano',{'language':'ko','diarize':diarize},
                                  'local',diarize,True)
        return result,said.getvalue()

    def test_the_time_range_is_recorded(self):
        result,said=self.request(False)
        self.assertEqual(result.asr_issues,[{'code':'unaligned_segment','start':35.0,'end':70.0}])
        self.assertIn('00:35-01:10',said)

    def test_nobody_is_named_for_text_without_word_times(self):
        result,_=self.request(True)
        lines=str(result).split('\n')
        self.assertEqual([line.split('] ',1)[1].split(':')[0] for line in lines],['화자 1','화자 ?','화자 1'],str(result))


if __name__=='__main__':unittest.main()
