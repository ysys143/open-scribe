"""A request still waiting at the service is mentioned when a run ends on the older transcript."""
import unittest

import test_daglo as D
from src.core.speech.checkpoint import ASRResponseError


class WaitingResultIsMentioned(D.Case):
    cli=D.CliTests.cli
    def test_the_plain_run_after_a_stopped_force_says_a_result_is_waiting(self):
        run,_,_=self.cli()
        run()
        self.api.statuses=['transcribing']*5000
        with self.assertRaises(ASRResponseError):run('--force',settings={'request_timeout_seconds':1})
        self.api.statuses=[]
        said=run()
        self.assertRegex(said,r'\[WARN\].*rid2.*끝나지 않은.*--force');self.assertEqual(len(self.api.uploads),2)
        run('--force');self.assertEqual(len(self.api.uploads),2)     # resumed, not sent again
        self.assertNotIn('끝나지 않은',run())


if __name__=='__main__':unittest.main()
