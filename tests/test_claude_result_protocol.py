import unittest

from kizuna_router.gateway.anthropic import translate_request


class ResultProtocolTests(unittest.TestCase):
    def payload(self, result):
        return {'model': 'x', 'max_tokens': 3, 'stream': True, 'messages': [
            {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'i', 'name': 'Read', 'input': {}}]},
            {'role': 'user', 'content': [result]}]}

    def test_cache_marker_is_exact_and_opt_in_only(self):
        block = {'type': 'tool_result', 'tool_use_id': 'i', 'content': 'safe', 'cache_control': {'type': 'ephemeral'}}
        self.assertEqual(translate_request(self.payload(block), True)['messages'][-1]['content'], 'safe')
        with self.assertRaises(ValueError):
            translate_request(self.payload(block), False)
        for marker in ({'type': 'unknown'}, {'type': 'ephemeral', 'ttl': '1h'}, None):
            block['cache_control'] = marker
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                translate_request(self.payload(block), True)

    def test_single_text_block_only_in_opt_in(self):
        block = {'type': 'tool_result', 'tool_use_id': 'i', 'content': [{'type': 'text', 'text': 'safe'}]}
        self.assertEqual(translate_request(self.payload(block), True)['messages'][-1]['content'], 'safe')
        with self.assertRaises(ValueError):
            translate_request(self.payload(block), False)
        for content in ([{'type': 'image', 'source': {}}], [], [{'type': 'text', 'text': 'a'}, {'type': 'text', 'text': 'b'}], [{'type': 'text', 'text': 'a', 'cache_control': {'type': 'ephemeral', 'ttl': '1h'}}]):
            block['content'] = content
            with self.subTest(content=content), self.assertRaises(ValueError):
                translate_request(self.payload(block), True)
