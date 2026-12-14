"""Standalone JSON plugin example without platform-internal imports."""
import json
import os
import sys

request = json.load(sys.stdin)
resource = request['resource']
operation = request['operation']
try:
    entries = []
    limit = resource['policy'].get('limit', 1000)
    with os.scandir(resource['path']) as values:
        for item in values:
            if len(entries) >= limit:
                raise ValueError('Directory objects exceed the registered budget; partial results are not a complete count')
            if not item.is_symlink():
                entries.append({'name': item.name, 'directory': item.is_dir(follow_symlinks=False)})
    facts = {'entries': entries, 'count': len(entries), 'content_read': False}
    if operation == 'discover':
        result = facts
    elif operation == 'plan':
        result = {'resource_id': resource['id'], 'plugin': resource['plugin'], 'action': request.get('action', 'operate'),
                  'configuration': resource, 'snapshot': facts, 'actions': [{'type': 'count-metadata'}], 'required_permissions': [], 'warnings': [], 'status': 'ready'}
    elif operation == 'execute':
        if not resource['enabled']:
            raise ValueError('Resource is disabled')
        result = {'status': 'success', 'message': 'Directory metadata count completed', 'data': facts, 'undo_available': False}
    else:
        raise ValueError('This example does not support the operation')
    print(json.dumps({'ok': True, 'result': result}, ensure_ascii=False))
except Exception as error:
    print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
    raise SystemExit(1)
