"""Restic backend: restore into new directories, authorize retention/reclamation separately, and require database consistency contracts."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import quote

from machinepilot.config import ConfigError, atomic_json
from machinepilot.core.models import ActionPlan, ExecutionResult


def _base(resource,context,*,write=False):
    policy=resource.policy
    repository=policy['repository']
    if repository.startswith('/'):
        repository_path=context.path(repository,write=write)
        source=Path(resource.path)
        if repository_path==source or repository_path.is_relative_to(source) or source.is_relative_to(repository_path):
            raise ConfigError('Backup repository must not overlap the source scope')
    else:
        context.need('network')
        if '@' in repository.split('://')[-1].split('/')[0] and '://' in repository:
            raise ConfigError('Repository URLs must not embed passwords; use environment variables or controlled credential files')
    env={}
    if policy.get('password_env'):
        env['RESTIC_PASSWORD']=context.secret(policy['password_env'])
    elif policy.get('password_file'):
        path=context.path(policy['password_file'])
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            raise ConfigError('Password reference requires a regular file private to the current user')
        env['RESTIC_PASSWORD_FILE']=str(path)
    else:
        raise ConfigError('Requires a password_env or password_file credential reference')
    env['RESTIC_CACHE_DIR']=str(context.state.state/'restic-cache')
    executable=shutil.which('restic')
    if not executable:
        raise ConfigError('Restic is not installed; complete user-level backend setup first')
    # Read-only repository access must not implicitly create restic locks; the platform retains its resource-path lease, which does not cover external writers.
    return [executable,'--repo',repository,'--json',*(['--no-lock'] if not write else [])],env


def _json(result):
    if result['returncode']:
        raise ConfigError(f'restic failed (exit code {result["returncode"]}); partial backups and lock conflicts are not success')
    text=result['stdout'].strip()
    try:
        return json.loads(text)
    except ValueError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def _databases(root):
    found=[];count=0
    for base,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[name for name in dirs if name not in {'.git','node_modules','.venv','__pycache__'} and not (Path(base)/name).is_symlink()]
        count+=len(files)+len(dirs)
        if count>20000:raise ConfigError('Database preflight exceeds the budget; narrow the backup resource')
        for name in files:
            path=Path(base)/name
            if path.suffix.lower() in {'.db','.sqlite','.sqlite3','.duckdb'}:
                if path.is_symlink():raise ConfigError('Database paths must not be symlinks')
                found.append(path)
    return found


def discover(resource,context):
    root=context.path(resource.path)
    databases=_databases(root)
    return {'root':str(root),'databases':[str(path.relative_to(root)) for path in databases],
            'database_mode':resource.policy.get('database_mode','refuse'),'backend':'restic',
            'backend_available':shutil.which('restic') is not None}


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    mode=resource.policy.get('database_mode','refuse')
    warnings=[]
    if snapshot['databases'] and mode=='refuse':warnings.append('Resource contains databases; require online snapshots or an explicit quiescence contract, never direct copying')
    if mode=='quiescent' and not resource.policy.get('database_quiescent',False):warnings.append('Database quiescence was not declared; file copying refused')
    if mode=='sqlite-online' and any(Path(value).suffix.lower()=='.duckdb' for value in snapshot['databases']):warnings.append('DuckDB cannot use the SQLite online adapter; require application export or a quiescence contract')
    required={'operate':['backup'],'init':['backup'],'check':[],'snapshots':[],'restore':['restore'],'retain':['permanent_delete']}.get(action)
    if required is None:raise ConfigError('Unknown backup action')
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
        actions=[{'type':'restic','operation':action}],required_permissions=required,warnings=warnings,
        status='blocked' if (warnings and action=='operate') or not snapshot['backend_available'] else 'ready')


def execute(resource,proposal,context):
    for permission in proposal.required_permissions:context.need(permission)
    command,env=_base(resource,context,write=proposal.action in {'operate','init','retain'})
    policy=resource.policy
    if proposal.action in {'snapshots','check','init'}:
        data=_json(context.command([*command,proposal.action],env=env))
        return ExecutionResult(status='success',data={'result':data},message='restic '+proposal.action+' completed')
    if proposal.action=='retain':
        args=['forget','--group-by','host,paths','--tag','machinepilot:'+resource.id,'--keep-daily',str(policy.get('keep_daily',7)),'--keep-weekly',str(policy.get('keep_weekly',4)),'--keep-monthly',str(policy.get('keep_monthly',6))]
        # Forget and prune are irreversible; authorization covers both, but failures are never replayed automatically.
        forgotten=_json(context.command([*command,*args],env=env))
        pruned=_json(context.command([*command,'prune'],env=env))
        checked=_json(context.command([*command,'check'],env=env))
        return ExecutionResult(status='success',data={'forgotten':forgotten,'pruned':pruned,'check':checked})
    if proposal.action=='restore':
        target=policy.get('restore_directory')
        if not target:raise ConfigError('Restore requires an explicit new restore_directory')
        target=context.path(target,write=True)
        if target.exists():raise ConfigError('Restore target must not exist; existing directories are never overwritten')
        requested=policy.get('snapshot_id')
        snapshot=context.state.get('snapshot:'+requested) if requested else context.state.get('last_snapshot')
        if requested and snapshot is None:
            import re
            if not re.fullmatch(r'[a-f0-9]{8,64}',requested):raise ConfigError('snapshot_id must be an explicit snapshot ID, not latest or command options')
            records=_json(context.command([*command,'snapshots','--tag','machinepilot:'+resource.id],env=env))
            matches=[item for item in records if item['id'].startswith(requested)]
            if len(matches)!=1:raise ConfigError('Snapshot is missing, belongs to another resource, or has an ambiguous short ID')
            snapshot={'id':matches[0]['id'],'sqlite':[]}
            for path in matches[0].get('paths',[]):
                if '/database-snapshots/' not in path:continue
                mapping=_json(context.command([*command,'dump',snapshot['id'],path.rstrip('/')+'/backup-map.json'],env=env))
                for item in mapping.get('sqlite',[]):
                    for key in ('source','snapshot'):
                        value=Path(item[key])
                        if not value.is_absolute() or '..' in value.parts:raise ConfigError('Snapshot database mapping contains nonabsolute paths or parent traversal')
                    snapshot['sqlite'].append(item)
        if not snapshot:raise ConfigError('No known successful snapshot; list snapshots and explicitly select snapshot_id first')
        target.mkdir(parents=True,mode=0o700)
        restored=_json(context.command([*command,'restore',snapshot['id'],'--target',str(target),'--overwrite','never'],env=env))
        for item in snapshot.get('sqlite',[]):
            staged=target/str(Path(item['snapshot']).relative_to('/'))
            original=target/str(Path(item['source']).relative_to('/'))
            if original.exists():raise ConfigError('Database restore target exists; no overwrite')
            if staged.is_symlink() or staged.resolve()!=staged or not staged.is_file():raise ConfigError('Online database snapshot is missing or its path is untrusted')
            from machinepilot.plugins.smart_organizer.engine import _mkdir
            from machinepilot.plugins.clean import directory
            _mkdir(target,original.relative_to(target).parent)
            with directory(original.parent) as descriptor:
                fd=os.open(original.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=descriptor)
            with staged.open('rb') as source,os.fdopen(fd,'wb') as destination:shutil.copyfileobj(source,destination)
        return ExecutionResult(status='success',data={'snapshot':snapshot['id'],'target':str(target),'result':restored})
    root=context.path(resource.path)
    current=discover(resource,context)
    if current['databases']!=proposal.snapshot['databases']:
        raise ConfigError('Database set changed; repeat preflight before backup')
    args=['backup','--tag','machinepilot:'+resource.id,str(root)]
    for pattern in policy.get('exclude',[]):args+=['--exclude',pattern]
    sqlite=[]
    if current['databases'] and policy.get('database_mode','refuse')=='sqlite-online':
        staging=context.state.state/'database-snapshots'/context.run_id
        staging.mkdir(parents=True,mode=0o700)
        for relative in current['databases']:
            source=root/relative;target=staging/relative
            target.parent.mkdir(parents=True,exist_ok=True)
            deadline=time.monotonic()+30
            def progress(status,remaining,total):
                if time.monotonic()>deadline:raise ConfigError('Online database snapshot timed out; ordinary file copying was not performed')
            with sqlite3.connect('file:'+quote(str(source))+'?mode=ro',uri=True,timeout=5) as live,sqlite3.connect(target) as destination:
                live.backup(destination,pages=256,progress=progress,sleep=0.05)
            sqlite.append({'source':str(source),'snapshot':str(target)})
            for suffix in ('','-wal','-shm','-journal'):args+=['--exclude',str(source)+suffix]
        atomic_json(staging/'backup-map.json',{'sqlite':sqlite})
        args.append(str(staging))
    data=_json(context.command([*command,*args],env=env))
    messages=data if isinstance(data,list) else [data]
    summary=next((item for item in reversed(messages) if item.get('message_type')=='summary'),None)
    if not summary or not summary.get('snapshot_id'):raise ConfigError('Restic returned no successful snapshot; completion cannot be fabricated')
    snapshot_record={'id':summary['snapshot_id'],'sqlite':sqlite,'at':time.time()}
    context.state.set('last_snapshot',snapshot_record)
    context.state.set('snapshot:'+summary['snapshot_id'],snapshot_record)
    return ExecutionResult(status='success',message='Versioned snapshot completed',data={'snapshot_id':summary['snapshot_id'],'summary':summary,'sqlite':sqlite})
