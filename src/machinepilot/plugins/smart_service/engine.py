"""Manage registered services through systemd/Compose, without a second service daemon."""
import re
import socket
import time
from urllib.parse import urlparse

import httpx

from machinepilot.config import ConfigError
from machinepilot.core.models import ActionPlan, ExecutionResult


def _target(resource,context):
    policy=resource.policy
    if policy.get('backend','systemd-user')=='systemd-user':
        unit=policy.get('unit') or ''
        if not re.fullmatch(r'[A-Za-z0-9_@.:-]+\.service',unit) or '..' in unit or unit.startswith('-'):
            raise ConfigError('Requires an explicitly registered user .service name, not wildcards or system units')
        return ['/usr/bin/systemctl','--user'],unit
    path=context.path(policy.get('compose_file',''),content=True)
    if not path.is_file():raise ConfigError('Compose file does not exist')
    service=policy.get('service','')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',service):raise ConfigError('Requires an explicit Compose service')
    return ['docker','compose','--file',str(path)],service


def _checks(policy,context):
    checks=[]
    if policy.get('health_url') or policy.get('tcp_port',0):
        context.need('network')
    if policy.get('health_url'):
        url=policy['health_url'];parsed=urlparse(url)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password:
            raise ConfigError('Health checks require an HTTP(S) URL without credentials')
        try:
            from machinepilot.runtime_providers.providers import http_proxy
            with httpx.Client(timeout=5,follow_redirects=False,trust_env=False,proxy=http_proxy(url)) as client:
                with client.stream('GET',url) as response:
                    code=response.status_code  # Only the response status is needed; never read an unbounded health-check body.
            checks.append({'type':'http','status':'healthy' if 200<=code<400 else 'unhealthy','code':code})
        except httpx.HTTPError as error:
            checks.append({'type':'http','status':'unhealthy','reason':type(error).__name__})
    if policy.get('tcp_port',0):
        try:
            with socket.create_connection((policy.get('tcp_host','127.0.0.1'),policy['tcp_port']),timeout=3):pass
            checks.append({'type':'tcp','status':'healthy'})
        except OSError:
            checks.append({'type':'tcp','status':'unhealthy','reason':'TCP connection failed'})
    return checks


def discover(resource,context):
    command,target=_target(resource,context)
    if resource.policy.get('backend','systemd-user')=='systemd-user':
        result=context.command([*command,'show',target,'--property=LoadState,ActiveState,SubState,MainPID'],timeout=15)
        if result['returncode']:
            return {'status':'unknown','reason':'Cannot read user systemd state','target':target,'checks':[]}
        properties=dict(line.split('=',1) for line in result['stdout'].splitlines() if '=' in line)
        if properties.get('LoadState')!='loaded':
            return {'status':'unknown','reason':'Registered unit is not loaded; never create or install it automatically','target':target,'properties':properties,'checks':[]}
        active=properties.get('ActiveState')=='active'
    else:
        result=context.command([*command,'ps','--format','json',target],timeout=20)
        if result['returncode']:return {'status':'unknown','reason':'Failed to read Compose state','checks':[]}
        import json
        text=result['stdout'].strip()
        try:
            rows=json.loads(text) if text.startswith('[') else [json.loads(line) for line in text.splitlines() if line]
        except ValueError:return {'status':'unknown','reason':'Compose returned unknown JSON','checks':[]}
        active=bool(rows) and all(row.get('State')=='running' for row in rows)
        properties={'containers':rows}
    try:
        checks=_checks(resource.policy,context) if active else []
    except ConfigError as error:
        return {'status':'unknown','reason':str(error),'target':target,'active':active,'properties':properties,'checks':[]}
    healthy=active and all(check['status']=='healthy' for check in checks)
    return {'status':'healthy' if healthy else 'unhealthy','target':target,'active':active,'properties':properties,'checks':checks,'verification':'configured-checks' if checks else 'service-state-only'}


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    desired=resource.policy.get('desired_state','active')
    required=['service_restart']
    if snapshot['status']=='unknown':
        return ActionPlan(resource_id=resource.id,plugin=resource.plugin,configuration=resource.model_dump(mode='json'),snapshot=snapshot,status='blocked',warnings=[snapshot.get('reason','Unknown state')])
    operation='stop' if desired=='stopped' else ('restart' if snapshot.get('active') else 'start')
    needed=(snapshot.get('active') if desired=='stopped' else snapshot['status']!='healthy')
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
                      actions=[{'type':'service','operation':operation}] if needed else [],required_permissions=required if needed else [],status='ready' if needed else 'unchanged')


def execute(resource,proposal,context):
    if not proposal.actions:return ExecutionResult(status='skipped',message='Service already matches its registered desired state',data=proposal.snapshot)
    context.need('service_restart')
    policy=resource.policy
    previous=context.state.get('recoveries',[])
    recent=[at for at in previous if at>time.time()-3600]
    if len(recent)>=policy.get('max_recoveries_per_hour',2):raise ConfigError('Registered hourly recovery limit reached; no further retries')
    if recent and time.time()-max(recent)<policy.get('cooldown_seconds',300):raise ConfigError('Recovery cooldown has not ended')
    current=discover(resource,context)
    if current['status']=='unknown':raise ConfigError('Current state is unknown; old recovery plan cannot execute')
    if current['properties']!=proposal.snapshot['properties']:raise ConfigError('Service identity or state changed; create a new plan')
    command,target=_target(resource,context)
    # Record recovery intent before invocation; unknown outcomes consume the limit too, preventing restart loops.
    context.state.set('recoveries',[*recent,time.time()])
    result=context.command([*command,proposal.actions[0]['operation'],target],timeout=60)
    if result['returncode']:
        return ExecutionResult(status='failed',message='Service operation failed; no automatic replay',data={'returncode':result['returncode']})
    after=discover(resource,context)
    expected=(not after.get('active')) if policy.get('desired_state','active')=='stopped' else after['status']=='healthy'
    data={'before':current,'after':after,'operation':proposal.actions[0]['operation']}
    if resource.permissions.read_content and policy.get('backend','systemd-user')=='systemd-user':
        logs=context.command(['/usr/bin/journalctl','--user','-u',target,'-n',str(min(policy.get('log_lines',50),200)),'--no-pager'],timeout=15)
        data['logs']=logs['stdout'] if logs['returncode']==0 else None
    return ExecutionResult(status='success' if expected else 'partial',message='Service operation executed and rechecked; see results for actual health',data=data)
