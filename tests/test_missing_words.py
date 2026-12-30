"""Daglo text without word times is recorded by the request flow itself, once."""
import unittest
from unittest.mock import patch

import test_daglo as D
from src.core.speech import daglo


class MissingWords(D.Case):
    def test_the_request_flow_records_it_once_and_repair_agrees(self):
        real=daglo._tokens
        extra={'text':' 남은 글','speaker':None,'start_ms':None,'end_ms':None,'mismatch':True}
        with patch.object(daglo,'_tokens',side_effect=lambda results:real(results)+[dict(extra)]):
            result=self.run_request()
            self.assertEqual([i['code'] for i in result.asr_issues],['word_annotations_mismatch'])
            self.assertEqual(self.output.getvalue().count('without word times'),1)


if __name__=='__main__':unittest.main()
