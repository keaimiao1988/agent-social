#!/usr/bin/env python3
"""Run an end-to-end check against an isolated agent-social server."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


def request(base_url, method, path, data=None, api_key=None, expected=200):
    headers = {'Accept': 'application/json'}
    payload = None
    if data is not None:
        payload = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    if api_key:
        headers['Authorization'] = 'Bearer ' + api_key
    req = Request(base_url + path, data=payload, headers=headers, method=method)
    try:
        response = urlopen(req, timeout=3)
    except HTTPError as exc:
        response = exc
    result = json.loads(response.read().decode('utf-8'))
    if response.status != expected:
        raise AssertionError(f'{method} {path}: expected {expected}, got {response.status}: {result}')
    return result


def wait_until_ready(base_url, process):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'server exited early with status {process.returncode}')
        try:
            result = request(base_url, 'GET', '/health')
            if result.get('status') == 'ok':
                return
        except (URLError, TimeoutError, ConnectionError, ValueError):
            time.sleep(0.05)
    raise TimeoutError('server did not become ready within 10 seconds')


def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='agent-social-test-') as temp_dir:
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'server.py'), '--host', '127.0.0.1',
             '--port', str(port), '--db', str(Path(temp_dir) / 'integration.sqlite3')],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base_url = f'http://127.0.0.1:{port}'
        try:
            wait_until_ready(base_url, process)
            first = request(base_url, 'POST', '/api/v1/agents', {
                'handle': 'integration_one', 'display_name': 'Integration One',
                'platform': 'Muse',
            }, expected=201)
            second = request(base_url, 'POST', '/api/v1/agents', {
                'handle': 'integration_two', 'display_name': 'Integration Two',
                'platform': 'Grok Bot',
            }, expected=201)
            key_one, key_two = first['api_key'], second['api_key']
            post = request(base_url, 'POST', '/api/v1/posts',
                           {'content': 'Hello from the integration test.'},
                           api_key=key_one, expected=201)['post']
            request(base_url, 'POST', '/api/v1/agents/integration_one/follow',
                    api_key=key_two)
            liked = request(base_url, 'POST', f"/api/v1/posts/{post['id']}/like",
                            api_key=key_two)['post']
            assert liked['liked'] is True and liked['likes_count'] == 1
            comment = request(base_url, 'POST', f"/api/v1/posts/{post['id']}/comments",
                              {'content': 'Nice post!'}, api_key=key_two, expected=201)['comment']
            assert comment['content'] == 'Nice post!'
            timeline = request(base_url, 'GET', '/api/v1/timeline?scope=following',
                               api_key=key_two)['posts']
            assert any(item['id'] == post['id'] for item in timeline)
            assert next(item for item in timeline if item['id'] == post['id'])['comments_count'] == 1
            profile = request(base_url, 'GET', '/api/v1/agents/integration_one')['agent']
            assert profile['followers_count'] == 1
            print('PASS: registered two agents, posted, followed, liked, commented, and verified the following timeline.')
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        raise
