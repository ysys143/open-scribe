"""Pure helpers of the diarization comparison script; its scoring libraries are not needed here."""
import contextlib,importlib.util,io,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import httpx

spec=importlib.util.spec_from_file_location('compare',Path(__file__).resolve().parents[1]/'scripts/compare_gemini_diarization.py')
compare=importlib.util.module_from_spec(spec);spec.loader.exec_module(compare)


class CompareTests(unittest.TestCase):
    def test_words_without_a_speaker_are_not_a_speaker(self):
        self.assertEqual(compare.streams([(None,'lost words'),('1','kept words'),(None,'more')]),{'1':['kept','words']})

    def test_a_word_without_a_speaker_counts_as_wrong_and_is_reported(self):
        turns=[{'start':0,'end':10,'speaker':'r'}]
        words=[{'start':1,'end':2,'speaker':'h'},{'start':3,'end':4,'speaker':None},{'start':20,'end':21,'speaker':'h'}]
        pairs,unlabelled=compare.speaker_pairs(words,turns)
        self.assertEqual((pairs,unlabelled),([('r','h'),('r',None)],1))

# The response shapes shown in developers.daglo.ai/guide (STT-Async and STT-Subfeatures).
def at(seconds,nanos):return {'nanos':nanos,'seconds':str(seconds)}


DOCUMENTED={'rid':'12345678-abcd-efgh-1234-abcdefghijkl','status':'transcribed','sttResults':[{
    'transcript':'안녕하세요. 액션 파워입니다. ','keywords':None,'words':[
        {'word':'안녕하세요. ','startTime':at(0,60000000),'endTime':at(0,860000000),'segmentId':'1'},
        {'word':'액션 ','startTime':at(0,820000000),'endTime':at(1,419999999),'segmentId':'2'},
        {'word':'파워입니다. ','startTime':at(1,379999999),'endTime':at(2,20000000),'segmentId':'2'}]}]}
DIARIZED={'sttResults':[{'words':[
    {'speaker':'1','word':'안녕 ','startTime':at(0,560000000),'endTime':at(1,950000000),'segmentId':'1'},
    {'speaker':'2','word':'네 ','startTime':at(1,909999999),'endTime':at(2,229999999),'segmentId':'2'}]}]}


