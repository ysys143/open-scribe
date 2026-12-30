"""What a run says about a request still recorded as waiting must fit its state, or following it pays twice."""
import contextlib,io,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

import test_daglo as D
from src.core.speech import daglo
from src.core.speech.checkpoint import ASRResponseError,file_sha


def stop(*args,**kwargs):raise KeyboardInterrupt()


class DagloState(D.Case):
    cli=D.CliTests.cli

    def waiting(self,run,*extra):
        self.api.statuses=['transcribing']*5000
        with self.assertRaises(ASRResponseError):run(*extra,settings={'request_timeout_seconds':1})
        self.api.statuses=[]

    def uploads(self):return len(self.api.uploads)

    def test_the_advice_names_the_language_of_the_waiting_request(self):
        run,_,_=self.cli();run();self.waiting(run,'--language','en','--force')
        self.assertIn('--force --language en',run())
        run('--force','--language','en');self.assertEqual(self.uploads(),2)

    def test_a_refused_file_is_not_said_to_resume(self):
        run,_,_=self.cli();run()
        self.api.statuses=['file_error']
        with self.assertRaises(ASRResponseError):run('--force')
        said=run()
        self.assertIn('--force --discard-pending',said);self.assertNotIn('이어받',said)

    def test_a_run_that_takes_up_the_waiting_request_itself_advises_nothing(self):
        run,_,_=self.cli();run();self.waiting(run,'--language','en','--force')
        said=run('--language','en')
        self.assertEqual(self.uploads(),2);self.assertNotIn('--force',said)

    def test_a_response_stored_before_the_request_was_cleared_needs_no_force(self):
        run,_,_=self.cli();run()
        with patch.object(daglo.DagloAdapter,'finish',stop),self.assertRaises(KeyboardInterrupt):run('--force')
        said=run()
        self.assertNotIn('--force',said);self.assertEqual(self.uploads(),2)


class SonioxState(unittest.TestCase):
    """A completed job with a request left behind; nothing is sent by the plain run."""
    def run_cli(self,pending,response=None):
        from src.core.config.settings import Config
        from src.core.presentation.cli import create_argument_parser,process_single_video
        from src.core.runtime.database import TranscriptionDatabase
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        folder=Path(temporary.name);audio=folder/'meeting.wav';D.recording(audio);model='soniox/stt-async-v6'
        config=type('TestConfig',(Config,),{'DB_PATH':folder/'jobs.db','TRANSCRIPT_PATH':folder/'out',
            'AUDIO_PATH':folder/'audio','VIDEO_PATH':folder/'video','TEMP_PATH':folder/'tmp'})()
        config.TRANSCRIPT_PATH.mkdir();saved=config.TRANSCRIPT_PATH/'meeting.txt';saved.write_text('old')
        database=TranscriptionDatabase(config.DB_PATH)
        job=database.create_job('local_meeting',str(audio),'meeting',model)
        database.update_transcription_status(job,True,str(saved));database.update_job_status(job,'completed',str(saved))
        cache=config.TRANSCRIPT_PATH/'.asr-cache/key';cache.mkdir(parents=True)
        (cache/'source.json').write_text(json.dumps({'source_sha256':file_sha(audio),'contract':{'model':model}}))
        (cache/'pending.json').write_text(json.dumps(pending))
        if response:(cache/'0.json').write_text(json.dumps(response))
        args=create_argument_parser().parse_args([str(audio),'--engine',model,'--no-summary','--no-translate','--no-downloads'])
        with patch('src.core.presentation.cli.notion.is_configured',return_value=False),contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertTrue(process_single_video(args.input,args,config))
        return said.getvalue()

    def test_with_only_the_upload_recorded_force_alone_goes_on(self):
        said=self.run_cli({'file_id':'f1'})
        self.assertIn('--force',said);self.assertNotIn('--discard-pending',said)

    def test_a_response_already_stored_is_taken_up_offline(self):
        said=self.run_cli({'file_id':'f1','transcription_id':'t1'},{'transcription_id':'t1','tokens':[]})
        self.assertIn('scr repair 1',said);self.assertNotIn('--force',said)


if __name__=='__main__':unittest.main()
