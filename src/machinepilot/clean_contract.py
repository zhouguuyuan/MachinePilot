"""Side-effect-free request validation shared by legacy Clean Web and the unified API, without platform extras."""

def validate_request(path,body):
    if not isinstance(body,dict):raise ValueError('Requires a JSON object')
    if path in {'/api/preview','/api/run'}:
        ids=body.get('ids')
        if not isinstance(ids,list) or not 1<=len(ids)<=256 or not all(isinstance(value,str) and value for value in ids):
            raise ValueError('Requires 1 to 256 nonempty policy IDs')
    elif path in {'/api/toggle','/api/save'}:
        if not isinstance(body.get('id'),str) or not body['id']:raise ValueError('Requires a policy ID')
        if path=='/api/toggle' and type(body.get('enabled')) is not bool:raise ValueError('enabled must be a boolean')
        if path=='/api/save' and not isinstance(body.get('policy'),dict):raise ValueError('Requires a policy object')
    elif path=='/api/enroll':
        if not isinstance(body.get('root'),str) or not body['root'].startswith('/'):raise ValueError('Requires an absolute directory path')
        if 'register' in body and type(body['register']) is not bool:raise ValueError('register must be a boolean')
    else:raise ValueError('Unsupported Clean compatibility operation')
