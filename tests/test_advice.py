"""What a run says when it leaves something undone, and which files it copies before writing."""
import sqlite3,unittest
from unittest.mock import patch

from test_gemini_rerun import Cli,LOCAL
from src.core.speech.local.adapter import warning_text


class StoppedForPayment(Cli):
    def stop(self,*extra):
        self.stored_without_labels()
        self.options={'provider_options':LOCAL};self.run_cli()
        self.options={'provider_options':None}
        with patch('src.core.presentation.cli.generate_summary') as summary:said=self.run_cli(*extra)
        summary.assert_not_called()
        return said

    def test_a_summary_asked_for_along_with_it_is_said_not_to_have_run(self):
        said=self.stop('--summary')
        self.assertRegex(said,r'\[WARN\].*요약.*하지 않았습니다');self.assertFalse(self.ok)
        with sqlite3.connect(self.config.DB_PATH) as db:
            self.assertEqual(db.execute('SELECT status FROM transcription_jobs').fetchone(),('completed',))

    def test_with_nothing_else_asked_it_still_ends_well(self):
        said=self.stop()
        self.assertNotIn('하지 않았습니다',said);self.assertTrue(self.ok)


class FailedPieceWarning(unittest.TestCase):
    def test_it_says_how_to_try_again(self):
        self.assertIn('--force',warning_text('local/whisper-large-v3-turbo',{'code':'untranscribed_segment','start':0,'end':9}))


class Copies(Cli):
    def test_the_status_record_is_not_copied(self):
        self.run_cli();self.options={'provider_options':None,'diarize':False};self.run_cli()
        out=self.config.TRANSCRIPT_PATH
        self.assertTrue(list(out.glob('meeting_before_*.txt')))
        self.assertEqual(list(out.glob('*_asr_status_before_*')),[])


if __name__=='__main__':unittest.main()
