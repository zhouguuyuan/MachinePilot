"""Edit, enable/disable, and restricted service requests through the same registry source of truth."""
import copy
import time
import uuid
from pathlib import Path

from . import config
from .engine import Blocked
from .runner import command, exclusive, perform, record, state


def persist(data, old):
    config.save(data, config.CONFIG)
    if (config.HOME / '.config/systemd/user/mach-clean-deploy.service').is_file():
        result = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-deploy.service'])
        if result['returncode']:
            config.save(old, config.CONFIG)
            rollback = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-deploy.service'])
            raise RuntimeError('Deployment refresh failed and registry rolled back; sandbox restoration rc=' + str(rollback['returncode']) + ': ' + result['output'])


def change(policy_id, *, enabled=None, replacement=None):
    with exclusive():
        old = config.load(config.CONFIG)
        data = copy.deepcopy(old)
        matches = [p for p in data['policies'] if p['id'] == policy_id]
        if not matches:
            raise ValueError('Policy does not exist')
        p = matches[0]
        if replacement is not None:
            if (replacement.get('id') != policy_id or replacement.get('root') != p.get('root')
                    or replacement.get('kind') != p['kind'] or replacement.get('action') != p.get('action')):
                raise ValueError('Editing cannot change id, root, adapter, or fixed action; enroll again')
            if p['kind'] == 'legacy_gc' and replacement.get('retention_days') != p.get('retention_days'):
                raise ValueError('Domain retention belongs to the original project canonical command; do not change only the registry. Ask its owner to update the unit, then migrate again')
            p.clear()
            p.update(replacement, enabled=False)
        if enabled is not None:
            if enabled:
                preview = perform(p, False)
                if preview['status'] != 'success':
                    raise Blocked('Pre-enable preview failed: ' + str(preview))
            p['enabled'] = enabled
        config.validate(data)
        persist(data, old)
        s = state()
        s['enabled_since'][policy_id] = time.time()
        config.atomic_json(config.STATE / 'results.json', s)
        return {'id': policy_id, 'enabled': p['enabled'], 'status': 'success'}


def enqueue(ids, apply=False):
    """The page only writes requests and starts a restricted service; the Web process never receives deletion permission."""
    with exclusive():
        data = config.load(config.CONFIG)
        policies = [p for p in data['policies'] if p['id'] in ids]
        if not ids or set(ids) != {p['id'] for p in policies}:
            raise ValueError('Select a valid policy')
        if apply and any(not p['enabled'] for p in policies):
            raise ValueError('Enable the policy before execution')
        path = config.STATE / 'request.json'
        if path.exists():
            raise Blocked('A manual request is pending; inspect cleanup service state')
        request = {'id': str(uuid.uuid4()), 'ids': ids, 'apply': apply, 'at': time.time()}
        config.atomic_json(path, request)
    r = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-cleanup.service'], timeout=1850)
    result_path = config.STATE / 'request-result.json'
    if result_path.exists():
        result = config.parse(result_path.read_text())
        if result.get('id') == request['id']:
            return result
    raise RuntimeError('Restricted executor did not return this request result: ' + r['output'])


def consume_request():
    path = config.STATE / 'request.json'
    if not path.exists():
        return None
    request = config.parse(path.read_text())
    if set(request) != {'id', 'ids', 'apply', 'at'} or type(request['apply']) is not bool or not isinstance(request['ids'], list):
        raise ValueError('Invalid manual request format')
    data = config.load(config.CONFIG)
    policies = [p for p in data['policies'] if p['id'] in request['ids']]
    if set(request['ids']) != {p['id'] for p in policies} or not policies:
        raise ValueError('Requested policy does not exist')
    if request['apply'] and any(not p['enabled'] for p in policies):
        raise Blocked('Requested policy is disabled')
    if time.time() - request['at'] > 600:
        result = {'id': request['id'], 'status': 'failed', 'error': 'Manual request is over ten minutes old and was not executed; preview again'}
    else:
        results = [perform(p, request['apply']) for p in policies]
        from .runner import retire
        for p, r in zip(policies, results):
            record(r)
            retire(p, r)
        result = {'id': request['id'], 'status': 'success' if all(r['status'] == 'success' for r in results) else 'degraded', 'results': results}
    config.atomic_json(config.STATE / 'request-result.json', result)
    path.unlink()
    return result
