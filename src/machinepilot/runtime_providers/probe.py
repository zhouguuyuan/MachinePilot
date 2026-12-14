"""Read provider model lists only on explicit request; generate no tokens and never treat list retrieval as inference acceptance."""
import json
import time

from machinepilot.config import ConfigError
from .providers import key_for, http_proxy


def check(spec):
    started=time.time()
    kind=spec['kind']
    try:
        if kind=='anthropic':
            import anthropic
            base=spec.get('base_url') or 'https://api.anthropic.com'
            with anthropic.Anthropic(api_key=key_for(spec),base_url=base,max_retries=0,timeout=10,
                    http_client=anthropic.DefaultHttpxClient(proxy=http_proxy(base),trust_env=False)) as client:
                models=[item.id for item in client.models.list(limit=100).data]
        elif kind=='openai-compatible':
            from openai import OpenAI, DefaultHttpxClient
            base=spec.get('base_url') or 'https://api.openai.com/v1'
            key=key_for(spec)
            if not key and http_proxy(base):raise ConfigError('Remote provider has no configured credential reference')
            with OpenAI(api_key=key or 'local-no-key',base_url=base,max_retries=0,timeout=10,
                    http_client=DefaultHttpxClient(proxy=http_proxy(base),trust_env=False)) as client:
                models=[item.id for item in client.models.list().data[:200]]
        elif kind=='ollama':
            import httpx
            base=spec.get('base_url') or 'http://127.0.0.1:11434'
            if http_proxy(base):raise ConfigError('Local Ollama accepts loopback addresses only')
            with httpx.Client(timeout=10,trust_env=False) as client:
                with client.stream('GET',base.rstrip('/')+'/api/tags') as reply:
                    reply.raise_for_status();raw=bytearray()
                    for chunk in reply.iter_bytes():
                        raw.extend(chunk)
                        if len(raw)>1048576:raise ConfigError('Model list exceeds the 1 MiB budget')
                models=[item['name'] for item in json.loads(raw)['models'][:200]]
        else:raise ConfigError('Unsupported provider')
        return {'status':'reachable','at':started,'models':models,'configured_model_listed':spec.get('model') in models,
                'inference_tested':False,'generation_requested':False,'note':'Only model-list retrieval was checked; compatible services may omit this endpoint, so failure does not prove inference unavailable'}
    except Exception as error:
        return {'status':'unavailable','at':started,'error':str(error) if isinstance(error,ConfigError) else type(error).__name__,
                'inference_tested':False,'generation_requested':False,'note':'No model generation requested; no automatic provider switching or retry'}
