"""HTTP client for Ollama's native runtime API."""

import json
import urllib.error
import urllib.request

from kizuna_router.runtime.controller import Failure

MAX_RESPONSE = 16 * 1024 * 1024


class Ollama:
    def __init__(self, base='http://127.0.0.1:11434'):
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, endpoint, payload=None):
        data = None if payload is None else json.dumps(payload).encode('utf-8')
        request = urllib.request.Request(self.base + endpoint, data=data,
                                         headers={'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=600 if data is not None else 5) as resp:
                body = json.loads(resp.read(MAX_RESPONSE + 1))
        except urllib.error.HTTPError as exc:
            with exc:
                detail = exc.read(1024).decode('utf-8', 'replace')
            raise Failure(f'Ollama {endpoint} HTTP {exc.code}: {detail}') from exc
        except (OSError, ValueError) as exc:
            raise Failure(f'Ollama {endpoint}: {exc}') from exc
        if not isinstance(body, dict) or 'error' in body:
            raise Failure(f'Ollama {endpoint}: invalid response or API error: {body!r}')
        return body

    def inventory(self, endpoint):
        items = self.request(endpoint).get('models')
        if not isinstance(items, list):
            raise Failure(f'Ollama {endpoint}: missing model list')
        result = {}
        for item in items:
            if not isinstance(item, dict):
                raise Failure(f'Ollama {endpoint}: invalid inventory row')
            tag, digest = item.get('model'), item.get('digest')
            context = item.get('context_length')
            if (not isinstance(tag, str) or not tag or tag in result or
                    not isinstance(digest, str) or not digest or
                    (endpoint == '/api/ps' and type(context) is not int)):
                raise Failure(f'Ollama {endpoint}: missing or ambiguous model identity/context')
            result[tag] = (digest, context) if endpoint == '/api/ps' else digest
        return result

    def tags(self):
        return self.inventory('/api/tags')

    def resident(self):
        return self.inventory('/api/ps')

    def change(self, model, keep_alive):
        payload = {'model': model.tag, 'prompt': '', 'stream': False,
                   'keep_alive': keep_alive}
        if keep_alive:
            payload['options'] = {'num_ctx': model.context}
        return self.request('/api/generate', payload)

    def chat(self, model, messages, think):
        payload = {'model': model.tag, 'messages': messages, 'stream': False,
                   'keep_alive': KEEP_ALIVE,
                   'options': {'num_ctx': model.context, 'num_predict': 4096}}
        if think is not None:
            payload['think'] = think
        return self.request('/api/chat', payload)
