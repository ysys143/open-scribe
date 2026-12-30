"""A Daglo request left unfinished is waited for or stops the run; it is never paid for twice unasked."""
import unittest
from unittest.mock import patch

import test_daglo as D
from src.core.speech.checkpoint import ASRResponseError

LOCAL={'provider_options':{'daglo':{'diarizer':'local'}}}


class AnotherSpeakerChoiceWhilePending(D.Case):
    def run_local(self,options,**extra):
        with patch('src.core.speech.local.diarization.check_diarization',side_effect=lambda options:{}), \
             patch('src.core.speech.local.diarization.diarize',return_value=D.LocalSpeakerTests.FOUND):
            return self.run_request(options,**extra)

    def leave_pending(self):
        self.api.statuses=['transcribing']*5000
        with self.assertRaises(ASRResponseError):self.run_request({'request_timeout_seconds':1})
        self.api.statuses=[]

    def test_switching_to_local_or_off_resumes_it(self):
        for options,extra in ((LOCAL,{}),({},{'diarize':False})):
            self.setUp();self.leave_pending()
            result=self.run_local(options,**extra)
            self.assertEqual(len(self.api.uploads),1)
            self.assertIn('Resuming Daglo request',self.output.getvalue());self.assertIn('안녕',result)

    def test_an_unknown_outcome_stops_until_told_to_discard_it(self):
        self.api.answers['upload']=['drop']
        with self.assertRaises(ASRResponseError):self.run_request()
        with self.assertRaisesRegex(ASRResponseError,'unknown outcome'):self.run_request(diarize=False)
        self.assertEqual(len(self.api.uploads),1)
        self.run_request(diarize=False,discard_pending=True);self.assertEqual(len(self.api.uploads),2)


if __name__=='__main__':unittest.main()
