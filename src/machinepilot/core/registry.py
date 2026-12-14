"""Files are the single configuration source; legacy engines expose views without duplicating policies."""
import json
import os
import re
import tempfile
from pathlib import Path

import yaml

from machinepilot.config import ConfigError, atomic_json, read_json
from machinepilot.layout import Layout
from machinepilot.store import write_lock
from .models import Resource


class StrictLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    pairs = loader.construct_pairs(node, deep=True)
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ConfigError("YAML keys must be unique strings")
        result[key] = value
    return result


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def read_yaml(path):
    text = Path(path).read_text()
    if len(text.encode()) > 2 * 1024 * 1024:
        raise ConfigError("Configuration exceeds 2 MiB")
    value = yaml.load(text, Loader=StrictLoader)
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ConfigError("Configuration must be finite JSON-compatible data; recursive aliases are forbidden") from error
    return value


def atomic_yaml(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as stream:
            yaml.safe_dump(value, stream, allow_unicode=True, sort_keys=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class Registry:
    def __init__(self, layout: Layout):
        self.layout = layout
        self.directory = layout.paths.config / 'resources'

    def filename(self, resource_id):
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', resource_id):
            raise ConfigError('Invalid resource ID format')
        return self.directory / (resource_id + '.yaml')

    def get(self, resource_id):
        path = self.filename(resource_id)
        if not path.is_file() or path.is_symlink():
            raise ConfigError('Platform resource not found; use namespaced entry points for full-engine resources')
        return Resource.model_validate(read_yaml(path))

    def list(self):
        return [self.get(path.stem) for path in sorted(self.directory.glob('*.yaml'))]

    def save(self, resource, *, create=False, expected_revision=None):
        resource = Resource.model_validate(resource)
        with write_lock(self.layout.paths.state / 'configuration'):
            path = self.filename(resource.id)
            if path.exists():
                current = self.get(resource.id)
                if create:
                    raise ConfigError('Resource already exists')
                if expected_revision is None or current.revision != expected_revision:
                    raise ConfigError('Configuration changed; reload before saving')
                resource.revision = current.revision + 1
            elif not create:
                raise ConfigError('Resource does not exist')
            if create and resource.enabled:
                raise ConfigError('New resources must be registered as disabled first')
            if resource.path:
                if resource.plugin == 'smart-git':
                    for current in self.list():
                        if current.id != resource.id and current.plugin == resource.plugin and current.path == resource.path:
                            raise ConfigError('This repository already has a platform resource owner; a second Git queue is forbidden')
                from machinepilot.plugin_cli import resource_views
                for old in resource_views(self.layout.paths):
                    if old.get('path') and Path(old['path']).resolve() == Path(resource.path).resolve() and old['plugin'] == resource.plugin.removeprefix('smart-'):
                        raise ConfigError('This path already has a full-engine owner; a second queue is forbidden')
            atomic_yaml(path, resource.model_dump(mode='json'))
        return resource

    def runtimes(self):
        path = self.layout.paths.config / 'runtimes.yaml'
        return read_yaml(path) if path.exists() else {'runtimes': {}, 'providers': {}}

    def save_runtimes(self, value):
        if not isinstance(value, dict) or set(value) != {'runtimes', 'providers'} or not all(isinstance(v, dict) for v in value.values()):
            raise ConfigError('Runtime configuration requires runtimes/providers mappings')
        # Store only credential references, never plaintext authentication in API-readable configuration.
        def secrets(data):
            if isinstance(data, dict):
                for key, item in data.items():
                    if key.lower() in {'api_key', 'token', 'password', 'auth_token'}:
                        raise ConfigError('Only credential references such as api_key_env/password_env are allowed')
                    secrets(item)
            elif isinstance(data, list):
                for item in data:
                    secrets(item)
        secrets(value)
        from machinepilot.runtime_providers.configuration import validate
        value = validate(value)
        with write_lock(self.layout.paths.state / 'configuration'):
            atomic_yaml(self.layout.paths.config / 'runtimes.yaml', value)