class DagloTests(unittest.TestCase):
    def test_documented_words_and_times(self):
        words=compare.daglo_words(DOCUMENTED)
        self.assertEqual([w['text'] for w in words],['안녕하세요.','액션','파워입니다.'])
        self.assertEqual([(round(w['start'],2),round(w['end'],2)) for w in words],[(0.06,0.86),(0.82,1.42),(1.38,2.02)])
        self.assertEqual({w['speaker'] for w in words},{None})

    def test_documented_speaker_field(self):
        self.assertEqual([(w['speaker'],w['text']) for w in compare.daglo_words(DIARIZED)],[('1','안녕'),('2','네')])

    def client(self,handler):return httpx.Client(transport=httpx.MockTransport(handler),headers={'Authorization':'Bearer t'})

    def test_file_is_uploaded_directly_with_language_and_no_speaker_hint(self):
        seen=[];states=['transcribing','transcribed']
        def server(request):
            seen.append(request)
            if request.method=='POST':return httpx.Response(200,json={'rid':'r1'})
            return httpx.Response(200,json={**DOCUMENTED,'status':states.pop(0)})
        rids=[]
        with tempfile.TemporaryDirectory() as d,self.client(server) as client:
            audio=Path(d)/'a.wav';audio.write_bytes(b'RIFFfixture')
            job=compare.daglo_transcribe(client,audio,'en-US',None,rids.append,wait=0)
        body=seen[0].read()
        self.assertEqual((str(seen[0].url),rids,job['status']),(compare.DAGLO_URL,['r1'],'transcribed'))
        self.assertIn(b'name="file"; filename="a.wav"',body);self.assertIn(b'RIFFfixture',body)
        self.assertIn(b'{"language": "en-US", "speakerDiarization": {"enable": true}}',body)
        self.assertNotIn(b'speakerCountHint',body);self.assertNotIn(b'"url"',body)

    def clips(self,folder):
        compare_clip={'clip':'ko2','seconds':231.0,'language':'ko'}
        (folder/'manifest.json').write_text(json.dumps({'clips':[compare_clip]}))
        (folder/'ko2.wav').write_bytes(b'RIFF')

    def run_daglo(self,folder,server,cap=3000,**extra):
        real=httpx.Client;output=io.StringIO()
        with patch.dict(os.environ,{'DAGLO_API_KEY':'secret-token'}),contextlib.redirect_stdout(output),\
             patch('httpx.Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(server),**kw)),\
             patch.object(compare.time,'sleep'):
            compare.daglo(folder,cap,**extra)
        self.assertNotIn('secret-token',output.getvalue())
        return output.getvalue()

    def test_an_unknown_upload_is_counted_and_never_sent_again(self):
        posts=[]
        def server(request):posts.append(1);raise httpx.ReadError('lost')
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);self.clips(folder)
            with self.assertRaises(compare.UnknownOutcome):self.run_daglo(folder,server)
            self.assertIn('not sent again',self.run_daglo(folder,server))
            self.assertEqual((len(posts),json.loads((folder/'daglo/state.json').read_text())['ko2']),(1,{'krw':44.0}))

    def test_an_accepted_upload_is_resumed_by_its_id(self):
        calls=[];gone=[True]
        def server(request):
            calls.append(request.method)
            if request.method=='POST':return httpx.Response(200,json={'rid':'r1'})
            if gone[0]:return httpx.Response(404)
            return httpx.Response(200,json=DOCUMENTED)
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);self.clips(folder)
            with self.assertRaisesRegex(RuntimeError,'404'):self.run_daglo(folder,server)
            gone[0]=False;self.run_daglo(folder,server)
        self.assertEqual(calls.count('POST'),1)

    def test_a_job_not_yet_visible_right_after_the_upload_is_polled_again(self):
        answers=[404,404]
        def server(request):
            if request.method=='POST':return httpx.Response(200,json={'rid':'r1'})
            return httpx.Response(answers.pop(0)) if answers else httpx.Response(200,json=DOCUMENTED)
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);self.clips(folder);self.run_daglo(folder,server)
            self.assertTrue((folder/'daglo/ko2.json').is_file())

    def test_cost_and_cap(self):
        minutes,cost,rounded=compare.daglo_cost([{'seconds':231.0},{'seconds':60.0}])
        self.assertEqual((round(minutes,2),round(cost,2),round(rounded,2)),(4.85,53.35,55.0))
        def server(request):raise AssertionError('sent')
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);self.clips(folder)
            with self.assertRaisesRegex(SystemExit,'cap'):self.run_daglo(folder,server,cap=43)
            self.run_daglo(folder,server,dry_run=True)


class SonioxWordTests(unittest.TestCase):
    def test_pieces_become_words_and_a_speaker_change_splits_them(self):
        def token(text,start,speaker='1',**extra):return {'text':text,'start_ms':start,'end_ms':start+100,'speaker':speaker,**extra}
        raw={'tokens':[token('안녕',0),token('하세요',100),token('.',200),token(' 네',900,'2'),token(' ',1000,'2'),
                       token('반갑',1100,'2'),token('요',1200,'1'),token('<end>',1300),token('x',1400,translation_status='translation')]}
        self.assertEqual([(w['text'],w['speaker'],w['start'],w['end']) for w in compare.soniox_words(raw)],
            [('안녕하세요.','1',0.0,0.3),('네','2',0.9,1.0),('반갑','2',1.1,1.2),('요','1',1.2,1.3)])


if __name__=='__main__':unittest.main()
