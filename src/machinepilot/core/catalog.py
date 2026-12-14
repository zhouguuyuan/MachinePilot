"""Declarative plugin catalog and pinned installation; reading the catalog does not import third-party code."""
import os
import json
from pathlib import Path
import re
import shutil
import tempfile
import tomllib

from jsonschema import Draft202012Validator

from machinepilot.config import ConfigError, atomic_json, read_json
from machinepilot.process import run_process
from machinepilot.store import write_lock, BusyError
from .state import State
from .models import Manifest

BUILTINS = Path(__file__).resolve().parents[1] / 'plugins'


def manifest_at(directory):
    directory = Path(directory)
    path = directory / 'plugin.toml'
    if path.is_symlink():
        raise ConfigError('manifest must not be a symlink')
    if path.stat().st_size > 131072:
        raise ConfigError('manifest is too large')
    value = tomllib.loads(path.read_text())
    manifest = Manifest.model_validate(value.get('plugin', value))
    entry = directory / manifest.entrypoint
    if entry.resolve().parent != directory.resolve() and not entry.resolve().is_relative_to(directory.resolve()):
        raise ConfigError('Entry point escapes the plugin directory')
    schema = directory / 'policy.schema.json'
    if schema.is_symlink() or not schema.resolve().is_relative_to(directory.resolve()):
        raise ConfigError('Plugin Schema must not be an external link')
    if any(part.is_symlink() for part in [entry, *entry.parents] if part.is_relative_to(directory)):
        raise ConfigError('Plugin entry point must not contain symlinks')
    Draft202012Validator.check_schema(read_json(schema))
    if manifest.type != 'policy-pack' and not entry.is_file():
        raise ConfigError('Plugin entry point does not exist')
    return manifest


