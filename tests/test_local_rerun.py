"""On-device engines: the recogniser's result is kept apart from who spoke it. Workers and diarizer are mocked."""
import contextlib,json,sqlite3,unittest
from unittest.mock import patch

from test_gemini_rerun import Cli
from src.core.speech.adapters import ASRResponseError
from src.core.speech.local import chunks,diarization,runtime

ENGINE='local/whisper-large-v3-turbo'
OTHER={'provider_options':{'local':{'diarizer':'nemotron-3'}}}


class LocalCli(Cli):
    engine=ENGINE

    def setUp(self):
        super().setUp()
        self.recognised=[]
        for patcher in (patch.object(runtime,'ready',return_value={'model':'m'}),patch.object(runtime,'run_worker',self.worker),
                        patch.object(runtime,'worker_limit',return_value=7),patch.object(diarization,'decode_audio'),
                        patch.object(chunks,'quiet_chunks',return_value=[])):
            patcher.start();self.addCleanup(patcher.stop)

    def worker(self,name,argv,request,timeout=None):
        self.recognised.append(request['language'])
        return {'text':' one two','language':'ko',
                'words':[{'word':' one','start':0.1,'end':0.5},{'word':' two','start':1.0,'end':1.4}]}

    def status(self):
        with sqlite3.connect(self.config.DB_PATH) as db:
            return db.execute('SELECT status,transcription_completed FROM transcription_jobs').fetchone()


class LocalRerunTests(LocalCli):
    def test_a_failed_speaker_step_keeps_the_transcript_and_a_rerun_repeats_only_it(self):
        self.found=RuntimeError('diarizer died')
        with self.assertRaisesRegex(ASRResponseError,'diarizer died.*transcript is saved.*run the same command again'):
            self.run_cli()
        self.assertNotIn(self.status()[0],('completed','partial'))
        self.found=None;self.run_cli()
        self.assertEqual((len(self.recognised),len(self.runs),self.status()[0]),(1,2,'completed'))
        self.assertIn('화자 2',self.saved()[0])

    def test_a_failure_after_force_is_repeated_without_recognising_a_third_time(self):
        self.run_cli()
        self.found=RuntimeError('diarizer died')
        with self.assertRaisesRegex(ASRResponseError,'again without --force'):self.run_cli('--force')
        self.assertNotEqual(self.status()[0],'completed')
        self.found=None;self.runs.clear();self.run_cli()
        self.assertEqual((len(self.recognised),len(self.runs),self.status()[0]),(2,1,'completed'))

    def test_changing_the_diarizer_or_turning_it_off_does_not_recognise_again(self):
        self.run_cli()
        for options in (OTHER,{'provider_options':None,'diarize':False},
                        {'provider_options':{'local':{'overlap_min_seconds':1.0}}}):
            self.options=options;self.run_cli()
            self.assertEqual(self.status()[0],'completed')
        self.run_cli()                                              # nothing changed: nothing to do
        self.assertEqual((len(self.recognised),self.runs),(1,['community-1','nemotron-3','community-1']))
        self.assertIn('화자 2',self.saved()[0])

    def test_the_language_of_the_saved_transcript_is_kept_when_only_speakers_change(self):
        self.run_cli('--language','ko')
        self.options=OTHER;self.run_cli()
        self.assertEqual((self.recognised,self.saved()[1]['language']),(['ko'],'ko'))

    def test_another_engine_build_is_not_run_unasked_for_a_speaker_change(self):
        self.run_cli();before=self.saved()[0]
        self.options=OTHER
        with patch.object(runtime,'result_fingerprint',return_value='updated'):said=self.run_cli()
        self.assertIn('--force',said)
        self.assertEqual((len(self.recognised),self.saved()[0],self.status()[0]),(1,before,'completed'))

    def test_the_two_keys_hold_their_own_settings(self):
        self.options={'provider_options':{'local':{'diarizer':'community-1','num_speakers':2}}};self.run_cli()
        key,=self.config.TRANSCRIPT_PATH.glob('.asr-cache/*/source.json')
        recogniser=key.read_text(encoding='utf-8')
        for setting in ('diariz','num_speakers','community-1'):self.assertNotIn(setting,recogniser)
        saved=json.loads((key.parent/'0.json').read_text(encoding='utf-8'))
        self.assertTrue(all('speaker_id' not in word and 'speaker' not in word for word in saved['words']))

    def test_repair_keeps_the_speakers_and_reports_a_failed_step(self):
        self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET url=?',(str(self.audio),))
        text,record,status=self.repair()
        self.assertEqual((record['issues'],status),([],'completed'));self.assertIn('chunk0/',text)
        next(self.config.TRANSCRIPT_PATH.glob('.asr-cache/*/local-speakers.json')).unlink()
        text,record,status=self.repair()
        self.assertEqual(([i['code'] for i in record['issues']],record['speakers'],status),(['diarization_missing'],'pending','partial'))


if __name__=='__main__':unittest.main()
