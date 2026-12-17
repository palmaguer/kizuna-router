import unittest


class TranslationTests(unittest.TestCase):
    def test_text_request(self):
        from kizuna_router.gateway import anthropic as bridge
        request = bridge.translate_request({'model': 'light:local', 'max_tokens': 32, 'stream': True, 'messages': [{'role': 'user', 'content': 'hello'}]})
        self.assertEqual(request, {'model': 'light:local', 'max_completion_tokens': 32, 'stream': True, 'messages': [{'role': 'user', 'content': 'hello'}]})
