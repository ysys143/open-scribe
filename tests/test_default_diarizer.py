"""community-1 is the local diarizer unless another is chosen. Installs and models are mocked."""
import contextlib,io,json,os,subprocess,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

from test_local_rerun import LocalCli
from src.core.speech.local import cli as local_cli,diarization,runtime
from src.core.speech.local.engines import DIARIZATION_CHECKPOINT,NEMOTRON_CHECKPOINT

NEMOTRON={'provider_options':{'local':{'diarizer':'nemotron-3'}}}


class SetupTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.fetched=[];self.gated=False

        def snapshot(python,repository,revision):
            if self.gated:raise subprocess.CalledProcessError(1,'fetch')
            self.fetched.append(repository)
        for patcher in (patch.dict(os.environ,{'OPEN_SCRIBE_LOCAL_HOME':temporary.name}),
                        patch.object(runtime,'_python_environment',return_value='py'),
                        patch.object(runtime,'_snapshot',snapshot),patch.object(diarization.shutil,'which',return_value='/ffmpeg')):
            patcher.start();self.addCleanup(patcher.stop)

    def scr(self,*argv):
        out,err=io.StringIO(),io.StringIO()
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):code=local_cli.main(list(argv))
        return code,out.getvalue()+err.getvalue()

    def test_community_1_is_the_default_and_setup_installs_it(self):
        self.assertEqual(diarization.diarization_options({})['diarizer'],'community-1')
        self.assertEqual(self.scr('setup','diarize')[0],0)
        self.assertEqual(self.fetched,[DIARIZATION_CHECKPOINT])
        diarization.check_diarization({})

    def test_nemotron_has_its_own_setup_name(self):
        self.assertEqual(self.scr('setup','diarize-nemotron-3')[0],0)
        self.assertEqual(self.fetched,[NEMOTRON_CHECKPOINT])
        diarization.check_diarization(NEMOTRON)

    def test_a_refused_download_says_what_to_do_and_leaves_nothing_ready(self):
        self.gated=True
        code,said=self.scr('setup','diarize')
        self.assertEqual(code,1)
        for needed in ('https://huggingface.co/pyannote/speaker-diarization-community-1','accept','HF_TOKEN',
                       'scr local setup diarize','--from','nemotron-3'):
            self.assertIn(needed,said)
        with self.assertRaises(runtime.LocalRuntimeError):runtime.ready(runtime.DIARIZE)
        self.assertIn('diarize\trun: scr local setup diarize\n',self.scr('status')[1])

    def test_with_only_nemotron_installed_both_ways_out_are_named(self):
        self.scr('setup','diarize-nemotron-3')
        with self.assertRaisesRegex(runtime.LocalRuntimeError,
                                    r'(?s)scr local setup diarize.*provider_options.local.diarizer.*nemotron-3'):
            diarization.check_diarization({})

    def test_choosing_nemotron_warns_about_eight_speakers(self):
        with tempfile.TemporaryDirectory() as temporary:
            audio=Path(temporary)/'a.wav';audio.write_bytes(b'x')
            said=io.StringIO()
            with patch.object(diarization,'check_diarization',return_value=diarization.diarization_options(NEMOTRON)), \
                 patch.object(diarization,'_worker_result',return_value={'turns':[]}),contextlib.redirect_stdout(said):
                diarization.diarize(audio,NEMOTRON,cache_dir=temporary)
        self.assertRegex(said.getvalue(),r'\[WARN\].*at most 8 speakers')


class OldDefaultTests(LocalCli):
    """A job whose speakers were made by the former default is not redone just because the default moved."""
    def test_the_job_is_left_alone_and_says_how_to_redo_it(self):
        with patch.dict(diarization.DEFAULTS,{'diarizer':'nemotron-3'}):self.run_cli()
        before=self.saved()[0];self.runs.clear()
        said=self.run_cli()
        self.assertEqual((self.runs,self.saved()[0],len(self.recognised)),([],before,1))
        self.assertRegex(said,'nemotron-3.*community-1.*provider_options.local.diarizer')
        self.options={'provider_options':{'local':{'diarizer':'community-1'}}};self.run_cli()
        self.assertEqual((self.runs,len(self.recognised)),(['community-1'],1))

    def test_turning_speakers_off_still_applies_to_such_a_job(self):
        with patch.dict(diarization.DEFAULTS,{'diarizer':'nemotron-3'}):self.run_cli()
        self.options={'provider_options':None,'diarize':False};self.run_cli()
        self.assertNotIn('화자',self.saved()[0])


if __name__=='__main__':unittest.main()
