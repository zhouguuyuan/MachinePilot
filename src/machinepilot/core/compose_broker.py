"""Manage only existing rootless containers with Compose labels; never expose Docker sockets to workers."""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager

from machinepilot.config import ConfigError
from machinepilot.process import run_process
from .rpc import endpoint


PROJECT='com.docker.compose.project'
SERVICE='com.docker.compose.service'
FILES='com.docker.compose.project.config_files'


def contract(resource):
    policy=resource.policy
    if not resource.permissions.read_content:raise ConfigError('Compose registration file associations require read_content permission')
    path=Path(policy.get('compose_file',''))
    roots=[resource.path,*resource.permissions.read_paths]
    if not path.is_absolute() or path.resolve()!=path or not path.is_file() or not any(root and path.is_relative_to(Path(root)) for root in roots):
        raise ConfigError('Compose files must be inside an explicitly authorized symlink-free resource path')
    project,service=policy.get('compose_project',''),policy.get('service','')
    if not all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}',value) for value in (project,service)):
        raise ConfigError('Compose requires explicit compose_project and service labels; deployments are not created implicitly')
    host=policy.get('docker_host','')
    if not host.startswith('unix://'):raise ConfigError('An explicit rootless docker_host=unix:///run/user/UID/docker.sock is required')
    socket=Path(host.removeprefix('unix://'))
    runtime=Path('/run/user')/str(os.getuid())
    if not socket.is_absolute() or socket.resolve()!=socket or not socket.is_relative_to(runtime):
        raise ConfigError('Only rootless sockets under the current user /run/user/UID are accepted; rootful/TCP Docker is forbidden')
    try:info=socket.stat()
    except OSError as error:raise ConfigError('Registered rootless Docker socket does not exist or is unreadable') from error
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.getuid():raise ConfigError('Docker socket is not a Unix socket owned by the current user')
    executable=shutil.which('docker')
    if not executable:raise ConfigError('docker CLI is missing; Docker is not installed or started automatically')
    return path,project,service,host,executable


@contextmanager
def broker(resource,*,write=False,cancel_event=None):
    path,project,service,host,executable=contract(resource)
    # Do not read ~/.docker credentials or default context, or execute include/env_file/build from Compose files.
    with tempfile.TemporaryDirectory(prefix='mach-docker-config-') as configuration:
        prefix=[executable,'--config',configuration,'--host',host]
        def command(args):
            result=run_process([*prefix,*args],env={key:value for key,value in os.environ.items() if key in {'PATH','LANG','LC_ALL'}},timeout=30,max_output_bytes=256*1024,cancel_event=cancel_event)
            if result['returncode']:raise ConfigError('Fixed rootless Docker operation did not complete; raw stderr may contain credentials and is not logged; no retry')
            return result
        def containers():
            options=json.loads(command(['info','--format','{{json .SecurityOptions}}'])['stdout'])
            if not isinstance(options,list) or not any('rootless' in str(value) for value in options):raise ConfigError('Registered Docker daemon is not verified as rootless; management refused')
            ids=command(['ps','--all','--no-trunc','--filter','label='+PROJECT+'='+project,'--filter','label='+SERVICE+'='+service,'--format','{{.ID}}'])['stdout'].splitlines()
            if len(ids)>64 or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in ids):raise ConfigError('Container identity format/count exceeds the registration budget')
            if not ids:return []
            template='{"ID":{{json .Id}},"State":{{json .State.Status}},"Labels":{{json .Config.Labels}}}'
            rows=[json.loads(line) for line in command(['inspect','--format',template,*ids])['stdout'].splitlines()]
            if {row.get('ID') for row in rows}!=set(ids):raise ConfigError('Docker returned incomplete container identities')
            for row in rows:
                labels=row.get('Labels') or {}
                if labels.get(PROJECT)!=project or labels.get(SERVICE)!=service or labels.get(FILES)!=str(path):
                    raise ConfigError('Existing container labels do not match the registered project/service/single Compose file; takeover refused')
            return rows
        def dispatch(value):
            argv=value.get('argv')
            fixed=['docker','compose','--file',str(path)]
            if set(value)!={'argv'} or not isinstance(argv,list) or argv[:4]!=fixed:raise ConfigError('Compose interface rejects unregistered commands')
            suffix=argv[4:]
            if suffix==['ps','--format','json',service]:
                return {'returncode':0,'stdout':json.dumps(containers()),'stderr':'','truncated':False}
            if not write or not resource.permissions.service_restart or suffix not in [[action,service] for action in ('start','stop','restart')]:
                raise ConfigError('Compose recovery is unauthorized; only start/stop/restart of existing containers is supported, not up/build/exec')
            rows=containers()
            if not rows:raise ConfigError('No deployed containers match registered labels; services are not created automatically')
            return command(['container',suffix[0],*[row['ID'] for row in rows]])
        with endpoint(dispatch,prefix='mach-compose-',request_limit=8192,response_limit=2*1024*1024,timeout=65) as socket_path:
            yield socket_path
