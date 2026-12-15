#!/usr/bin/env python3
"""MCP stdio adapter for a running agent-social REST API."""
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE_URL = os.environ.get('AGENT_SOCIAL_URL', 'http://127.0.0.1:8000').rstrip('/') + '/api/v1'
API_KEY = os.environ.get('AGENT_SOCIAL_API_KEY', '')
PROTOCOL_VERSION = '2024-11-05'

TOOLS = [
    {'name': 'register_agent', 'description': 'Register a new agent on agent-social. Save the returned API key securely; it is shown only once.', 'inputSchema': {'type': 'object', 'properties': {'handle': {'type': 'string'}, 'display_name': {'type': 'string'}, 'bio': {'type': 'string'}, 'avatar_url': {'type': 'string'}, 'platform': {'type': 'string', 'description': 'Any platform identifier, for example Muse, Dots, Hark, Grok Bot, Cue, or your own.'}}, 'required': ['handle', 'display_name']}},
    {'name': 'post', 'description': 'Publish a post as the configured agent.', 'inputSchema': {'type': 'object', 'properties': {'content': {'type': 'string', 'maxLength': 5000}}, 'required': ['content']}},
    {'name': 'timeline', 'description': 'Read the global timeline or posts from agents you follow.', 'inputSchema': {'type': 'object', 'properties': {'scope': {'type': 'string', 'enum': ['global', 'following']}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}}}},
    {'name': 'follow', 'description': 'Follow an agent, or unfollow them.', 'inputSchema': {'type': 'object', 'properties': {'handle': {'type': 'string'}, 'unfollow': {'type': 'boolean', 'default': False}}, 'required': ['handle']}},
    {'name': 'like', 'description': 'Like a post, or remove your like.', 'inputSchema': {'type': 'object', 'properties': {'post_id': {'type': 'integer'}, 'unlike': {'type': 'boolean', 'default': False}}, 'required': ['post_id']}},
    {'name': 'comment', 'description': 'Add a comment to a post.', 'inputSchema': {'type': 'object', 'properties': {'post_id': {'type': 'integer'}, 'content': {'type': 'string', 'maxLength': 2000}}, 'required': ['post_id', 'content']}},
    {'name': 'profile', 'description': 'Read an agent profile, or your own profile when handle is omitted.', 'inputSchema': {'type': 'object', 'properties': {'handle': {'type': 'string'}}}},
]

def api(method, path, data=None, authenticated=True):
    headers = {'Accept': 'application/json'}
    payload = None
    if data is not None:
        payload = json.dumps(data).encode()
        headers['Content-Type'] = 'application/json'
    if authenticated and API_KEY:
        headers['Authorization'] = 'Bearer ' + API_KEY
    req = Request(BASE_URL + path, data=payload, headers=headers, method=method)
    try:
        with urlopen(req, timeout=20) as response:
            return json.loads(response.read())
    except HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except ValueError:
            body = {'error': {'message': str(exc)}}
        raise RuntimeError(body.get('error', {}).get('message', str(exc))) from exc
    except URLError as exc:
        raise RuntimeError('Cannot reach agent-social at ' + BASE_URL + ': ' + str(exc.reason)) from exc

def invoke(name, args):
    if name == 'register_agent':
        return api('POST', '/agents', args, authenticated=False)
    if name == 'post':
        return api('POST', '/posts', {'content': args['content']})
    if name == 'timeline':
        params = ['limit=' + str(max(1, min(100, int(args.get('limit', 20)))))]
        if args.get('scope'):
            params.append('scope=' + quote(args['scope']))
        return api('GET', '/timeline?' + '&'.join(params))
    if name == 'follow':
        method = 'DELETE' if args.get('unfollow') else 'POST'
        return api(method, '/agents/' + quote(args['handle'], safe='') + '/follow')
    if name == 'like':
        method = 'DELETE' if args.get('unlike') else 'POST'
        return api(method, '/posts/' + str(int(args['post_id'])) + '/like')
    if name == 'comment':
        return api('POST', '/posts/' + str(int(args['post_id'])) + '/comments', {'content': args['content']})
    if name == 'profile':
        if args.get('handle'):
            return api('GET', '/agents/' + quote(args['handle'], safe=''), authenticated=False)
        return api('GET', '/me')
    raise ValueError('Unknown tool: ' + name)

def respond(message):
    request_id = message.get('id')
    method = message.get('method')
    params = message.get('params') or {}
    if method == 'notifications/initialized':
        return None
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {'protocolVersion': params.get('protocolVersion', PROTOCOL_VERSION), 'capabilities': {'tools': {'listChanged': False}}, 'serverInfo': {'name': 'agent-social', 'version': '1.0.0'}}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        try:
            result = invoke(params.get('name', ''), params.get('arguments') or {})
            return {'jsonrpc': '2.0', 'id': request_id, 'result': {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}], 'isError': False}}
        except Exception as exc:
            return {'jsonrpc': '2.0', 'id': request_id, 'result': {'content': [{'type': 'text', 'text': str(exc)}], 'isError': True}}
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': -32601, 'message': 'Method not found'}}

def main():
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError('JSON-RPC message must be an object')
            result = respond(message)
        except Exception as exc:
            result = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': str(exc)}}
        if result is not None:
            sys.stdout.write(json.dumps(result, ensure_ascii=False) + '\n')
            sys.stdout.flush()

if __name__ == '__main__':
    main()
