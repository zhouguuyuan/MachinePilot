"""Thin adapter for existing engines: read original policies and execute only through canonical restricted mach entry points."""
import json
from pathlib import Path

from machinepilot.config import ConfigError, read_json
from machinepilot.layout import launch_argv, plugin_environment
from machinepilot.plugin_cli import resource_views
from machinepilot.process import run_process


class EngineBridge:
    def __init__(self, layout):
        self.layout = layout

    def resources(self):
        views = resource_views(self.layout.paths)
        clean = read_json(self.layout.clean_config) if self.layout.clean_config.exists() else {'policies': []}
        git_file = self.layout.git_config / 'policy.json'
        git = read_json(git_file) if git_file.exists() else {'repositories': [], 'paused': False}
        clean_state = self.layout.clean_state / 'results.json'
        recent = read_json(clean_state).get('latest', {}) if clean_state.exists() else {}
        for view in views:
            family, target = view['id'].split(':', 1)
            source = next(p for p in (clean['policies'] if family == 'clean' else git['repositories']) if p['id'] == target)
            view.update(name=source.get('name', target), plugin=view['backend'], policy=source,
                        origin='existing-engine', editable=False,
                        schedule={'owner': 'systemd', 'trigger': 'cron',
                                  'unit': 'mach-clean-cleanup.timer' if family == 'clean' else 'mach-git.timer'},
                        isolation='existing-engine', runtimes={}, revision=None,
                        latest=recent.get(target) if family == 'clean' else self._git_latest(target),
                        permissions={'managed_by': 'existing-engine'}, paused=git.get('paused', False) if family == 'git' else not source['enabled'])
        return views

    def _git_latest(self, target):
        # Targets must come from registered policies, never arbitrary request paths.
        root = self.layout.git_state / 'repos' / target
        result = {}
        for name in ('remote-scan.json', 'local-scan.json', 'local-maintenance.json', 'local-permission-block.json'):
            path = root / name
            if path.is_file() and not path.is_symlink():
                result[name.removesuffix('.json')] = read_json(path)
        return result or None

    def get(self, resource_id):
        for resource in self.resources():
            if resource['id'] == resource_id:
                return resource
        raise ConfigError('Existing engine resource not found')

    def invoke(self, family, arguments, *, cancel_event=None, timeout=1900, input_text=''):
        result = run_process(launch_argv(family, *arguments, home=self.layout.paths.home),
                             env=plugin_environment(self.layout.paths.home), timeout=timeout, input_text=input_text,
                             max_output_bytes=2 * 1024 * 1024, cancel_event=cancel_event)
        try:
            output = json.loads(result['stdout'])
        except ValueError:
            output = {'message': result['stdout'][-16000:]}
        if result['returncode']:
            return {'status': 'blocked', 'data': output, 'error': result['stderr'][-2000:], 'returncode': result['returncode']}
        if isinstance(output, dict) and output.get('status'):
            return output
        status = 'success'
        if isinstance(output, list) and any(p.get('status') not in {'success', 'managed_native', 'skipped'} for p in output):
            status = 'partial'
        return {'status': status, 'data': output}

    def preview(self, resource_id):
        resource = self.get(resource_id)
        family, target = resource_id.split(':', 1)
        args = ['request', target] if family == 'clean' else ['run', '--repo', target, '--dry-run']
        result = self.invoke(family, args)
        return {'resource_id': resource_id, 'plugin': resource['plugin'], 'action': 'operate',
                'configuration': resource['policy'], 'status': 'ready' if result['status'] == 'success' else 'blocked',
                'actions': [], 'warnings': [] if result['status'] == 'success' else ['Existing engine preview failed'],
                'snapshot': result, 'required_permissions': ['existing-engine-policy']}

    def execute(self, resource_id, configuration, cancel_event):
        resource = self.get(resource_id)
        if resource['policy'] != configuration:
            raise ConfigError('Existing engine policy changed; preview again')
        if not resource['enabled']:
            raise ConfigError('Existing engine resource is disabled or paused')
        family, target = resource_id.split(':', 1)
        args = ['request', target, '--apply'] if family == 'clean' else ['run', '--repo', target]
        result = self.invoke(family, args, cancel_event=cancel_event)
        # Calling-process exit does not prove cancellation of systemd or publication side effects.
        result['cancellation_boundary'] = 'Cancelling the wait does not undo actions handed to systemd or external publishers; the domain engine owns final state'
        return result

    def clean_enabled(self, resource_id, enabled):
        self.get(resource_id)
        family, target = resource_id.split(':', 1)
        if family != 'clean':
            raise ConfigError('Git retains per-repository authorization; pause or resume through its engine without implicit mode changes')
        return self.invoke('clean', ['enable', target] + ([] if enabled else ['--off']))

    def activity(self):
        path = self.layout.clean_state / 'results.json'
        values = read_json(path).get('history', []) if path.exists() else []
        return [{'id': 'clean:' + str(index) + ':' + str(value.get('at')), 'resource_id': 'clean:' + value['id'],
                 'action': value.get('mode', 'unknown'), 'started': value.get('at'), 'finished': value.get('at'),
                 'status': value.get('status', 'unknown'), 'result': value, 'origin': 'existing-engine'}
                for index, value in enumerate(values)]
