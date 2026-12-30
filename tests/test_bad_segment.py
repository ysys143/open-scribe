"""One segment an on-device engine cannot handle must not lose the recording. The models are mocked."""
import contextlib,io,json,sys,tempfile,types,unittest,wave
from array import array
from pathlib import Path
from unittest.mock import MagicMock,patch

from test_local_review import Folder,LOCAL,run_script,write_wav
from src.core.speech.adapters import single_request
from src.core.speech.local import adapter as local_adapter,chunks,diarization,runtime
from src.core.speech.local.engines import ENGINES

RECORDS=[{'start':35.0,'end':70.0,'kind':'not_transcribed'}]
GAP='[전사 실패 구간: 확인 필요]'
NO_FRAMES="Not enough audio frames for the transcript's CTC labels"


def seconds_wav(path,seconds):
    """A 16 kHz wav whose every sample is the number of the second it belongs to."""
    with wave.open(str(path),'wb') as out:
        out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000)
        for second in range(seconds):out.writeframes(array('h',[second+1]*16000).tobytes())


class CohereWorkerTests(Folder):
    def run_worker(self,bad=(),message=NO_FRAMES,seconds=400,pieces=((0,150),(150,300),(300,400))):
        seconds_wav(self.root/'a.wav',seconds)
        alignment=types.ModuleType('alignment')

        class WordAligner:
            def align(self,text,language,logits,boundary_logits,length,offset=0.0):
                first,end=logits
                if any(first<=instant<end for instant in bad):raise ValueError(message)
                return [{'word':text,'start':0.5,'end':1.0}]
        alignment.WordAligner=WordAligner
        self.heard=heard=[]

        def generate(audio,**options):
            with wave.open(str(audio),'rb') as piece:
                data=array('h',piece.readframes(piece.getnframes()))
            first=data[0]-1;span=(first,first+len(data)/16000);heard.append(span)
            text=f'p{first}'
            words=alignment.WordAligner().align(text,'ko',span,None,0)
            return types.SimpleNamespace(text=text,segments=[{'start':0,'end':span[1]-first,'text':text,'words':words}])
        stt=MagicMock();stt.load.return_value.generate.side_effect=generate;self.stt=stt
        package=types.ModuleType('cohere_asr_v2');package.alignment=alignment
        self.mlx=MagicMock()
        modules={'huggingface_hub':MagicMock(),'mlx':self.mlx,'mlx.core':self.mlx.core,'mlx_audio':MagicMock(),'mlx_audio.stt':stt,
                 'mlx_audio.stt.models':MagicMock(),'mlx_audio.stt.models.cohere_asr_v2':package,
                 'mlx_audio.stt.models.cohere_asr_v2.alignment':alignment}
        request={'audio':str(self.root/'a.wav'),'language':'ko','checkpoint':'c','revision':'r','chunks':[list(p) for p in pieces],
                 'smallest':20,'output':str(self.root/'out.json')}
        return run_script(LOCAL/'workers/cohere.py',request,modules)

    def test_pieces_are_transcribed_with_one_model_and_their_offsets(self):
        data,_=self.run_worker()
        self.assertEqual(self.stt.load.call_count,1)
        self.assertEqual(self.heard,[(0,150),(150,300),(300,400)])
        self.assertEqual((data['text'],data['failed_segments']),('p0 p150 p300',[]))
        self.assertEqual([(w['start'],w['end']) for w in data['words']],[(0.5,1.0),(150.5,151.0),(300.5,301.0)])
        self.assertEqual(self.mlx.core.clear_cache.call_count,3)

    def test_a_failing_piece_is_split_and_only_the_smallest_part_is_left_out(self):
        data,said=self.run_worker(bad=[200])
        gap,=data['failed_segments']
        self.assertEqual(gap['kind'],'not_transcribed')
        self.assertTrue(gap['start']<=200<gap['end'] and gap['end']-gap['start']<=40,gap)
        self.assertIn(GAP,data['text']);self.assertIn(NO_FRAMES,said)
        kept=[span for span in self.heard if not span[0]<=200<span[1]]
        covered=sorted(kept+[(gap['start'],gap['end'])])
        self.assertEqual((covered[0][0],covered[-1][1]),(0,400))
        for one,next_one in zip(covered,covered[1:]):self.assertAlmostEqual(one[1],next_one[0])
        self.assertEqual(self.heard.count((0,150)),1)                 # the others are not done again

    def test_a_word_outside_the_vocabulary_is_one_interval_too(self):
        data,_=self.run_worker(bad=[350],message='Piece outside CTC vocabulary: x')
        gap,=data['failed_segments']
        self.assertTrue(gap['start']<=350<gap['end'],gap)
        self.assertIn('p0 p150',data['text'])
        # Cutting cannot be counted on to help here: it stops at the smallest size, a few calls for that piece only.
        self.assertLessEqual(len(self.heard),10)

    def test_another_kind_of_error_is_not_retried(self):
        with self.assertRaisesRegex(ValueError,'vocabulary do not match'):
            self.run_worker(bad=[10],message='Tokenizer and word timestamp vocabulary do not match')
        self.assertEqual(len(self.heard),1)

    def test_nothing_transcribed_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError,'no piece'):
            self.run_worker(bad=range(0,30),seconds=30,pieces=[(0,30)])


class CohereRequestTests(Folder):
    def test_long_audio_is_cut_into_pieces_without_gap_or_overlap(self):
        write_wav(self.root/'a.wav',400)
        engine=ENGINES['local/cohere-transcribe-2-nano']
        request=local_adapter.LocalAdapter().worker_request(engine,{},self.root/'a.wav','ko')
        pieces=request['chunks']
        self.assertEqual((pieces[0][0],pieces[-1][1]),(0,400))
        self.assertEqual([p[1] for p in pieces[:-1]],[p[0] for p in pieces[1:]])
        self.assertTrue(all(30<=end-start<=210 for start,end in pieces),pieces)
        self.assertEqual(request['smallest'],20)

    def test_a_short_tail_joins_the_piece_before_it(self):
        self.assertEqual(chunks.join_tail([[0,150],[150,160]],30),[[0,160]])
        self.assertEqual(chunks.join_tail([[0,10]],30),[[0,10]])

    def test_the_piece_length_and_the_splitting_code_are_in_the_cache_key(self):
        model='local/cohere-transcribe-2-nano'
        identity=local_adapter.LocalAdapter().identity(model,{'language':'ko'})
        self.assertEqual(identity['chunk_seconds'],[120,180,20])
        self.assertIn('def cut_points',runtime.worker_sources('cohere-transcribe-2-nano'))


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
            marked=GAP
            return {'text':'첫 '+marked+' 끝','language':'ko','failed_segments':RECORDS,
                    'words':[{'word':'첫','start':1,'end':2},{'word':marked,'start':35.0,'end':70.0},
                             {'word':'끝','start':71,'end':72}]}
        with patch.object(runtime,'ready',return_value={'model':'m'}),patch.object(runtime,'run_worker',worker), \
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
        self.assertEqual(result.asr_issues,[{'code':'untranscribed_segment','start':35.0,'end':70.0}])
        self.assertIn('00:35-01:10',said)

    def test_nobody_is_named_for_text_without_word_times(self):
        result,_=self.request(True)
        lines=str(result).split('\n')
        self.assertEqual([line.split('] ',1)[1].split(':')[0] for line in lines],['화자 1','화자 ?','화자 1'],str(result))


if __name__=='__main__':unittest.main()
