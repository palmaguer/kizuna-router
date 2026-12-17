import unittest
import contextlib
import io
import json
import threading
import urllib.error
import urllib.request
from kizuna_router.gateway import anthropic as b

class CompatibilityTests(unittest.TestCase):
    def request(self):
        return {'model':'light:local','max_tokens':32,'stream':True,
                'metadata':{'user_id':'dummy'},
                'system':[{'type':'text','text':'base','cache_control':{'type':'ephemeral'}}],
                'messages':[{'role':'user','content':[{'type':'text','text':'hello','cache_control':{'type':'ephemeral'}}]},
                            {'role':'system','content':'instruction'}]}
    def test_opt_in_preserves_system_order_and_drops_only_known_annotations(self):
        r = self.request()
        with self.assertRaises(ValueError): b.translate_request(r)
        x = b.translate_request(r, claude_code_no_cache=True)
        self.assertEqual(x['messages'], [{'role':'system','content':'base'},{'role':'user','content':'hello'},{'role':'system','content':'instruction'}])
        self.assertNotIn('metadata', x)
    def test_unknown_semantics_rejected(self):
        for key, value in [('thinking', {'type':'adaptive'}), ('output_config', {'effort':'low'}), ('context_management', {}), ('unknown', True)]:
            r = self.request(); r[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError): b.translate_request(r, claude_code_no_cache=True)
        for cache in [{'type':'ephemeral','ttl':'1h'}, {'type':'persistent'}, None]:
            r = self.request(); r['system'][0]['cache_control'] = cache
            with self.subTest(cache=cache), self.assertRaises(ValueError): b.translate_request(r, claude_code_no_cache=True)
        r = self.request(); r['tools'] = [{'name':'x','input_schema':{},'defer_loading':True}]
        with self.assertRaises(ValueError): b.translate_request(r, claude_code_no_cache=True)
    def test_error_tool_result_preserves_failure_semantics(self):
        r = self.request()
        r['messages'] += [
            {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'call_1', 'name': 'Read', 'input': {}}]},
            {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'call_1', 'content': 'file not found', 'is_error': True}]},
        ]
        x = b.translate_request(r, claude_code_no_cache=True)
        self.assertEqual(x['messages'][-1]['content'], '[Tool execution failed]\nfile not found')
        strict = {'model': 'light:local', 'max_tokens': 32, 'stream': True, 'messages': r['messages'][2:]}
        with self.assertRaises(ValueError): b.translate_request(strict)
        r['messages'][-1]['content'][0]['is_error'] = False
        self.assertEqual(b.translate_request(r, True)['messages'][-1]['content'], 'file not found')
        r['messages'][-1]['content'][0]['is_error'] = True
        r['messages'][-1]['content'][0]['content'] = [{'type': 'text', 'text': 'file not found'}]
        self.assertEqual(b.translate_request(r, True)['messages'][-1]['content'], '[Tool execution failed]\nfile not found')
        r['messages'][-1]['content'][0]['is_error'] = 'true'
        with self.assertRaises(ValueError): b.translate_request(r, claude_code_no_cache=True)

    def test_rejection_diagnostic_is_fixed_label_and_never_contains_input(self):
        server = b.Server(('127.0.0.1', 0), 'http://127.0.0.1:1/v1', True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            payload = self.request()
            payload['SECRET_FIELD'] = 'SECRET_VALUE'
            data = json.dumps(payload).encode()
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                with self.assertRaises(urllib.error.HTTPError) as exc:
                    urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{server.server_port}/v1/messages', data=data))
            self.assertEqual(exc.exception.code, 400)
            self.assertEqual(stderr.getvalue(), 'kizuna-anthropic: request_rejected: translation\n')
            self.assertFalse(server.uncertain)
        finally:
            server.shutdown()
            server.server_close()

    def test_wire_allowlist(self):
        good = ['claude-code-20250219,interleaved-thinking-2025-05-14,effort-2025-11-24']
        self.assertTrue(b.valid_wire('/v1/messages?beta=true', good, True))
        self.assertFalse(b.valid_wire('/v1/messages?beta=true', good, False))
        self.assertFalse(b.valid_wire('/v1/messages?beta=true&x=1', good, True))
        self.assertFalse(b.valid_wire('/v1/messages?beta=true', good + ['unknown'], True))
