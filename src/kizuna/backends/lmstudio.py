"""LM Studio native model management and OpenAI-compatible chat."""

import hashlib
import json
import os

from kizuna.inference.openai import parse_completion
from kizuna.runtime.backend import Failure
from kizuna.http import request_json


class LMStudio:
    identity_kind = 'inventory_fingerprint'
    supports_think_option = False

    def __init__(self, base='http://127.0.0.1:1234'):
        self.base = base

    def request(self, path, payload=None):
        token = os.environ.get('LM_API_TOKEN')
        headers = {'Authorization': f'Bearer {token}'} if token else None
        return request_json(self.base, path, payload, headers=headers,
                            timeout=5 if payload is None else 600)

    def inventory(self):
        rows = self.request('/api/v1/models').get('models')
        if not isinstance(rows, list):
            raise Failure('LM Studio did not return a model inventory')
        models = {}
        for row in rows:
            if not isinstance(row, dict):
                raise Failure('invalid LM Studio inventory row')
            key, instances = row.get('key'), row.get('loaded_instances')
            if not isinstance(key, str) or not key or key in models or not isinstance(instances, list):
                raise Failure('invalid or ambiguous LM Studio inventory')
            models[key] = row
        return models

    @staticmethod
    def identity(row):
        # LM Studio publishes metadata, but no weights digest.
        fields = ('key', 'type', 'format', 'architecture', 'size_bytes', 'quantization')
        metadata = json.dumps({field: row.get(field) for field in fields}, sort_keys=True)
        return hashlib.sha256(metadata.encode('utf-8')).hexdigest()

    def tags(self):
        return {key: self.identity(row) for key, row in self.inventory().items() if row.get('type') == 'llm'}

    def instances(self):
        result, ids = {}, set()
        for key, row in self.inventory().items():
            instances = row['loaded_instances']
            if not instances:
                continue
            if len(instances) != 1 or not isinstance(instances[0], dict):
                raise Failure(f'{key}: ambiguous loaded LM Studio instances')
            instance = instances[0]
            identifier, config = instance.get('id'), instance.get('config')
            context = config.get('context_length') if isinstance(config, dict) else None
            if (not isinstance(identifier, str) or not identifier or identifier in ids
                    or type(context) is not int or context <= 0):
                raise Failure(f'{key}: invalid LM Studio instance ID or context')
            ids.add(identifier)
            result[key] = (identifier, self.identity(row), context)
        return result

    def resident(self):
        return {key: (identity, context) for key, (_, identity, context) in self.instances().items()}

    def set_resident(self, model, *, load):
        if load:
            reply = self.request('/api/v1/models/load', {'model': model.tag, 'context_length': model.context})
            instance = self.instances().get(model.tag)
            if (reply.get('status') != 'loaded' or not instance
                    or reply.get('instance_id') != instance[0]):
                raise Failure(f'{model.tag}: LM Studio load could not be verified')
        else:
            instance = self.instances().get(model.tag)
            if not instance:
                raise Failure(f'{model.tag}: LM Studio instance is no longer resident')
            reply = self.request('/api/v1/models/unload', {'instance_id': instance[0]})
            if reply.get('instance_id') != instance[0]:
                raise Failure(f'{model.tag}: LM Studio unload could not be verified')
        return {'model': model.tag, 'done': True}

    def complete(self, model, messages, tools, limit=None):
        instances = self.instances()
        instance = instances.get(model.tag)
        if instance is None or instance[2] != model.context:
            raise Failure(f'{model.tag}: LM Studio instance is missing or has a different context')
        payload = {'model': instance[0], 'messages': messages, 'stream': False}
        if limit is not None:
            payload['max_tokens'] = limit
        if tools:
            payload['tools'] = tools
        result = self.request('/v1/chat/completions', payload)
        try:
            content, calls, reason = parse_completion(result, instance[0], tools)
        except ValueError as exc:
            raise Failure('invalid LM Studio completion') from exc
        if reason == 'content_filter':
            raise Failure('LM Studio completion was filtered')
        if self.instances() != instances:
            raise Failure('LM Studio resident instances changed during inference')
        usage = result.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        reply = {'model': model.tag, 'done': True, 'done_reason': reason,
                 'message': {'role': 'assistant', 'content': content or ''},
                 'prompt_eval_count': usage.get('prompt_tokens'), 'eval_count': usage.get('completion_tokens')}
        return reply, calls, reason

    def chat(self, model, messages, think):
        if think is not None:
            raise Failure('LM Studio does not support a uniform --no-think option across models')
        return self.complete(model, messages, [], 4096)[0]

    def stream(self, model, messages, tools, emit, limit=None):
        # Kizuna releases SSE only after verifying the complete request and residency.
        reply, calls, reason = self.complete(model, messages, tools, limit)
        if reply['message']['content']:
            emit({'content': reply['message']['content']})
        for index, call in enumerate(calls):
            emit({'tool_calls': [dict(call, index=index)]})
        return reason, reply
