"""Controlled host interfaces for plugins; each worker has only its resource-private state."""
import os
from pathlib import Path
import re

from machinepilot.config import ConfigError
from machinepilot.process import run_process


class Context:
    def __init__(self, layout, resource, state, run_id='preview', cancel_event=None, runtime_specs=None):
        self.layout, self.resource, self.state = layout, resource, state
        self.run_id, self.cancel_event = run_id, cancel_event
        self.runtime_specs = runtime_specs or {'runtimes': {}, 'providers': {}}
        self.runtime_identity = self.runtime_specs
        self.runtime_error = None
        self.isolated_worker = False

    def agent(self, request, phase='operate'):
        self.need('ai')
        if self.runtime_error:raise ConfigError(self.runtime_error)
        name=self.resource.runtimes.get(phase)
        runtime=self.runtime_specs['runtimes'].get(name)
        if not runtime:
            raise ConfigError('No configured Runtime selected for this phase')
        from machinepilot.runtime_providers.router import invoke
        from .models import AgentRequest
        request=AgentRequest.model_validate(request)
        if request.allow_content:self.need('read_content')
        for path in request.read_paths:self.path(path,content=request.allow_content)
        if runtime.get('kind')!='external' or runtime.get('network',False):self.need('network')
        if runtime.get('kind')!='microagent' and os.environ.get('MACH_AGENT_BROKER'):
            from .agent_broker import invoke as delegated
            return delegated(os.environ['MACH_AGENT_BROKER'],request,phase)
        if runtime.get('kind')!='microagent' and self.isolated_worker:
            raise ConfigError('Worker lacks an independent CLI Runtime sandbox entry point; do not attempt nested namespaces or degraded execution')
        return invoke(runtime,request,self.runtime_specs['providers'],self.state.state/'agent',cancel_event=self.cancel_event)

    def need(self, action):
        if not hasattr(self.resource.permissions, action) or getattr(self.resource.permissions, action) is not True:
            raise ConfigError('Unauthorized operation: ' + action)

    def path(self, value, *, write=False, content=False):
        value = Path(value).expanduser().absolute()
        if value.resolve() != value:
            raise ConfigError('Path contains symlinks or escapes its boundary')
        roots = list(self.resource.permissions.write_paths if write else self.resource.permissions.read_paths)
        if self.resource.path:
            roots.append(self.resource.path)
        if not any(value == Path(root) or value.is_relative_to(Path(root)) for root in roots):
            raise ConfigError('Path is outside the resource authorization scope')
        if content:
            self.need('read_content')
        return value

    def command(self, argv, *, cwd=None, timeout=None, env=None, input_text=''):
        if self.resource.plugin=='smart-service' and os.environ.get('MACH_SERVICE_BROKER') and str(argv[0]) in {'/usr/bin/systemctl','/usr/bin/journalctl','docker'}:
            from .service_broker import command
            return command(os.environ['MACH_SERVICE_BROKER'],[str(arg) for arg in argv])
        safe = {key: value for key, value in os.environ.items() if key in {'PATH','HOME','TMPDIR','LANG','LC_ALL','SSL_CERT_FILE','SSL_CERT_DIR','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS'}}
        safe.update(GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')
        if env:
            safe.update(env)
        return run_process([str(arg) for arg in argv], cwd=cwd, env=safe, input_text=input_text,
                           timeout=timeout or self.resource.schedule.timeout_seconds, max_output_bytes=4 * 1024 * 1024,
                           cancel_event=self.cancel_event)

    def secret(self, name):
        if not re.fullmatch(r'[A-Z_][A-Z0-9_]{0,127}', name or ''):
            raise ConfigError('Credentials must reference explicit environment-variable names')
        value = os.environ.get(name)
        if not value:
            raise ConfigError('Credential environment variable is not configured: ' + name)
        return value
