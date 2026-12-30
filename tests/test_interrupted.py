"""A paid or slow response stored just before a run stops must be the one the next run uses."""
import unittest

from test_gemini_rerun import Cli,LOCAL
from test_local_rerun import LocalCli


class GeminiInterrupted(Cli):
    def test_a_forced_run_stopped_in_the_speaker_step_is_not_buried(self):
        self.options={'provider_options':LOCAL};self.run_cli()
        for stop in (KeyboardInterrupt(),SystemExit(143)):
            self.found=stop
            with self.assertRaises(type(stop)):self.run_cli('--force')
            self.found=None;self.runs.clear();paid=self.creates()
            self.run_cli()
            self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(paid,1,'completed'))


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

    def test_the_state_is_on_disk_before_the_speaker_step_starts(self):
        """So that even a killed process leaves it: nothing after this point has to run."""
        self.run_cli()
        seen=[]
        def look(*args,**kwargs):
            seen.append(self.saved()[1].get('speakers'));return self.TURNS
        from unittest.mock import patch
        from src.core.speech.local import diarization
        with patch.object(diarization,'diarize',side_effect=look):self.run_cli('--force')
        self.assertEqual(seen,['pending'])
        self.assertNotEqual(self.saved()[1]['speakers'],'pending')


if __name__=='__main__':unittest.main()
