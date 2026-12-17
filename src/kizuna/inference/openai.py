"""Validation of complete OpenAI-compatible chat responses."""

from kizuna.http import unique_json


def validate_tool_call(call):
    if (not isinstance(call, dict) or call.get('type') != 'function'
            or not isinstance(call.get('id'), str) or not call['id']):
        raise ValueError('invalid tool call')
    function = call.get('function')
    if (not isinstance(function, dict) or not isinstance(function.get('name'), str)
            or not function['name'] or not isinstance(function.get('arguments'), str)
            or not isinstance(unique_json(function['arguments']), dict)):
        raise ValueError('invalid tool call')


def parse_completion(result, model, tools):
    if not isinstance(result, dict) or result.get('model') != model:
        raise ValueError('upstream model mismatch')
    choices = result.get('choices')
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError('expected one assistant choice')
    choice = choices[0]
    reason = choice.get('finish_reason')
    if reason not in ('stop', 'tool_calls', 'length', 'content_filter'):
        raise ValueError('invalid finish reason')
    message = choice.get('message')
    if not isinstance(message, dict) or message.get('role') != 'assistant':
        raise ValueError('invalid assistant message')
    content, calls = message.get('content'), message.get('tool_calls', [])
    if (content is not None and not isinstance(content, str)) or not isinstance(calls, list):
        raise ValueError('invalid assistant message')
    if not content and not calls:
        raise ValueError('empty assistant message')
    if bool(calls) != (reason == 'tool_calls'):
        raise ValueError('tool calls inconsistent with finish reason')
    names = {tool['function']['name'] for tool in tools}
    ids = set()
    validated = []
    for call in calls:
        validate_tool_call(call)
        function = call['function']
        if call['id'] in ids or function['name'] not in names:
            raise ValueError('duplicate ID or unadvertised tool call')
        ids.add(call['id'])
        validated.append({'id': call['id'], 'type': 'function',
                          'function': {'name': function['name'], 'arguments': function['arguments']}})
    return content, validated, reason
