"""A recording transcribed under the former default engine, run again after the default changed."""
import contextlib,io,json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from src.core.config.document import defaults,validate
from src.core.config.settings import Config
from src.core.presentation import cli
from src.core.providers import models
from src.core.speech.checkpoint import ASRResult
from src.core.speech.transcribers.modern import ModernTranscriber
from tests.test_local_review import write_wav
OLD='openai/gpt-transcribe';NEW='soniox/stt-async-v6'


class DefaultChangeTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);root=Path(folder.name)
        self.audio=root/'talk.wav';write_wav(self.audio,1);self.paid=[];self.issues=[]
        self.config=type('C',(Config,),{'DB_PATH':root/'j.db','TRANSCRIPT_PATH':root/'out','AUDIO_PATH':root/'a',
                                        'VIDEO_PATH':root/'v','TEMP_PATH':root/'t'})()
        self.config.TRANSCRIPT_PATH.mkdir();self.text=self.config.TRANSCRIPT_PATH/'talk.txt'
        test=self
        def transcribe(self,path,**kwargs):
            test.paid.append(self.selected);result=ASRResult('words of '+self.selected);result.asr_issues=list(test.issues);return result
        for p in (patch.object(ModernTranscriber,'transcribe',transcribe),patch.object(ModernTranscriber,'is_available',lambda s:True),
                  patch.object(models,'settings',return_value=defaults()),patch.object(cli.Config,'ENGINE',NEW),
                  patch('src.core.presentation.cli.notion.is_configured',return_value=False)):
            p.start();self.addCleanup(p.stop)

    def run_cli(self,*more):
        args=cli.create_argument_parser().parse_args([str(self.audio),'--no-summary','--no-translate','--no-downloads',*more])
        output=io.StringIO()
        with contextlib.redirect_stdout(output):self.ok=cli.process_single_video(str(self.audio),args,self.config)
        self.assertEqual(args.engine,more[more.index('--engine')+1] if '--engine' in more else NEW)
        return output.getvalue()

    def kept(self):return [p.read_text() for p in self.config.TRANSCRIPT_PATH.glob('talk_before_*.txt')]

    def test_the_saved_transcript_is_used_and_nothing_is_paid(self):
        self.run_cli('--engine',OLD);self.text.write_text(self.text.read_text()+' edited')
        said=self.run_cli()
        self.assertEqual(self.paid,[OLD]);self.assertIn('edited',self.text.read_text())
        self.assertIn(OLD,said);self.assertIn('--engine '+NEW,said);self.assertTrue(self.ok)

    def test_a_partial_transcript_is_not_replaced_either(self):
        self.issues=[{'code':'empty_asr_response'}];self.run_cli('--engine',OLD);before=self.text.read_text();self.issues=[]
        self.run_cli()
        self.assertNotIn(NEW,self.paid);self.assertEqual(self.text.read_text(),before)

    def test_naming_the_new_engine_transcribes_and_keeps_the_former_files(self):
        self.run_cli('--engine',OLD);self.text.write_text(self.text.read_text()+' edited')
        self.run_cli('--engine',NEW)
        self.assertEqual(self.paid,[OLD,NEW]);self.assertIn(NEW,self.text.read_text())
        self.assertEqual(len(self.kept()),1);self.assertIn('edited',self.kept()[0])
        self.run_cli();self.assertEqual(self.paid,[OLD,NEW])

    def test_force_uses_the_default_and_keeps_the_former_files(self):
        self.run_cli('--engine',OLD);self.run_cli('--force')
        self.assertEqual(self.paid,[OLD,NEW]);self.assertIn(OLD,self.kept()[0])

    def test_a_missing_file_or_a_new_recording_uses_the_default(self):
        self.run_cli('--engine',OLD);self.text.unlink();self.run_cli()
        self.assertEqual(self.paid,[OLD,NEW])

    def test_the_former_files_are_kept_when_a_repair_moved_the_job_to_another_file(self):
        self.run_cli('--engine',OLD);self.text.write_text('edited by hand')
        moved=self.config.TRANSCRIPT_PATH/'talk_job1_diarized.txt';moved.write_text('repaired')
        with contextlib.closing(sqlite3.connect(self.config.DB_PATH)) as db,db:
            db.execute('update transcription_jobs set transcript_path=?',(str(moved),))
        self.run_cli('--engine',NEW)
        self.assertEqual(self.kept(),['edited by hand'])

    def test_captions_do_not_stand_in_for_a_transcription(self):
        self.run_cli('--engine',OLD)
        with contextlib.closing(sqlite3.connect(self.config.DB_PATH)) as db,db:
            db.execute("update transcription_jobs set engine='youtube-transcript-api'")
        self.run_cli();self.assertEqual(self.paid,[OLD,NEW])

    def test_another_recording_of_the_same_name_is_transcribed_and_the_first_text_kept(self):
        self.run_cli('--engine',OLD);first=self.audio
        self.audio=first.parent/'other'/'talk.wav';self.audio.parent.mkdir();write_wav(self.audio,1)
        self.run_cli();self.assertEqual(self.paid,[OLD,NEW]);self.assertIn(OLD,self.kept()[0])

    def store_response(self,model='gpt-transcribe'):
        from src.core.speech.checkpoint import file_sha
        folder=self.config.TRANSCRIPT_PATH/'.asr-cache/x';folder.mkdir(parents=True)
        (folder/'source.json').write_text(json.dumps({'source_sha256':file_sha(self.audio),'contract':{'model':model}}))

    def test_a_moved_file_is_the_same_recording(self):
        self.run_cli('--engine',OLD);self.store_response()
        moved=self.audio.parent/'moved'/'talk.wav';moved.parent.mkdir();self.audio.rename(moved);self.audio=moved
        self.run_cli();self.assertEqual(self.paid,[OLD])

    def test_a_relative_path_from_another_folder_is_the_same_recording(self):
        self.run_cli('--engine',OLD);self.store_response()
        with contextlib.closing(sqlite3.connect(self.config.DB_PATH)) as db,db:db.execute("update transcription_jobs set url='talk.wav'")
        self.run_cli();self.assertEqual(self.paid,[OLD])

    def test_other_content_under_the_same_name_is_said_before_it_is_transcribed(self):
        self.run_cli('--engine',OLD);self.store_response();first=self.audio
        self.audio=first.parent/'other'/'talk.wav';self.audio.parent.mkdir();write_wav(self.audio,2)
        said=self.run_cli();self.assertEqual(self.paid,[OLD,NEW]);self.assertIn('같은 이름의 녹음',said)
        said=self.run_cli();self.assertEqual(self.paid,[OLD,NEW]);self.assertNotIn('새로 전사합니다',said)   # already done

    def test_a_request_already_sent_to_the_default_engine_is_taken_up(self):
        self.run_cli('--engine',OLD)
        with patch.object(ModernTranscriber,'transcribe',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):
            self.run_cli('--engine',NEW)
        self.run_cli();self.assertEqual(self.paid,[OLD])
        with patch.object(cli,'waiting_request',return_value={'transcription_id':'t'}),patch.object(cli,'warn_waiting'):self.run_cli()
        self.assertEqual(self.paid,[OLD,NEW])

    def test_the_engine_that_wrote_last_is_the_one_used(self):
        third='nvidia/nemotron-3.5-transcribe'
        self.run_cli('--engine',OLD);self.run_cli('--engine',third)
        with contextlib.closing(sqlite3.connect(self.config.DB_PATH)) as db,db:
            db.execute("update transcription_jobs set updated_at='2030-01-01' where engine=?",(OLD,))
        self.assertIn('이미 '+OLD,self.run_cli())

    def test_settings_that_only_name_the_former_provider_keep_its_model(self):
        for provider in ('openai','openrouter'):
            made=validate({'stages':{'asr':{'provider':provider}}},Path('/x/settings.json'))['stages']['asr']
            self.assertEqual((made['provider'],made['model']),(provider,OLD))
        for other in ({},{'provider':'auto'},{'options':{'diarize':False}}):
            self.assertEqual(validate({'stages':{'asr':other}},Path('/x/settings.json'))['stages']['asr']['model'],NEW)

    def test_a_missing_openai_key_names_both_ways(self):
        with patch('src.core.speech.transcribers.modern.credential',return_value=None),patch.object(models,'credential',return_value=None):
            said=ModernTranscriber(None,OLD).missing_key()
        self.assertIn('OPENROUTER_API_KEY',said);self.assertIn('OPENAI_API_KEY',said)


if __name__=='__main__':unittest.main()
