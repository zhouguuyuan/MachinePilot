"""CLI, HTTP, and scheduling consume one application service; configuration is not duplicated as database policy."""
import json
import shutil
import secrets
import threading
import time

from machinepilot import __version__
from machinepilot.config import ConfigError, read_json
from machinepilot.store import BusyError
from machinepilot.process import ProcessCancelled
from .bridge import EngineBridge
from .catalog import Catalog
from .execution import Executor
from .models import Resource
from .registry import Registry, atomic_yaml, read_yaml
from .state import State, RunCancellation


class Application:
    def __init__(self, layout):
        self.layout = layout
        self.registry = Registry(layout)
        self.catalog = Catalog(layout)
        self.executor = Executor(layout)
        self.bridge = EngineBridge(layout)
        self.scheduler = None
        with State(layout.paths.state) as state:
            self.recovered = state.recover()

    def resources(self):
        values = [{**resource.model_dump(mode='json'), 'origin': 'platform', 'editable': True,
                   'isolation': 'resource-worker'} for resource in self.registry.list()]
        return values + self.bridge.resources()

    def get(self, resource_id):
        if ':' in resource_id:
            return self.bridge.get(resource_id)
        resource = self.registry.get(resource_id)
        return {**resource.model_dump(mode='json'), 'origin': 'platform', 'editable': True, 'isolation': 'resource-worker'}

    def save(self, value, *, create=False, revision=None):
        resource = Resource.model_validate(value)
        self.catalog.validate_policy(resource.plugin, resource.policy)
        saved = self.registry.save(resource.model_dump(mode='json'), create=create, expected_revision=revision)
        if self.scheduler:
            self.scheduler.reload()
        return saved.model_dump(mode='json')

    def enabled(self, resource_id, enabled, revision=None):
        if ':' in resource_id:
            return self.bridge.clean_enabled(resource_id, enabled)
        resource = self.registry.get(resource_id)
        if enabled:
            self.catalog.directory(resource.plugin)
            proposal = self.executor.plan(resource_id)
            if proposal.status not in {'ready', 'unchanged'}:
                raise ConfigError('Pre-enablement preview blocked: ' + '; '.join(proposal.warnings))
            for permission in proposal.required_permissions:
                if getattr(resource.permissions, permission, False) is not True:
                    raise ConfigError('Permission required before enablement: ' + permission)
        resource.enabled = bool(enabled)
        return self.save(resource.model_dump(mode='json'), revision=revision)

    def discover(self, resource_id):
        if ':' in resource_id:
            return self.bridge.get(resource_id)
        resource = self.registry.get(resource_id)
        facts = self.executor.call(resource, 'discover')
        if resource.plugin == 'smart-workspace':
            with State(self.layout.paths.state) as state:
                state.set('workspace-proposals:' + resource_id, {'revision': resource.revision, 'proposals': facts.get('proposals', [])})
        return facts

    def register_proposal(self, resource_id, index, target_id, name, policy):
        source = self.registry.get(resource_id)
        if source.plugin != 'smart-workspace':
            raise ConfigError('Proposal source must be SmartWorkspace')
        with State(self.layout.paths.state) as state:
            facts = state.get('workspace-proposals:' + resource_id)
        if not facts or facts['revision'] != source.revision or not 0 <= index < len(facts['proposals']):
            raise ConfigError('Proposal does not exist or workspace configuration changed; discover again')
        candidate = facts['proposals'][index]
        from pathlib import Path
        path = Path(candidate['path'])
        if not path.is_dir() or path.resolve() != path or not path.is_relative_to(Path(source.path)):
            raise ConfigError('Proposal target changed or is outside workspace scope')
        return self.save({'id': target_id, 'name': name, 'plugin': candidate['target_plugin'], 'path': str(path),
                          'policy': policy, 'permissions': {}, 'enabled': False}, create=True)

    def propose(self, resource_id, phase='bootstrap'):
        if ':' in resource_id:
            raise ConfigError('Existing engines retain their policy-generation and authorization flows; generic proposals cannot override them')
        return self.executor.call(self.registry.get(resource_id), 'configure', phase=phase)

    def plan(self, resource_id, action='operate'):
        if ':' in resource_id:
            if action != 'operate':
                raise ConfigError('Existing engines accept only formal policy actions')
            proposal = {**self.bridge.preview(resource_id),'preview_id':secrets.token_urlsafe(24)}
            with State(self.layout.paths.state) as state:
                state.set('preview:' + resource_id, proposal)
            return proposal
        return self.executor.plan(resource_id, action).model_dump(mode='json')

    def submit(self, resource_id, *, action='operate', plan=None, source_run=None,preview_id=None):
        if preview_id is not None:
            if plan is not None or source_run is not None:raise ConfigError('Preview references cannot be combined with supplied plans or undo')
            with State(self.layout.paths.state) as state:plan=state.get('preview:'+resource_id)
            if not isinstance(preview_id,str) or not plan or not secrets.compare_digest(preview_id,plan.get('preview_id') or ''):
                raise ConfigError('Preview reference is missing or superseded; preview again')
        if ':' not in resource_id:
            return self.executor.submit(resource_id, action=action, plan=plan, source_run=source_run)
        if source_run or action != 'operate':
            raise ConfigError('Recover existing engines through their domain-specific interface, not generic undo')
        resource = self.bridge.get(resource_id)
        if not resource['enabled']:
            raise ConfigError('Resource is disabled or its engine is paused')
        if not plan or plan.get('status') != 'ready' or plan.get('resource_id') != resource_id or plan.get('configuration') != resource['policy']:
            raise ConfigError('Obtain a valid preview from the current existing engine first')
        request = {'legacy': True, 'resource_id': resource_id, 'configuration': resource['policy']}
        with State(self.layout.paths.state) as state:
            if state.get('preview:' + resource_id) != plan:
                raise ConfigError('Plan is not an existing-engine preview generated by the current platform')
            run_id = state.queue(resource_id, action, request, unique=True)
        event = threading.Event()
        with self.executor.mutex:
            self.executor.events[run_id] = event
        self.executor.pool.submit(self._legacy_run, run_id, event)
        return {'run_id': run_id, 'status': 'pending'}

    def _legacy_run(self, run_id, event):
        event=RunCancellation(self.layout.paths.state,run_id,event)
        try:
            with State(self.layout.paths.state) as state:
                request = state.claim(run_id)
                if request is None:
                    return
                result = self.bridge.execute(request['resource_id'], request['configuration'], event)
                state.finish_run(run_id, result.get('status', 'unknown'), result)
        except BaseException as error:
            # Work already submitted to system services may continue; do not falsely report all work cancelled.
            status = 'unknown' if isinstance(error, ProcessCancelled) else 'blocked' if isinstance(error, (ConfigError, BusyError)) else 'failed'
            with State(self.layout.paths.state) as state:
                state.finish_run(run_id, status, {'error': str(error), 'boundary': 'The domain engine final result is authoritative'})
        finally:
            with self.executor.mutex:
                self.executor.events.pop(run_id, None)

    def clean_snapshot(self):
        value=self.bridge.invoke('clean',['web-state'],timeout=30)
        if value['status']!='success':raise ConfigError('Failed to read the original Clean state: '+str(value.get('data',value)))
        result=value['data']
        with State(self.layout.paths.state) as state:
            row=state.db.execute("SELECT id,status,result FROM runs WHERE resource_id='clean:management' ORDER BY started DESC LIMIT 1").fetchone()
        if not row:job={'status':'idle'}
        elif row['status'] in {'pending','running'}:job={'status':'running','run_id':row['id']}
        elif row['status']=='success':
            value=json.loads(row['result'])
            job={'status':'finished','result':value.get('data',value),'run_id':row['id']}
        else:job={'status':'failed','error':row['result'],'run_id':row['id']}
        return {**result,'job':job}

    def clean_request(self, path, body):
        from machinepilot.clean_contract import validate_request
        validate_request(path,body)
        request={'legacy_clean':True,'path':path,'body':body}
        if len(json.dumps(request,ensure_ascii=False).encode())>130000:raise ConfigError('Clean compatibility request is too large')
        with State(self.layout.paths.state) as state:
            run_id=state.queue('clean:management',path,request,unique=True)
        event=threading.Event()
        with self.executor.mutex:self.executor.events[run_id]=event
        self.executor.pool.submit(self._clean_run,run_id,event)
        return {'status':'running','run_id':run_id}

    def _clean_run(self, run_id, event):
        event=RunCancellation(self.layout.paths.state,run_id,event)
        try:
            with State(self.layout.paths.state) as state:
                request=state.claim(run_id)
                if request is None:return
                result=self.bridge.invoke('clean',['web-request'],input_text=json.dumps({'path':request['path'],'body':request['body']},ensure_ascii=False),cancel_event=event)
                state.finish_run(run_id,result.get('status','unknown'),result)
        except BaseException as error:
            with State(self.layout.paths.state) as state:
                state.finish_run(run_id,'unknown' if isinstance(error,ProcessCancelled) else 'failed',{'error':str(error),'boundary':'The native Clean engine final state is authoritative'})
        finally:
            with self.executor.mutex:self.executor.events.pop(run_id,None)

    def history(self, limit=100):
        limit = min(500, max(1, limit))
        with State(self.layout.paths.state) as state:
            values = [dict(row, origin='platform') for row in state.history(limit)]
        values.extend(self.bridge.activity())
        return sorted(values, key=lambda item: item.get('started') or 0, reverse=True)[:limit]

    def run(self, run_id):
        with State(self.layout.paths.state) as state:
            row = state.db.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone()
        if not row:
            raise ConfigError('Platform task not found')
        return dict(row, result=json.loads(row['result']) if row['result'] else None)

    def usage(self):
        agents=[]
        def collect(value):
            if isinstance(value,dict):
                if value.get('cached') is True or value.get('model_called') is False:
                    return  # Retain historical responses as evidence; cached references must not count again as model calls or cost.
                if {'cost_usd','duration_seconds','status','usage'} <= value.keys():
                    agents.append(value)
                    return
                for child in value.values():collect(child)
            elif isinstance(value,list):
                for child in value:collect(child)
        with State(self.layout.paths.state) as state:
            rows=state.db.execute('SELECT result FROM runs WHERE result IS NOT NULL ORDER BY started DESC LIMIT 1000').fetchall()
        for row in rows:collect(json.loads(row['result']))
        known=[value['cost_usd'] for value in agents if value.get('cost_usd') is not None]
        return {'cost_usd':sum(known) if agents and len(known)==len(agents) else None,'known_cost_usd':sum(known) if known else None,
                'agent_results':len(agents),'unknown_cost_results':len(agents)-len(known),
                'coverage':'Runtime-reported usage in the latest 1000 platform runs; existing engine ledgers are excluded, and missing records do not imply free usage'}

    def overview(self):
        from machinepilot.plugins.smart_health.engine import collect
        resources = self.resources()
        with State(self.layout.paths.state) as state:
            counts = {row['status']: row['n'] for row in state.db.execute('SELECT status,COUNT(*) n FROM runs GROUP BY status')}
        return {'at': time.time(), 'system': collect(), 'resources': {'total': len(resources), 'enabled': sum(r['enabled'] for r in resources)},
                'runs': counts, 'activity': self.history(10),
                'ai_usage': self.usage(),
                'scheduler': self.scheduler.status() if self.scheduler else {'running': False, 'owner': 'Platform daemon not started'},
                'version': __version__}

    def automations(self):
        schedules = self.scheduler.views() if self.scheduler else {}
        return [{**resource, 'automation': schedules.get(resource['id'], {'next_run': None, 'state': 'external' if resource['schedule']['owner'] == 'systemd' else 'stopped'})}
                for resource in self.resources()]

    def runtimes(self):
        specs = self.registry.runtimes()
        from machinepilot.runtime_providers.router import CAPABILITIES
        harnesses = []
        for kind, command in [('microagent', None), ('claude', 'claude'), ('codex', 'codex'), ('opencode', 'opencode'), ('external', None)]:
            harnesses.append({'kind': kind, 'available': command is None or bool(shutil.which(command)),
                              'executable': shutil.which(command) if command else None,
                              'authenticated': None, 'live_model_tested': False, 'capabilities':CAPABILITIES[kind]})
        with State(self.layout.paths.state) as state:
            probes={name:state.get('provider-probe:'+name) for name in specs['providers']}
        probes={name:(value['result'] if value and value['configuration']==specs['providers'][name] else {'status':'unverified'}) for name,value in probes.items()}
        return {**specs, 'harnesses': harnesses, 'probes':probes}

    def probe_provider(self,name):
        spec=self.registry.runtimes()['providers'].get(name)
        if spec is None:raise ConfigError('provider is not configured')
        from machinepilot.runtime_providers.probe import check
        result=check(spec)
        with State(self.layout.paths.state) as state:
            state.set('provider-probe:'+name,{'configuration':spec,'result':result})
        return result

    def plugin_action(self, plugin_id, action):
        if action in {'disable', 'uninstall', 'rollback'}:
            if any(r['plugin'] == plugin_id and r['enabled'] for r in self.bridge.resources()):
                raise ConfigError('Existing engine still has enabled policies; pause through its domain entry point rather than only changing the catalog flag while timers keep running')
        if action in {'enable', 'disable'}:
            result = self.catalog.activate(plugin_id, action == 'enable')
        elif action in {'rollback', 'uninstall', 'restore'}:
            result = getattr(self.catalog, action)(plugin_id)
        else:
            raise ConfigError('Unsupported plugin action')
        if self.scheduler:
            self.scheduler.reload()
        return result

    def settings(self):
        path = self.layout.paths.config / 'settings.yaml'
        preferences = read_yaml(path) if path.exists() else {'theme': 'system', 'notifications': False}
        preferences = {**preferences, 'locale': 'en-US'}
        return {'preferences': preferences, 'paths': {'config': str(self.layout.paths.config), 'state': str(self.layout.paths.state), 'data': str(self.layout.data)},
                'version': __version__, 'recovered_unknown_runs': self.recovered,
                'scheduler': self.scheduler.status() if self.scheduler else {'running': False},
                'security': {'bind': 'loopback', 'third_party_sandbox': bool(shutil.which('bwrap')), 'new_resources_default': 'disabled'}}

    def save_settings(self, value):
        if set(value) != {'theme', 'notifications', 'locale'} or value['theme'] not in {'system', 'light', 'dark'} or type(value['notifications']) is not bool or value['locale'] not in {'en-US', 'zh-CN'}:
            raise ConfigError('Invalid interface settings format')
        atomic_yaml(self.layout.paths.config / 'settings.yaml', {**value, 'locale': 'en-US'})
        return self.settings()

    def close(self):
        if self.scheduler:
            self.scheduler.stop()
        self.executor.close()
