"""The host starts an isolated Harness sandbox; workers do not need to create another user namespace."""
import threading

from machinepilot.config import ConfigError
from .models import AgentRequest, AgentResult
from .rpc import endpoint, call


LIMIT=2*1024*1024


def broker(resource, runtime, providers, workspace, *, phase, environment, cancel_event=None):
    stopped=threading.Event()
    class Cancellation:
        def is_set(self):return stopped.is_set() or (cancel_event is not None and cancel_event.is_set())
    invoked=False
    timeout=min(resource.schedule.timeout_seconds,runtime.get('timeout_seconds',120))
    def dispatch(value):
        nonlocal invoked
        if not resource.permissions.ai or value.get('phase')!=phase or set(value)!={'phase','request'}:
            raise ConfigError('Runtime interface rejects unauthorized phases')
        request=AgentRequest.model_validate(value['request'])
        if request.allowed_tools or request.read_paths:
            raise ConfigError('CLI Runtime accepts context only and exposes no host file tools; choose MicroAgent when tools are required')
        if request.allow_content and not resource.permissions.read_content:
            raise ConfigError('Runtime request body is unauthorized')
        if request.model is not None:
            raise ConfigError('Runtime interface does not accept temporary overrides of registered models')
        if runtime.get('kind')!='external' or runtime.get('network',False):
            if not resource.permissions.network:raise ConfigError('Runtime network access is unauthorized')
        if invoked:raise ConfigError('A worker may call a context-only Runtime at most once; unknown outcomes are not replayed')
        invoked=True
        request=request.model_copy(update={'timeout_seconds':min(request.timeout_seconds,timeout)})
        from machinepilot.runtime_providers.router import invoke
        return invoke(runtime,request,providers,workspace,cancel_event=Cancellation(),environment=environment).model_dump(mode='json')
    return endpoint(dispatch,prefix='mach-agent-',request_limit=LIMIT,response_limit=LIMIT,timeout=timeout+5,on_close=stopped.set)


def invoke(socket_path, request, phase):
    value=call(socket_path,{'phase':phase,'request':request.model_dump(mode='json')},request_limit=LIMIT,response_limit=LIMIT,timeout=request.timeout_seconds+5)
    return AgentResult.model_validate(value)
