"""Behaviour that mutation checks found no other test holding."""
import json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

from test_gemini_rerun import Cli,LOCAL,NotionCli
from test_local_review import Folder,write_wav
from test_local_rerun import LocalCli,OTHER
from src.core.presentation.cli import back_up
from src.core.speech.local import adapter,chunks
from src.core.speech.local.engines import ENGINES


class Backups(unittest.TestCase):
    def test_a_copy_that_was_edited_is_not_written_over(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'a.txt';path.write_text('x')
            first=back_up([path])[0][1];first.write_text('edited copy')
            second=back_up([path])[0][1]
            self.assertNotEqual(first,second)
            self.assertEqual((first.read_text(),second.read_text()),('edited copy','x'))


class UnchangedCopies(Cli):
    def test_no_copy_stays_for_a_file_the_rerun_did_not_change(self):
        self.run_cli();summary=self.config.TRANSCRIPT_PATH/'meeting_summary.txt';summary.write_text('kept')
        self.options={'provider_options':None,'diarize':False};self.run_cli()
        self.assertEqual(list(self.config.TRANSCRIPT_PATH.glob('meeting_summary_before_*')),[])


class ForcedAfterSpeakerChange(NotionCli):
    def test_force_lets_notion_be_tried_again(self):
        self.change_speakers()
        before=len(self.saves)
        self.run_cli('--force')
        self.assertEqual(len(self.saves),before+1)


class SavedLanguage(LocalCli):
    def test_it_finds_the_saved_recognition_for_the_speaker_step(self):
        self.run_cli('--language','ko')
        self.options=OTHER;self.run_cli()
        self.assertEqual((len(self.recognised),self.runs),(1,['community-1','nemotron-3']))


class NewRecognition(LocalCli):
    def test_speakers_of_the_earlier_one_are_not_put_on_it(self):
        self.run_cli()
        self.found=RuntimeError('diarizer died')
        with self.assertRaises(Exception):self.run_cli('--force')
        self.assertEqual(list(self.config.TRANSCRIPT_PATH.glob('.asr-cache/*/local-speakers.json')),[])


class RepairWithoutSpeakers(LocalCli):
    def test_repair_after_turning_them_off_adds_none(self):
        self.run_cli()
        self.options={'provider_options':None,'diarize':False};self.run_cli()
        with sqlite3.connect(self.config.DB_PATH) as db:db.execute('UPDATE transcription_jobs SET url=?',(str(self.audio),))
        text,record,status=self.repair()
        self.assertNotIn('chunk0/',text);self.assertEqual((record['issues'],status),([],'completed'))


class ShortTail(Folder):
    def test_the_cohere_request_has_no_tiny_last_piece(self):
        write_wav(self.root/'a.wav',1)
        with patch.object(chunks,'quiet_chunks',return_value=[[0,150],[150,160]]):
            request=adapter.LocalAdapter().worker_request(ENGINES['local/cohere-transcribe-2'],{},self.root/'a.wav','ko')
        self.assertEqual(request['chunks'],[[0,160]])


if __name__=='__main__':unittest.main()
