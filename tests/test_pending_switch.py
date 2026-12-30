"""A Gemini job still running when the speaker choice changes is waited for, not paid for twice."""
import unittest

from test_gemini_rerun import Cli,LOCAL
from src.core.speech.adapters import ASRResponseError


class PendingThenAnotherChoice(Cli):
    def leave_pending(self):
        self.api.statuses=['in_progress']*3000;self.options={'provider_options':None,'request_timeout_seconds':1}
        with self.assertRaises(ASRResponseError):self.run_cli()
        self.api.statuses=[]

    def test_switching_to_local_resumes_the_pending_job_and_uses_its_words(self):
        self.leave_pending()
        self.options={'provider_options':LOCAL,'request_timeout_seconds':1};said=self.run_cli()
        self.assertIn('Resuming Gemini interaction',said)
        self.assertEqual((self.creates(),len(self.runs),self.saved()[2]),(1,1,'completed'))
        # What was paid for is kept under the request that made it.
        self.options={'provider_options':None};self.run_cli('--force')
        self.assertEqual(self.creates(),2)

    def test_turning_speakers_off_resumes_it_too(self):
        self.leave_pending()
        self.options={'provider_options':None,'diarize':False};self.run_cli()
        self.assertNotIn('화자',self.saved()[0]);self.assertEqual(self.creates(),1)

    def test_discard_pending_still_sends_again(self):
        self.leave_pending()
        self.options={'provider_options':LOCAL};self.run_cli('--discard-pending')
        self.assertEqual(self.creates(),2)


if __name__=='__main__':unittest.main()
