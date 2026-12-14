"""Versioned JSON registry source of truth. Proposals and deployed policies use the same closed field set."""
import json
import math
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOME = Path.home()
CONFIG = Path(os.environ.get('TC_REGISTRY', Path(os.environ.get('XDG_CONFIG_HOME', HOME / '.config')) / 'machinepilot/clean/registry.json'))
STATE = Path(os.environ.get('TC_STATE', Path(os.environ.get('XDG_STATE_HOME', HOME / '.local/state')) / 'machinepilot/clean'))
KINDS = ['directory', 'claude_sessions', 'claude_outputs', 'package_cache', 'legacy_gc', 'system']
# Schema and runtime type validation share this field definition.
FIELDS = {
    'id': {'type': 'string', 'pattern': '^[a-z][a-z0-9-]{0,63}$'},
    'name': {'type': 'string', 'maxLength': 200},
    'kind': {'type': 'string', 'enum': KINDS},
    'root': {'type': 'string'},
    'enabled': {'type': 'boolean'},
    'retention_days': {'type': 'number', 'minimum': 0, 'maximum': 3650},
    'interval_hours': {'type': 'number', 'minimum': 1, 'maximum': 8760},
    'min_keep': {'type': 'integer', 'minimum': 0, 'maximum': 1000},
    'exclude': {'type': 'array', 'items': {'type': 'string'}},
    'patterns': {'type': 'array', 'items': {'type': 'string'}},
    'pinned_sessions': {'type': 'array', 'items': {'type': 'string'}},
    'layout': {'type': 'array', 'items': {'type': 'string'}},
    'action': {'type': 'string'},
    'origin': {'type': 'string', 'maxLength': 2000},
    'calendar': {'type': 'string', 'enum': ['daily-0330', 'six-hourly-17']},
    'one_shot': {'type': 'boolean'},
}
REQUIRED = ['id', 'name', 'kind', 'enabled']


def schema():
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'title': 'T-C Registry v1',
            'type': 'object', 'additionalProperties': False, 'required': ['version', 'policies'],
            'properties': {'version': {'const': 1}, 'port': {'type': 'integer', 'minimum': 1024, 'maximum': 65535},
                           'policies': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                                               'required': REQUIRED, 'properties': FIELDS}}}}


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError('Duplicate JSON key: ' + k)
        obj[k] = v
    return obj


def parse(text):
    return json.loads(text, object_pairs_hook=_unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Invalid number: ' + value)))


def validate_policy(p):
    if not isinstance(p, dict) or set(p) - set(FIELDS) or set(REQUIRED) - set(p):
        raise ValueError('Policy has missing or unknown fields; shell/code fields are forbidden')
    for key, value in p.items():
        spec = FIELDS[key]
        typ = spec['type']
        valid = {'string': isinstance(value, str), 'boolean': isinstance(value, bool),
                 'number': type(value) in (int, float), 'integer': type(value) is int,
                 'array': isinstance(value, list)}[typ]
        if not valid:
            raise ValueError(key + ' has an invalid type')
        if typ in ('number', 'integer') and (not math.isfinite(value) or not spec.get('minimum', value) <= value <= spec.get('maximum', value)):
            raise ValueError(key + ' is outside the allowed range')
        if typ == 'array' and (len(value) > 1000 or not all(isinstance(x, str) for x in value)):
            raise ValueError(key + ' must be a bounded string array')
        if 'enum' in spec and value not in spec['enum']:
            raise ValueError(key + ' has an unsupported value')
        if 'pattern' in spec and not re.fullmatch(spec['pattern'], value):
            raise ValueError(key + ' has an invalid format')
        if typ == 'string' and (len(value) > spec.get('maxLength', 4096) or any(c in value for c in '\n\r\0')):
            raise ValueError(key + ' is too long or contains control characters')
    actions = {'package_cache': {'uv', 'pip', 'npm'}, 'legacy_gc': {'crypto-maintenance', 'crypto-coop'},
               'system': {'journal', 'syslog', 'snap', 'apt'}}
    if p['kind'] in actions and p.get('action') not in actions[p['kind']]:
        raise ValueError('Unsupported fixed action')
    if p.get('calendar') and p['kind'] != 'legacy_gc':
        raise ValueError('Special calendars are only for existing migrated tasks')
    if p['kind'] in {'directory', 'claude_sessions', 'claude_outputs', 'legacy_gc'}:
        root = Path(p.get('root', '')).expanduser()
        if not root.is_absolute() or root == HOME or root in HOME.parents or not root.is_relative_to(HOME):
            raise ValueError('Requires an exact directory inside HOME, not the entire HOME or filesystem root')
        if root.resolve() != root:
            raise ValueError('Directory contains symlinks or escapes the boundary')
        if p['kind'] == 'claude_sessions' and root != HOME / '.claude/projects':
            raise ValueError('Session adapter accepts only the canonical projects directory')
        if p['kind'] == 'claude_outputs' and root != HOME / '.claude/AgentOS/tmp':
            raise ValueError('Output adapter accepts only the canonical temporary directory')
        if p['kind'] == 'directory':
            protected = {'.ssh', '.gnupg', '.git', '.venv', 'venv', 'secret', 'secrets', 'memory',
                         'LocalHistory', 'scratch', 'scratches', '.claude', 'backup', 'backups', 'Archive', 'archive'}
            if protected.intersection(root.parts):
                raise ValueError('Protected identity, business, and environment directories cannot use generic cleanup')
            if root.name in {'PycharmProjects', 'toolbox', '.config', '.local', '.cache', 'Documents', '下载', '图片'}:
                raise ValueError('Scope is too broad; choose a specific log/cache subdirectory')
            if any((root / marker).exists() for marker in ('.git', 'pyproject.toml', 'package.json', 'CLAUDE.md')):
                raise ValueError('Project roots cannot be cleaned as ordinary caches')
        if p['kind'] == 'legacy_gc' and not (root / 'tools/scripts/project_cleanup.py').is_file():
            raise ValueError('Original domain-GC entry point does not exist')
        p['root'] = str(root)
    for relative in p.get('layout', []):
        if Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('layout must be relative to and within the root')
    return p


def validate(data):
    if not isinstance(data, dict) or set(data) - {'version', 'port', 'policies'}:
        raise ValueError('Unsupported registry format')
    if type(data.get('version')) is not int or data['version'] != 1 or not isinstance(data.get('policies'), list):
        raise ValueError('Requires version=1 and a policies array')
    if type(data.get('port', 8787)) is not int or not 1024 <= data.get('port', 8787) <= 65535:
        raise ValueError('Invalid local port')
    ids = set()
    for p in data['policies']:
        validate_policy(p)
        if p['id'] in ids:
            raise ValueError('Duplicate policy id: ' + p['id'])
        ids.add(p['id'])
    if len(ids) > 200:
        raise ValueError('More than 200 policies on one machine; reduce scope')
    roots = [(Path(p['root']), p['id']) for p in data['policies'] if p['enabled'] and p['kind'] in {'directory', 'claude_sessions', 'claude_outputs'}]
    for i, (a, aid) in enumerate(roots):
        for b, bid in roots[i + 1:]:
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise ValueError('Enabled policy directories overlap: ' + aid + '/' + bid)
    return data


def load(path=CONFIG):
    return validate(parse(Path(path).read_text()))


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save(data, path=CONFIG):
    atomic_json(path, validate(data))
