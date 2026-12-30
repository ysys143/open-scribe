"""The default speech engine: what a run without --engine or a configured model uses, and what it says without a key."""
import json,os,subprocess,sys,tempfile,unittest,wave
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
DEFAULT='soniox/stt-async-v6'


class DefaultEngineTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);self.folder=Path(folder.name)

    def settings(self,patch_values):
        path=self.folder/'settings.json'
        path.write_text(json.dumps({'version':1,'paths':{'data':str(self.folder/'data'),'cache':str(self.folder/'cache')},
                                    **patch_values}))
        environment={k:v for k,v in os.environ.items() if not k.endswith('_API_KEY')}
        return patch.dict(os.environ,{**environment,'OPEN_SCRIBE_SETTINGS':str(path)},clear=True)

    def test_every_place_that_names_the_default_agrees(self):
        from src.core.config.document import defaults
        from src.core.providers import models
        self.assertEqual(defaults()['stages']['asr']['model'],DEFAULT)
        self.assertEqual(json.loads((ROOT/'settings.example.json').read_text())['stages']['asr']['model'],DEFAULT)
        with patch.object(models,'settings',return_value={}):self.assertEqual(models.model('asr'),DEFAULT)
        with self.settings({}):self.assertEqual(models.model('asr'),DEFAULT)

    def test_it_runs_with_its_own_provider_and_separates_speakers(self):
        from src.core.config.document import defaults
        from src.core.speech.adapters import policy
        asr=defaults()['stages']['asr']
        _,provider,speakers=policy(asr['model'],asr['options'],asr['provider'])
        self.assertEqual((provider,speakers),('soniox',True))

    def test_a_configured_model_is_kept(self):
        from src.core.providers import models
        with self.settings({'stages':{'asr':{'model':'openai/gpt-transcribe'}}}):
            self.assertEqual(models.model('asr'),'openai/gpt-transcribe')

    def test_without_its_key_the_run_names_the_key(self):
        # A process of its own: the command reads its settings once, when it starts.
        audio=self.folder/'talk.wav'
        with wave.open(str(audio),'wb') as out:out.setparams((1,2,16000,0,'NONE',''));out.writeframes(b'\0\0'*16000)
        with self.settings({'output':{'downloads':False},'stages':{'summary':{'enabled':False}}}):
            done=subprocess.run([sys.executable,'-B',str(ROOT/'main.py'),str(audio)],capture_output=True,text=True,timeout=60)
        said=done.stdout+done.stderr
        self.assertNotEqual(done.returncode,0,said)
        self.assertIn(DEFAULT+' is not available',said);self.assertIn('providers.soniox.api_key_file',said)
        self.assertIn('SONIOX_API_KEY',said)


if __name__=='__main__':unittest.main()
