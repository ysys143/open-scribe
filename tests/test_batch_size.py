"""community-1's batch size: chosen from the free memory, halved on out-of-memory. Fake pipeline, no models."""
import contextlib,io,json,os,runpy,sys,tempfile,types,unittest,wave
from pathlib import Path
from unittest.mock import MagicMock,patch

from test_local_guard import Case,ECHO
from src.core.speech.local import diarization,guard,runtime
from src.core.speech.local.workers import _batches

GB=1e9
BOTH=('segmentation_batch_size','embedding_batch_size')
OOM=RuntimeError('MPS backend out of memory (MPS allocated: 1 GiB)')
WORKER=Path(__file__).resolve().parents[1]/'src/core/speech/local/workers/pyannote.py'


class StartSizeTests(Case):
    def sizes(self,available,fixed=(),minutes=1,**explicit):
        total=32*2**30
        self.figures=(1,available*GB*100/total,total)
        request={'audio':self.audio(minutes),'device':'mps',**{key:8 for key in BOTH},**explicit,'fixed_batches':list(fixed)}
        sent=self.run_worker(request=request)['request']
        return tuple(sent[key] for key in BOTH),sent

    def fits(self,batch,minutes=1):
        """Just enough available memory, in GB, for this batch size."""
        return (guard.need_bytes(runtime.DIARIZE,minutes*60,batch)+guard.HEADROOM)/GB+0.02

    def test_the_size_follows_the_free_memory_and_never_exceeds_eight(self):
        for batch in (8,4,2,1):
            with self.subTest(batch=batch):
                self.assertEqual(self.sizes(self.fits(batch))[0],(batch,batch))
        self.assertEqual(self.sizes(30)[0],(8,8))

    def test_not_even_one_fits(self):
        with self.assertRaisesRegex(runtime.LocalRuntimeError,'Not enough memory'):self.sizes(self.fits(1)-0.1)

    def test_one_line_says_the_size_was_lowered(self):
        self.sizes(30);self.assertNotIn('batch size',self.said.getvalue())
        self.sizes(self.fits(2))
        self.assertEqual(sum('batch size' in line for line in self.said.getvalue().splitlines()),1)

    def test_an_explicit_value_is_left_alone(self):
        self.assertEqual(self.sizes(30,fixed=BOTH,segmentation_batch_size=32,embedding_batch_size=16)[0],(32,16))
        self.assertEqual(self.sizes(self.fits(4),fixed=BOTH[:1],segmentation_batch_size=2)[0],(2,4))
        with self.assertRaisesRegex(runtime.LocalRuntimeError,'Not enough memory'):
            self.sizes(self.fits(8),fixed=BOTH[:1],segmentation_batch_size=64)

    def test_the_gpu_limit_follows_the_size(self):
        self.assertLess(self.sizes(self.fits(1))[1]['gpu_memory_bytes'],self.sizes(30)[1]['gpu_memory_bytes'])


class HalvingTests(unittest.TestCase):
    def run_stage(self,fails,size=8,fixed=False,error=OOM):
        pipeline=types.SimpleNamespace(embedding_batch_size=size);self.tried=[];self.freed=0
        def stage(file):
            self.tried.append(pipeline.embedding_batch_size)
            if len(self.tried)<=fails:raise error
            return file
        def free():self.freed+=1
        run=_batches.smaller_batches(stage,pipeline,'embedding_batch_size',fixed,free)
        return run('turns')

    def test_the_stage_goes_on_with_half_the_batch(self):
        for error in (OOM,MemoryError('batch_size (8) is probably too large')):
            self.assertEqual(self.run_stage(2,error=error),'turns')
            self.assertEqual((self.tried,self.freed),([8,4,2],2))

    def test_it_gives_up_after_one(self):
        with self.assertRaisesRegex(RuntimeError,'out of memory'):self.run_stage(99)
        self.assertEqual(self.tried,[8,4,2,1])

    def test_an_explicit_size_and_another_error_are_not_retried(self):
        for extra in ({'fixed':True},{'error':RuntimeError('shape mismatch')}):
            with self.assertRaises(RuntimeError):self.run_stage(99,**extra)
            self.assertEqual(self.tried,[8])