class Catalog:
    def __init__(self, layout):
        self.layout = layout
        self.root = layout.data / 'extensions'
        self.state = layout.paths.config / 'extensions.json'

    def settings(self):
        return read_json(self.state) if self.state.exists() else {'extensions': {}, 'builtins': {}}

    def directory(self, plugin_id, *, require_enabled=True):
        records = self.settings()
        external = records['extensions'].get(plugin_id)
        if external:
            if require_enabled and not external['enabled']:
                raise ConfigError('Plugin is disabled')
            return self.root / plugin_id / external['version']
        path = BUILTINS / plugin_id.replace('-', '_')
        if not (path / 'plugin.toml').is_file():
            raise ConfigError('Plugin is not installed')
        if require_enabled and not self._builtin_active(plugin_id, records):
            raise ConfigError('Built-in plugin is disabled; install/enable it first')
        return path

    def _builtin_active(self, plugin_id, settings):
        if plugin_id in settings['builtins']:
            return settings['builtins'][plugin_id]
        return (plugin_id == 'smart-clean' and self.layout.clean_config.exists()) or (plugin_id == 'smart-git' and (self.layout.git_config / 'policy.json').exists())

    def list(self):
        settings = self.settings()
        records = []
        for path in sorted(BUILTINS.glob('smart_*/plugin.toml')):
            manifest = manifest_at(path.parent)
            records.append(self._view(manifest, path.parent, self._builtin_active(manifest.id, settings), True))
        for plugin_id, saved in settings['extensions'].items():
            directory = self.root / plugin_id / saved['version']
            manifest = manifest_at(directory)
            records.append(self._view(manifest, directory, saved['enabled'], False))
        for plugin_id,saved in settings.get('removed',{}).items():
            directory=self.root/plugin_id/saved['version']
            records.append({**self._view(manifest_at(directory),directory,False,False),'installed':False,'removed':True})
        return records

    def _view(self, manifest, directory, active, builtin):
        missing = [name for name in manifest.dependencies if shutil.which(name) is None]
        return {**manifest.model_dump(), 'enabled': active, 'installed': active if builtin else True,
                'builtin': builtin, 'directory': str(directory), 'available': not missing,
                'missing_dependencies': missing, 'isolation': 'existing-engine' if manifest.id in {'smart-clean', 'smart-git'} else 'resource-worker'}

    def validate_policy(self, plugin_id, policy):
        directory = self.directory(plugin_id, require_enabled=False)
        if manifest_at(directory).type != 'management-plugin':
            raise ConfigError('Resources can reference only management-plugin; Runtimes and policy packs are not resource execution engines')
        errors = sorted(Draft202012Validator(read_json(directory / 'policy.schema.json')).iter_errors(policy), key=lambda e: str(e.path))
        if errors:
            raise ConfigError('Policy error: ' + '; '.join(f'{list(e.path)}: {e.message}' for e in errors[:8]))

    def _idle(self, plugin_id):
        with State(self.layout.paths.state) as state:
            for row in state.db.execute("SELECT q.request FROM runs r JOIN run_requests q ON q.run_id=r.id WHERE r.status IN ('pending','running')"):
                request=json.loads(row['request'])
                if request.get('resource',{}).get('plugin')==plugin_id or plugin_id in request.get('execution_pin',{}).get('runtime_extensions',{}):
                    raise BusyError('Extension is referenced by queued/running tasks; wait or cancel before switching versions')

    def activate(self, plugin_id, enabled=True):
        with write_lock(self.layout.paths.state / 'extensions'):
            if not enabled:self._idle(plugin_id)
            settings = self.settings()
            external = settings['extensions'].get(plugin_id)
            if external:
                external['enabled'] = bool(enabled)
            else:
                self.directory(plugin_id, require_enabled=False)
                settings['builtins'][plugin_id] = bool(enabled)
            atomic_json(self.state, settings)
        return {'status': 'success', 'id': plugin_id, 'enabled': bool(enabled)}

    def install(self, source, *, ref=None, grant=()):
        if str(source).startswith('bundled:'):
            relative=Path(str(source).split(':',1)[1])
            if relative.is_absolute() or '..' in relative.parts:raise ConfigError('Built-in example path escapes its scope')
            source=Path(__file__).resolve().parents[1]/'marketplace/examples'/relative
        if str(source).startswith(('https://', 'http://', 'git@')):
            if not re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?', str(source)) or not ref:
                raise ConfigError('Remote installation requires an explicit GitHub HTTPS repository and pinned ref')
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}', str(ref)) or '..' in str(ref):
                raise ConfigError('Invalid pinned ref; command options and parent traversal are forbidden')
            remote = True
        else:
            remote = False
            source = Path(source).expanduser().resolve(strict=True)
            if not source.is_dir():
                raise ConfigError('Local extension source must be a directory')
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=self.root, prefix='.stage-') as temporary:
            staged = Path(temporary) / 'package'
            commit = None
            if remote:
                git_env = {key: value for key, value in os.environ.items() if key in {'PATH', 'HOME', 'LANG', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR'}}
                git_env.update(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', HTTPS_PROXY='http://127.0.0.1:7890', HTTP_PROXY='http://127.0.0.1:7890')
                result = run_process(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', 'clone', '--no-checkout', '--filter=blob:none', '--', str(source), str(staged)], timeout=180, env=git_env)
                if result['returncode']:
                    raise ConfigError('GitHub source fetch failed; no replay through another source')
                result = run_process(['git', '-C', str(staged), '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', 'checkout', '--detach', str(ref)], timeout=90, env=git_env)
                if result['returncode']:
                    raise ConfigError('Pinned version does not exist')
                commit = run_process(['git', '-C', str(staged), 'rev-parse', 'HEAD'])['stdout'].strip()
            else:
                # Do not follow source-tree links or run setup.py/npm scripts.
                for base, dirs, files in os.walk(source, followlinks=False):
                    dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__', '.venv', 'node_modules'}]
                    for name in [*dirs, *files]:
                        if (Path(base) / name).is_symlink():
                            raise ConfigError('Extension source contains symlinks; copying refused')
                shutil.copytree(source, staged, ignore=shutil.ignore_patterns('.git', '__pycache__', '.venv', 'node_modules'))
            # Remote checkout and local copying share content boundaries; do not read external links or run Git filters.
            total = 0
            count = 0
            for base, dirs, files in os.walk(staged, followlinks=False):
                dirs[:] = [name for name in dirs if name != '.git']
                for name in [*dirs, *files]:
                    path = Path(base) / name
                    if path.is_symlink():raise ConfigError('Extension source contains symlinks; installation refused')
                    count += 1
                    if path.is_file():total += path.stat().st_size
                    if count > 20000 or total > 64 * 1024 * 1024:raise ConfigError('Extension exceeds installation file-count or byte budget')
            manifest = manifest_at(staged)
            if (BUILTINS / manifest.id.replace('-', '_') / 'plugin.toml').exists():
                raise ConfigError('Third-party extensions cannot override built-in plugin IDs')
            if set(manifest.permissions) - set(grant):
                raise ConfigError('Plugin permissions not explicitly granted: ' + ', '.join(sorted(set(manifest.permissions) - set(grant))))
            if manifest.type == 'policy-pack':
                if manifest.permissions or any(p.suffix in {'.py', '.sh', '.js', '.exe'} for p in staged.rglob('*')):
                    raise ConfigError('Policy packs may contain only data, not executable scripts or permissions')
                self._pack(staged, manifest.id)
            with write_lock(self.layout.paths.state / 'extensions'):
                self._idle(manifest.id)
                settings = self.settings()
                target = self.root / manifest.id / manifest.version
                if target.exists():
                    raise ConfigError('This extension version already exists; overwrite refused')
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.rename(staged, target)
                previous = settings['extensions'].get(manifest.id)
                settings.get('removed', {}).pop(manifest.id, None)
                settings['extensions'][manifest.id] = {'version': manifest.version, 'previous': previous['version'] if previous else None,
                    'enabled': False, 'type': manifest.type, 'source': str(source), 'commit': commit, 'permissions': list(grant)}
                atomic_json(self.state, settings)
        return {'status': 'success', 'id': manifest.id, 'version': manifest.version, 'enabled': False, 'commit': commit}

    def policy_pack(self, plugin_id):
        return self._pack(self.directory(plugin_id, require_enabled=False), plugin_id)

    def _pack(self, directory, plugin_id):
        if manifest_at(directory).type != 'policy-pack':
            raise ConfigError('Not a policy-pack')
        value = read_json(directory / 'pack.json')
        if set(value) != {'resources'} or not isinstance(value['resources'], list) or not 1 <= len(value['resources']) <= 32:
            raise ConfigError('Policy packs require 1–32 resource proposals')
        def safe(data):
            if isinstance(data, dict):
                for key, item in data.items():
                    if key in {'permissions', 'enabled', 'api_key', 'token', 'password', 'argv', 'command'} or (key == 'validation_commands' and item):
                        raise ConfigError('Policy packs must not include permissions, enablement switches, credentials, or executable commands')
                    safe(item)
            elif isinstance(data, list):
                for item in data:safe(item)
            elif isinstance(data, str) and (data.startswith(('/', '~/', '\\\\')) or len(data) > 8192):
                raise ConfigError('Policy packs must not include absolute private paths or oversized text')
        safe(value)
        from .models import Resource
        proposals = []
        for data in value['resources']:
            resource = Resource.model_validate(data)
            self.validate_policy(resource.plugin, resource.policy)
            proposals.append(resource.model_dump(mode='json'))
        return {'id': plugin_id, 'resources': proposals, 'enabled': False, 'applied': False}

    def restore(self, plugin_id):
        with write_lock(self.layout.paths.state / 'extensions'):
            self._idle(plugin_id)
            settings=self.settings()
            saved=settings.get('removed',{}).get(plugin_id)
            if not saved:raise ConfigError('No retained uninstalled extension; explicitly install a new version')
            manifest_at(self.root/plugin_id/saved['version'])
            saved['enabled']=False
            settings['extensions'][plugin_id]=saved
            del settings['removed'][plugin_id]
            atomic_json(self.state,settings)
        return {'status':'success','id':plugin_id,'version':saved['version'],'enabled':False}

    def rollback(self, plugin_id):
        with write_lock(self.layout.paths.state / 'extensions'):
            self._idle(plugin_id)
            settings = self.settings()
            saved = settings['extensions'].get(plugin_id)
            if not saved or not saved.get('previous'):
                raise ConfigError('No rollback version available')
            saved['version'], saved['previous'] = saved['previous'], saved['version']
            saved['enabled'] = False
            atomic_json(self.state, settings)
        return {'status': 'success', 'id': plugin_id, 'enabled': False}

    def uninstall(self, plugin_id):
        with write_lock(self.layout.paths.state / 'extensions'):
            self._idle(plugin_id)
            settings = self.settings()
            if plugin_id in settings['extensions']:
                # Retain installed code for explicit rollback; remove the active record without deleting resources/history.
                saved = settings['extensions'].pop(plugin_id)
                settings.setdefault('removed', {})[plugin_id] = saved
            else:
                self.directory(plugin_id, require_enabled=False)
                settings['builtins'][plugin_id] = False
            atomic_json(self.state, settings)
        return {'status': 'success', 'retained': ['policies', 'history', 'version-files']}
