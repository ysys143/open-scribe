"""A paid or slow response stored just before a run stops must be the one the next run uses."""
import sqlite3,unittest
from unittest.mock import patch

from test_gemini_rerun import Cli,LOCAL
from test_local_rerun import LocalCli
from src.core.speech.checkpoint import Checkpoint


class GeminiInterrupted(Cli):
    def test_a_forced_run_stopped_in_the_speaker_step_is_not_buried(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        for stop in (KeyboardInterrupt(),SystemExit(143)):
            self.found=stop
            with self.assertRaises(type(stop)):self.run_cli('--force')
            self.found=None;self.runs.clear();paid=self.creates()
            self.run_cli()
            self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(paid,1,'completed'))


class AfterInterruption(Cli):
    """What the plain rerun says, and what survives a kill around the moment the response is stored."""
    def interrupt(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:
            db.execute("UPDATE transcription_jobs SET summary='old',summary_completed=1")
        (self.config.TRANSCRIPT_PATH/'.notion_job_1.json').write_text('{}')
        self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli('--force')
        self.found=None

    def test_it_says_a_new_transcript_is_finished_and_what_is_still_old(self):
        self.interrupt();self.notion=True
        said=self.run_cli()
        self.assertNotIn('화자 설정이 바뀌어',said);self.assertNotIn('이전 화자 표시',said)
        self.assertIn('새 전사를 마무리',said)
        for needed in ('요약','Notion 페이지','이전 전사 기준','--force --summary','.notion_job_1.json'):self.assertIn(needed,said)
        self.assertNotIn('SRT',said)                           # there never was one

    def test_the_note_is_written_before_the_response(self):
        self.run_cli();seen=[]
        write=Checkpoint.write
        def look(cache,index,data):
            seen.append('pending' in self.saved()[1]);write(cache,index,data)
        with patch.object(Checkpoint,'write',look):self.run_cli('--force')
        self.assertEqual(seen,[True])
        self.assertNotIn('pending',self.saved()[1])

    def test_a_note_whose_response_was_never_stored_is_ignored(self):
        self.options={'provider_options':LOCAL};self.run_cli();before=self.saved()[0]
        def killed(cache,index,data):raise KeyboardInterrupt()
        # The mock gives each request its own id, as the service does.
        with patch.object(Checkpoint,'write',killed),self.assertRaises(KeyboardInterrupt):self.run_cli('--force')
        self.runs.clear();self.run_cli()
        self.assertEqual((self.runs,self.saved()[0],self.ok),([],before,True))


class LocalInterrupted(LocalCli):
    def worker(self,name,argv,request,timeout=None):
        self.recognised.append(request['language']);text=f' take{len(self.recognised)}'
        return {'text':text,'language':request['language'],'words':[{'word':text,'start':0.1,'end':0.5}]}

    def test_the_next_run_uses_the_new_recognition_in_its_language(self):
        self.run_cli('--language','ko')
        self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli('--force','--language','en')
        self.found=None;self.run_cli()
        self.assertIn('take2',self.saved()[0])
        self.assertEqual((len(self.recognised),self.saved()[1]['language'],self.saved()[2]),(2,'en','completed'))

    def test_a_forced_run_without_a_language_does_not_go_back_to_the_old_one(self):
        self.run_cli('--language','ko')
        self.found=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):self.run_cli('--force')
        self.found=None;self.run_cli()
        self.assertIn('take2',self.saved()[0])
        self.assertEqual((self.recognised,self.saved()[1].get('language')),(['ko',None],None))

    def test_the_state_is_on_disk_before_the_speaker_step_starts(self):
        """So that even a killed process leaves it: nothing after this point has to run."""
        self.run_cli()
        seen=[]
        def look(*args,**kwargs):
            seen.append('pending' in self.saved()[1]);return self.TURNS
        from src.core.speech.local import diarization
        with patch.object(diarization,'diarize',side_effect=look):self.run_cli('--force')
        self.assertEqual(seen,[True])
        self.assertNotIn('pending',self.saved()[1])


if __name__=='__main__':unittest.main()