class WorkerTests(unittest.TestCase):
    """The worker script itself, around a fake pipeline: only the stage that ran out is repeated."""
    def worker(self,segmentation=0,embedding=0,fixed=()):
        calls=[]
        class Pipeline:
            _segmentation=types.SimpleNamespace(duration=10,step=1)
            segmentation_batch_size=embedding_batch_size=1
            left={'segmentation':segmentation,'embedding':embedding}
            def stage(self,name,size):
                calls.append((name,size))
                if self.left[name]:
                    self.left[name]-=1;raise OOM
            def get_segmentations(self,file):self.stage('segmentation',self.segmentation_batch_size)
            def get_embeddings(self,file):self.stage('embedding',self.embedding_batch_size)
            def to(self,device):pass
            def __call__(self,file,**hints):
                self.get_segmentations(file);self.get_embeddings(file)
                nothing=MagicMock();nothing.itertracks.return_value=[]
                return types.SimpleNamespace(speaker_diarization=nothing,exclusive_speaker_diarization=nothing)
        torch=MagicMock();torch.mps.recommended_max_memory.return_value=30*GB
        audio=types.ModuleType('pyannote.audio');audio.Pipeline=types.SimpleNamespace(from_pretrained=lambda model:Pipeline())
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder)
            with wave.open(str(folder/'a.wav'),'wb') as out:
                out.setnchannels(1);out.setsampwidth(2);out.setframerate(16000);out.writeframes(bytes(3200))
            request={'audio':str(folder/'a.wav'),'model':'m','device':'mps','segmentation_step':0.2,'segmentation_batch_size':8,
                     'embedding_batch_size':8,'fixed_batches':list(fixed),'output':str(folder/'out.json')}
            (folder/'request.json').write_text(json.dumps(request))
            with patch.dict(sys.modules,{'numpy':MagicMock(),'torch':torch,'pyannote':types.ModuleType('pyannote'),
                                         'pyannote.audio':audio}),\
                 patch.object(sys,'argv',[str(WORKER),str(folder/'request.json')]):
                runpy.run_path(str(WORKER),run_name='__main__')
            return calls,json.loads((folder/'out.json').read_text())

    def test_only_the_stage_that_ran_out_is_repeated_and_the_size_is_reported(self):
        calls,result=self.worker(embedding=1)
        self.assertEqual(calls,[('segmentation',8),('embedding',8),('embedding',4)])
        self.assertEqual(result['batch_sizes'],{'segmentation_batch_size':8,'embedding_batch_size':4})

    def test_an_explicit_size_fails_the_worker(self):
        with self.assertRaisesRegex(RuntimeError,'out of memory'):self.worker(embedding=1,fixed=BOTH)


class CacheTests(unittest.TestCase):
    def found(self,first,second):
        """How many times the diarizer ran for two settings over one recording."""
        runs=[]
        def worker(name,argv,request,timeout=None):
            runs.append(request)
            return {'turns':[],'overlapping_turns':[],'batch_sizes':{key:2 for key in BOTH}}
        with tempfile.TemporaryDirectory() as folder:
            audio=Path(folder)/'a.wav';audio.write_bytes(b'x')
            with patch.object(runtime,'ready',return_value={'model':'m'}),patch.object(runtime,'run_worker',worker),\
                 patch.object(runtime,'result_fingerprint',return_value='f'),patch.object(runtime,'worker_limit',return_value=7),\
                 patch.object(diarization,'decode_audio'),patch.object(diarization.shutil,'which',return_value='ffmpeg'):
                results=[diarization.diarize(audio,{'provider_options':{'local':chosen}},cache_dir=folder)
                         for chosen in (first,second)]
        return runs,results

    def test_an_automatic_size_is_recorded_and_is_not_part_of_the_key(self):
        runs,results=self.found({},{})
        self.assertEqual((len(runs),runs[0]['fixed_batches'],results[1]['batch_sizes']['embedding_batch_size']),(1,[],2))
        identity=diarization.cache_settings(diarization.diarization_options({}),{},'community-1')
        self.assertFalse(set(BOTH)&set(identity))

    def test_an_explicit_size_is_fixed_and_part_of_the_key(self):
        runs,_=self.found({},{'embedding_batch_size':8})
        self.assertEqual([r['fixed_batches'] for r in runs],[[],['embedding_batch_size']])


if __name__=='__main__':unittest.main()
