"""The language of an interrupted Daglo run is recorded with its response."""
import unittest
from unittest.mock import patch

import test_daglo as D


def stop(*args,**kwargs):raise KeyboardInterrupt()


class ForcedInAnotherLanguage(D.Case):
    cli=D.CliTests.cli

    def uploads(self):return len(self.api.uploads)

    def test_a_forced_run_in_another_language_is_finished_in_that_language(self):
        run,_,text=self.cli();run()
        self.api.words=[{**w,'word':w['word'].replace('안녕','새안녕')} for w in D.WORDS]
        with patch('src.core.speech.adapters.assemble',stop),self.assertRaises(KeyboardInterrupt):run('--language','en','--force')
        said=run()
        self.assertIn('새안녕',text.read_text(encoding='utf-8'));self.assertEqual(self.uploads(),2)
        self.assertNotIn('--force',said)


if __name__=='__main__':unittest.main()
