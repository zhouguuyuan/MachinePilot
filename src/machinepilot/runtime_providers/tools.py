"""Six MicroAgent read-only tools with per-call authorization, openat, symlink protection, and cumulative byte budgets."""
import fnmatch
import json
import os
from pathlib import Path
import stat
import time

from jsonschema import Draft202012Validator
from machinepilot.config import ConfigError
from machinepilot.plugins.clean import directory, protected


PATH_SCHEMA = {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False}
SCHEMAS = {
    'list_directory': PATH_SCHEMA,
    'stat_file': PATH_SCHEMA,
    'read_file': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'max_bytes': {'type': 'integer', 'minimum': 1, 'maximum': 16384}}, 'required': ['path'], 'additionalProperties': False},
    'search_files': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'pattern': {'type': 'string', 'maxLength': 160}}, 'required': ['path', 'pattern'], 'additionalProperties': False},
    'get_resource_state': {'type': 'object', 'properties': {}, 'additionalProperties': False},
    'get_policy': {'type': 'object', 'properties': {}, 'additionalProperties': False},
}
DESCRIPTIONS = {'list_directory': 'List bounded metadata in explicitly authorized directories without reading file contents', 'stat_file': 'Read metadata for explicitly authorized ordinary objects', 'read_file': 'Read bounded UTF-8 text with separate content permission; never read credentials', 'search_files': 'Search filenames within authorized directories, never file contents', 'get_resource_state': 'Read host-provided state for this resource', 'get_policy': 'Read the declared policy for this resource'}


class Tools:
    def __init__(self, request):
        self.request = request
        self.used_bytes = 0
        unknown = set(request.allowed_tools) - SCHEMAS.keys()
        if unknown:
            raise ConfigError('Unsupported tools requested: ' + ','.join(sorted(unknown)))
        self.roots = []
        for root in request.read_paths:
            path = Path(root)
            if not path.is_absolute() or path.resolve() != path or str(path) == '/':
                raise ConfigError('Tool authorization paths must be absolute, symlink-free, and not filesystem roots')
            self.roots.append(path)

    def declarations(self):
        return [{'name': name, 'description': DESCRIPTIONS[name], 'input_schema': SCHEMAS[name]} for name in self.request.allowed_tools]

    def path(self, value):
        path = Path(value)
        if not path.is_absolute() or '..' in path.parts or path.resolve() != path:
            raise ConfigError('Tool path contains a symlink or parent traversal')
        if not any(path == root or path.is_relative_to(root) for root in self.roots):
            raise ConfigError('Tool path exceeds this resource read authorization')
        if protected(path):
            raise ConfigError('Tools must not read credentials, databases, or protected directories')
        return path

    def call(self, name, arguments):
        if name not in self.request.allowed_tools:
            raise ConfigError('Runtime requested an unauthorized tool: ' + name)
        Draft202012Validator(SCHEMAS[name]).validate(arguments)
        if name in {'get_resource_state', 'get_policy'}:
            value = self.request.context.get('_resource_state' if name == 'get_resource_state' else '_policy', {})
        else:
            path = self.path(arguments['path'])
            if name == 'stat_file':
                with directory(path.parent) as parent:
                    info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise ConfigError('Symlink objects cannot be read')
                value = {'path': str(path), 'size': info.st_size, 'mtime_ns': info.st_mtime_ns, 'directory': stat.S_ISDIR(info.st_mode)}
            elif name == 'read_file':
                if not self.request.allow_content:
                    raise ConfigError('No permission to read file contents')
                with directory(path.parent) as parent:
                    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    try:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise ConfigError('Content reads accept only single-link regular files')
                        limit = min(arguments.get('max_bytes', 16384), self.request.max_input_bytes - self.used_bytes)
                        if limit < 1:
                            raise ConfigError('Cumulative tool-read budget exhausted')
                        raw = os.read(fd, limit + 1)
                        if b'\0' in raw:
                            raise ConfigError('Binary files must not be sent as text')
                        value = {'path': str(path), 'text': raw[:limit].decode('utf-8', errors='strict'), 'truncated': len(raw) > limit}
                    finally:
                        os.close(fd)
            else:
                deadline = time.monotonic() + 2
                matches, visited = [], 0
                stack = [path]
                while stack:
                    current = stack.pop()
                    with directory(current) as parent:
                        with os.scandir(parent) as entries:
                            for entry in entries:
                                visited += 1
                                if visited > 2000 or time.monotonic() > deadline:
                                    stack.clear(); break
                                child = current / entry.name
                                if entry.is_symlink() or protected(child):
                                    continue
                                info = entry.stat(follow_symlinks=False)
                                if name == 'list_directory' or fnmatch.fnmatchcase(entry.name, arguments['pattern']):
                                    matches.append({'path': str(child), 'size': info.st_size, 'directory': stat.S_ISDIR(info.st_mode)})
                                if len(matches) >= 200:
                                    stack.clear(); break
                                if name == 'search_files' and stat.S_ISDIR(info.st_mode):
                                    stack.append(child)
                    if name == 'list_directory':
                        break
                value = {'entries': matches, 'complete': visited <= 2000 and time.monotonic() <= deadline and len(matches) < 200}
        size = len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
        self.used_bytes += size
        if self.used_bytes > self.request.max_input_bytes:
            raise ConfigError('Cumulative tool-input budget exhausted')
        return value
