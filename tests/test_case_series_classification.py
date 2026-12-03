import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'scripts/screening/classify_case_series_fulltext.py'
spec = importlib.util.spec_from_file_location('case_series_classifier', MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ClassificationTest(unittest.TestCase):
    def test_classification_and_invalid_output(self):
        raw = json.dumps({'category': 'A', 'reason': '对应'})
        self.assertEqual(m.parse_response(raw, 'Patient 1 had cough')['category'], 'A')
        with self.assertRaises(ValueError):
            m.parse_response(raw.replace('"A"', '"Z"'), 'text')

    def test_request_sends_full_text_and_parses_result(self):
        text = 'first ' + 'x' * 10000 + ' last'
        answer = json.dumps({'category': 'C', 'reason': '汇总'})
        class Response:
            status_code = 200
            def json(self): return {'choices': [{'finish_reason': 'stop', 'message': {'content': answer}}]}
        with patch.object(m.requests, 'post', return_value=Response()) as post:
            result, _ = m.request_classification(text, 'prompt', 'key', 'https://example.com')
        self.assertEqual(result['category'], 'C')
        self.assertTrue(post.call_args.kwargs['json']['messages'][1]['content'].endswith(text))

    def test_jsonl_rejects_corrupt_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'results.jsonl'
            path.write_text('{broken\n', encoding='utf-8')
            with self.assertRaises(ValueError): m.load_existing(path)


if __name__ == '__main__': unittest.main()
