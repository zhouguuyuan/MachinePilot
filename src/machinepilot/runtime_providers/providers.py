"""Official SDKs and local Ollama protocol; users configure model endpoints and credential references."""
import json
import os
import re
from urllib.parse import urlsplit

from machinepilot.config import ConfigError
from machinepilot.process import ProcessCancelled


def endpoint(value):
    parsed = urlsplit(value)
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ConfigError('Provider endpoint must be an HTTP(S) URL without credentials')
    return parsed


def key_for(spec):
    name = spec.get('api_key_env')
    if name is None:
        return None
    if not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', name):
        raise ConfigError('api_key_env is not a valid environment-variable reference')
    value = os.environ.get(name)
    if not value:
        raise ConfigError('Provider credential reference is not configured: ' + name)
    return value


def cancelled(event):
    if event is not None and event.is_set():
        raise ProcessCancelled('Runtime cancelled; do not make further model calls')


def http_proxy(base):
    parsed = endpoint(base)
    if parsed.hostname in {'127.0.0.1', 'localhost', '::1'}:
        return None
    return 'http://127.0.0.1:7890'


def turn(spec, *, model, system, messages, tools, output_schema, tokens, timeout, cancel_event=None):
    cancelled(cancel_event)
    kind = spec.get('kind')
    if kind == 'anthropic':
        import anthropic
        base = spec.get('base_url', 'https://api.anthropic.com')
        client = anthropic.Anthropic(api_key=key_for(spec), base_url=base, max_retries=0, timeout=timeout,
                                     http_client=anthropic.DefaultHttpxClient(proxy=http_proxy(base), trust_env=False))
        kwargs = {'model': model, 'max_tokens': tokens, 'system': system, 'messages': messages}
        if tools:
            kwargs['tools'] = tools
        try:
            with client.messages.stream(**kwargs) as stream:
                for event in stream:
                    cancelled(cancel_event)
                response = stream.get_final_message()
        finally:
            client.close()
        if response.stop_reason not in {'end_turn', 'tool_use'}:
            raise ConfigError('Anthropic did not finish normally: ' + str(response.stop_reason))
        calls = [{'id': block.id, 'name': block.name, 'arguments': block.input} for block in response.content if block.type == 'tool_use']
        text = ''.join(block.text for block in response.content if block.type == 'text')
        usage = response.usage.model_dump() if response.usage else None
        assistant = {'role': 'assistant', 'content': [block.model_dump(exclude_none=True) for block in response.content]}
        return {'text': text, 'calls': calls, 'assistant': assistant, 'usage': usage, 'model': response.model, 'tokens': usage.get('output_tokens') if usage else None}
    if kind == 'openai-compatible':
        from openai import OpenAI, DefaultHttpxClient
        base = spec.get('base_url', 'https://api.openai.com/v1')
        proxy = http_proxy(base)
        if key_for(spec) is None and proxy is not None:
            raise ConfigError('Remote OpenAI-compatible providers require an explicit api_key_env reference')
        client = OpenAI(api_key=key_for(spec) or 'local-no-key', base_url=base, max_retries=0, timeout=timeout,
                        http_client=DefaultHttpxClient(proxy=proxy, trust_env=False))
        kwargs = {'model': model, 'messages': [{'role': 'system', 'content': system}, *messages], 'max_completion_tokens': tokens}
        if tools:
            kwargs['tools'] = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'], 'parameters': tool['input_schema']}} for tool in tools]
        mode = spec.get('json_mode', 'json_object')
        if mode == 'json_schema':
            kwargs['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'machinepilot_result', 'schema': output_schema, 'strict': True}}
        elif mode == 'json_object':
            kwargs['response_format'] = {'type': 'json_object'}
        elif mode != 'prompt':
            raise ConfigError('Unknown json_mode')
        try:
            response = client.chat.completions.create(**kwargs)
        finally:
            client.close()
        if len(response.choices) != 1:
            raise ConfigError('Provider did not return exactly one completion')
        choice = response.choices[0]
        message = choice.message
        if choice.finish_reason not in {'stop', 'tool_calls'} or message.refusal:
            raise ConfigError('Provider refused, exceeded its budget, or did not finish normally')
        calls = [{'id': call.id, 'name': call.function.name, 'arguments': json.loads(call.function.arguments)} for call in message.tool_calls or []]
        usage = response.usage.model_dump() if response.usage else None
        assistant = message.model_dump(exclude_none=True, include={'role', 'content', 'tool_calls'})
        return {'text': message.content or '', 'calls': calls, 'assistant': assistant, 'usage': usage, 'model': response.model, 'tokens': usage.get('completion_tokens') if usage else None}
    if kind == 'ollama':
        import httpx
        base = spec.get('base_url', 'http://127.0.0.1:11434')
        proxy = http_proxy(base)
        if proxy is not None:
            raise ConfigError('Native Ollama providers accept local addresses only; explicitly configure OpenAI-compatible protocol for remote endpoints')
        declarations = [{'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'], 'parameters': tool['input_schema']}} for tool in tools]
        payload = {'model': model, 'messages': [{'role': 'system', 'content': system}, *messages], 'stream': False, 'options': {'num_predict': tokens}, 'format': output_schema}
        if declarations:
            payload['tools'] = declarations
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.post(base.rstrip('/') + '/api/chat', json=payload)
            response.raise_for_status()
            if len(response.content) > 2 * 1024 * 1024:
                raise ConfigError('Local provider response is too large')
            value = response.json()
        if value.get('done') is not True or value.get('done_reason') not in {None, 'stop'}:
            raise ConfigError('Local provider did not finish completely')
        message = value['message']
        calls = [{'id': str(i), 'name': call['function']['name'], 'arguments': call['function']['arguments']} for i, call in enumerate(message.get('tool_calls', []))]
        usage = {key: value[key] for key in ('prompt_eval_count', 'eval_count', 'total_duration') if key in value} or None
        return {'text': message.get('content', ''), 'calls': calls, 'assistant': message, 'usage': usage, 'model': value.get('model'), 'tokens': value.get('eval_count')}
    raise ConfigError('Unsupported model provider: ' + str(kind))


def tool_results(kind, calls, values):
    if kind == 'anthropic':
        return [{'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': call['id'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]}]
    if kind == 'ollama':
        return [{'role': 'tool', 'tool_name': call['name'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]
    return [{'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(value, ensure_ascii=False)} for call, value in zip(calls, values)]
