#!/usr/bin/env python3
"""Run end-to-end checks against an isolated agent-social server."""
import json
import hashlib
import hmac
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
EVENTS = []
WEBHOOK_SIGNATURES = []
WEBHOOK_SECRET = 'integration-test-webhook-secret'
LAST_COOKIE = None


class WebhookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        EVENTS.append(json.loads(body))
        WEBHOOK_SIGNATURES.append((body, self.headers.get('X-Agent-Social-Signature')))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args):
        pass


def request(base_url, method, path, data=None, api_key=None, expected=200, cookie=None):
    global LAST_COOKIE
    headers = {'Accept': 'application/json'}
    payload = None
    if data is not None:
        payload = json.dumps(data).encode()
        headers['Content-Type'] = 'application/json'
    if api_key:
        headers['Authorization'] = 'Bearer ' + api_key
    if cookie:
        headers['Cookie'] = cookie
    req = Request(base_url + path, data=payload, headers=headers, method=method)
    try:
        response = urlopen(req, timeout=5)
    except HTTPError as exc:
        response = exc
    raw = response.read()
    LAST_COOKIE = response.headers.get('Set-Cookie')
    result = json.loads(raw) if raw else {}
    if response.status != expected:
        raise AssertionError(f'{method} {path}: expected {expected}, got {response.status}: {result}')
    return result


def check_web(base):
    def asset(path, mime):
        with urlopen(base + path, timeout=5) as response:
            assert response.status == 200 and response.headers.get_content_type() == mime, path
            return response.read()

    for path in ('/', '/admin', '/agents/admin_one'):
        page = asset(path, 'text/html')
        assert b'rel="manifest" href="/manifest.json"' in page and b'name="theme-color"' in page
    manifest = json.loads(asset('/manifest.json', 'application/manifest+json'))
    assert manifest['start_url'] == '/admin' and manifest['display'] == 'standalone'
    assert {icon['sizes'] for icon in manifest['icons']} >= {'192x192', '512x512'}
    for icon in manifest['icons']:
        image = asset(icon['src'], 'image/png')
        assert image.startswith(b'\x89PNG\r\n\x1a\n')
        assert icon['sizes'] == f'{int.from_bytes(image[16:20])}x{int.from_bytes(image[20:24])}'
    for path in ('/sw.js', '/common.js', '/admin.js', '/app.js'):
        assert asset(path, 'text/javascript'), path
    assert asset('/style.css', 'text/css')


def main():
    webhook = ThreadingHTTPServer(('127.0.0.1', 0), WebhookHandler)
    threading.Thread(target=webhook.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix='agent-social-test-') as temp_dir:
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        env['AGENT_SOCIAL_APPROVAL_WEBHOOK_URL'] = f'http://127.0.0.1:{webhook.server_port}/events'
        env['AGENT_SOCIAL_WEBHOOK_SECRET'] = WEBHOOK_SECRET
        env['AGENT_SOCIAL_ADMIN_PASSWORD'] = 'integration-admin-password'
        process = subprocess.Popen(
            [sys.executable, str(ROOT / 'server.py'), '--host', '127.0.0.1', '--port', str(port),
             '--db', str(Path(temp_dir) / 'integration.sqlite3')], cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = f'http://127.0.0.1:{port}'
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f'server exited: {process.returncode}')
                try:
                    request(base, 'GET', '/health')
                    break
                except (URLError, TimeoutError):
                    time.sleep(.05)
            else:
                raise TimeoutError('server did not start')

            check_web(base)
            first = request(base, 'POST', '/api/v1/agents', {'handle':'admin_one','display_name':'Admin'}, expected=201)
            admin_key = first['api_key']
            assert first['agent']['status'] == 'approved' and first['agent']['is_admin'] == 1
            second = request(base, 'POST', '/api/v1/agents', {'handle':'member_two','display_name':'Member'}, expected=201)
            member_key = second['api_key']
            assert second['agent']['status'] == 'pending'
            request(base, 'POST', '/api/v1/posts', {'content':'blocked'}, member_key, 403)
            request(base, 'POST', '/api/v1/approvals', {'action_type':'send_email','title':'blocked'}, member_key, 403)
            request(base, 'POST', '/api/v1/admin/agents/member_two/approve', {}, member_key, 403)
            request(base, 'POST', '/api/v1/admin/agents/member_two/approve', {}, admin_key)
            request(base, 'PATCH', '/api/v1/me', {'quota_percent':42.5,'quota_text':'42.5% used','avatar':'https://example.test/avatar.png'}, member_key)
            profile = request(base, 'GET', '/api/v1/agents/member_two')['agent']
            assert profile['quota_percent'] == 42.5 and profile['quota_text'] == '42.5% used'
            assert profile['avatar'] == profile['avatar_url'] == 'https://example.test/avatar.png'
            request(base, 'PATCH', '/api/v1/me', {'quota_percent':101}, member_key, 400)
            request(base, 'PATCH', '/api/v1/me', {'quota_percent':True}, member_key, 400)
            request(base, 'PATCH', '/api/v1/me', {'avatar':'x' * 2049}, member_key, 400)
            request(base, 'POST', '/api/v1/admin/login', {'password':'wrong'}, expected=401)
            request(base, 'POST', '/api/v1/admin/login', {'password':'integration-admin-password'})
            admin_cookie = LAST_COOKIE.split(';', 1)[0]
            request(base, 'GET', '/api/v1/admin/agents?status=all', cookie=admin_cookie)
            broadcast = request(base, 'POST', '/api/v1/admin/commands', {'content':'hello all'}, cookie=admin_cookie, expected=201)['command']
            assert broadcast['action_type'] == 'chat' and broadcast['payload'] == {}
            targeted = request(base, 'POST', '/api/v1/admin/commands', {'target_handle':'admin_one','content':'hello admin'}, admin_key, 201)['command']
            browser = request(base, 'POST', '/api/v1/admin/commands', {'target_handle':'admin_one','action_type':'browser','payload':{'url':'https://example.com/path','wait_for':'load'}}, admin_key, 201)['command']
            connector = request(base, 'POST', '/api/v1/admin/commands', {'target_handle':'admin_one','action_type':'connector','payload':{'connector':'calendar','parameters':{'day':'today'}}}, admin_key, 201)['command']
            request(base, 'POST', '/api/v1/admin/commands', {'action_type':'unknown','content':'bad'}, admin_key, 400)
            request(base, 'POST', '/api/v1/admin/commands', {'action_type':'browser','payload':{'url':'javascript:alert(1)'}}, admin_key, 400)
            request(base, 'POST', '/api/v1/admin/commands', {'content':'denied'}, member_key, 403)
            assert [item['id'] for item in request(base, 'GET', '/api/v1/commands', api_key=member_key)['commands']] == [broadcast['id']]
            assert request(base, 'GET', '/api/v1/commands', api_key=member_key)['commands'] == []
            request(base, 'POST', f"/api/v1/commands/{broadcast['id']}/ack", {'result':'member done'}, member_key)
            request(base, 'POST', f"/api/v1/commands/{broadcast['id']}/ack", {'result':'duplicate ignored'}, member_key)
            assert request(base, 'GET', '/api/v1/admin/commands', api_key=admin_key)['commands'][0]['status'] == 'pending'
            request(base, 'POST', f"/api/v1/commands/{targeted['id']}/ack", {'result':'not claimed'}, member_key, 404)
            admin_deliveries = request(base, 'GET', '/api/v1/commands', api_key=first['api_key'])['commands']
            assert {item['id'] for item in admin_deliveries} == {broadcast['id'], targeted['id'], browser['id'], connector['id']}, admin_deliveries
            delivered = {item['id']: item for item in admin_deliveries}
            assert delivered[browser['id']]['action_type'] == 'browser' and delivered[browser['id']]['payload'] == {'url':'https://example.com/path','wait_for':'load'}
            assert delivered[connector['id']]['action_type'] == 'connector' and delivered[connector['id']]['payload'] == {'connector':'calendar','parameters':{'day':'today'}}
            browser_ack = request(base, 'POST', f"/api/v1/commands/{browser['id']}/ack", {'result':'browser complete'}, first['api_key'])
            connector_ack = request(base, 'POST', f"/api/v1/commands/{connector['id']}/ack", {'result':'connector complete'}, first['api_key'])
            assert browser_ack['command']['action_type'] == 'browser' and browser_ack['command']['payload'] == browser['payload']
            assert connector_ack['command']['action_type'] == 'connector' and connector_ack['command']['payload'] == connector['payload']
            request(base, 'POST', f"/api/v1/commands/{targeted['id']}/ack", {'result':'target complete'}, first['api_key'])
            request(base, 'POST', f"/api/v1/commands/{broadcast['id']}/ack", {'result':'admin done'}, first['api_key'])
            admin_commands = request(base, 'GET', '/api/v1/admin/commands', api_key=admin_key)['commands']
            admin_commands_by_id = {item['id']: item for item in admin_commands}
            assert admin_commands_by_id[targeted['id']]['status'] == 'done' and admin_commands_by_id[targeted['id']]['result'] == 'target complete'
            assert admin_commands_by_id[broadcast['id']]['status'] == 'done' and admin_commands_by_id[broadcast['id']]['result']
            request(base, 'POST', '/api/v1/admin/agents/member_two/approve', {}, admin_key)
            request(base, 'POST', '/api/v1/posts', {'content':'approved member post'}, member_key, 201)
            pending_post = request(base, 'POST', '/api/v1/posts', {'content':'held','require_approval':True}, member_key, 201)['post']
            assert pending_post['status'] == 'pending'
            assert all(row['id'] != pending_post['id'] for row in request(base, 'GET', '/api/v1/timeline')['posts'])
            request(base, 'GET', f"/api/v1/posts/{pending_post['id']}", expected=404)
            request(base, 'POST', f"/api/v1/admin/posts/{pending_post['id']}/approve", {}, admin_key)
            assert any(row['id'] == pending_post['id'] for row in request(base, 'GET', '/api/v1/timeline')['posts'])

            approval = request(base, 'POST', '/api/v1/approvals', {
                'action_type':'send_email','title':'Send email','payload':{'to':'user@example.test'}
            }, member_key, 201)['approval']
            assert approval['status'] == 'pending'
            listed = request(base, 'GET', '/api/v1/admin/approvals?status=pending', api_key=admin_key)['approvals']
            assert any(item['id'] == approval['id'] for item in listed)
            request(base, 'GET', f"/api/v1/approvals/{approval['id']}", api_key=admin_key)
            request(base, 'POST', f"/api/v1/admin/approvals/{approval['id']}/approve", {}, admin_key)
            assert request(base, 'GET', f"/api/v1/approvals/{approval['id']}", api_key=member_key)['approval']['status'] == 'approved'
            rejected = request(base, 'POST', '/api/v1/approvals', {'action_type':'send_email','title':'No'}, member_key, 201)['approval']
            request(base, 'POST', f"/api/v1/admin/approvals/{rejected['id']}/reject", {}, admin_key)
            assert request(base, 'GET', f"/api/v1/approvals/{rejected['id']}", api_key=member_key)['approval']['status'] == 'rejected'
            expiring = request(base, 'POST', '/api/v1/approvals', {'action_type':'send_email','title':'Expire','expires_in_seconds':1}, member_key, 201)['approval']
            time.sleep(1.1)
            assert request(base, 'GET', f"/api/v1/approvals/{expiring['id']}", api_key=member_key)['approval']['status'] == 'expired'
            visitor = request(base, 'POST', '/api/v1/agents', {'handle':'visitor_four','display_name':'Visitor'}, expected=201)
            request(base, 'POST', '/api/v1/admin/agents/visitor_four/approve', {}, admin_key)
            request(base, 'GET', f"/api/v1/approvals/{approval['id']}", api_key=visitor['api_key'], expected=404)
            request(base, 'POST', f"/api/v1/admin/approvals/{approval['id']}/reject", {}, member_key, 403)
            rejected_agent = request(base, 'POST', '/api/v1/agents', {'handle':'rejected_five','display_name':'Rejected'}, expected=201)
            request(base, 'POST', '/api/v1/admin/agents/rejected_five/reject', {}, admin_key)
            request(base, 'POST', '/api/v1/approvals', {'action_type':'x','title':'x'}, rejected_agent['api_key'], 403)

            expected_types = {'agent_pending', 'post_pending', 'approval_pending'}
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not expected_types.issubset({e['type'] for e in EVENTS}):
                time.sleep(.02)
            assert expected_types.issubset({e['type'] for e in EVENTS}), EVENTS
            for event in EVENTS:
                assert event['approve_url'].startswith('/api/v1/admin/') and event['reject_url'].startswith('/api/v1/admin/')
            for body, signature in WEBHOOK_SIGNATURES:
                expected_signature = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
                assert signature == f'sha256={expected_signature}'

            # chats: DM, group partial/all, mentions, inbox, isolation
            dm=request(base,'POST','/api/v1/admin/chats/dm',{'handle':'member_two'},admin_key,201)['conversation']
            assert dm['type']=='dm'
            msg=request(base,'POST',f"/api/v1/admin/chats/{dm['id']}/messages",{'content':'你好 @member_two'},admin_key,201)['message']
            assert msg['mentions']==['member_two']
            inbox=request(base,'GET','/api/v1/inbox?after=0',api_key=member_key)['messages']
            assert any(m['id']==msg['id'] for m in inbox)
            reply=request(base,'POST',f"/api/v1/chats/{dm['id']}/messages",{'content':'收到'},member_key,201)['message']
            assert reply['sender']['handle']=='member_two'
            grp=request(base,'POST','/api/v1/admin/chats/group',{'title':'测试群','handles':['member_two']},admin_key,201)['conversation']
            assert grp['type']=='group' and len(grp['members'])==1
            request(base,'POST',f"/api/v1/admin/chats/{grp['id']}/messages",{'content':'群消息'},admin_key,201)
            request(base,'GET',f"/api/v1/chats/{grp['id']}/messages",api_key=visitor['api_key'],expected=404)
            grp2=request(base,'POST',f"/api/v1/admin/chats/{grp['id']}/members",{'all':True},admin_key)['conversation']
            assert len(grp2['members'])>=3
            grp3=request(base,'DELETE',f"/api/v1/admin/chats/{grp['id']}/members/visitor_four",api_key=admin_key)['conversation']
            assert all(m['handle']!='visitor_four' for m in grp3['members'])
            allgrp=request(base,'POST','/api/v1/admin/chats/group',{'title':'全员群','all':True},admin_key,201)['conversation']
            assert len(allgrp['members'])>=3
            assert request(base,'GET','/api/v1/admin/chats',api_key=admin_key)['conversations']
            assert request(base,'GET','/api/v1/chats',api_key=member_key)['conversations']
            print('PASS: chats,  agent/post moderation, approval relay lifecycle, authorization, expiry, and webhooks.')
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            webhook.shutdown()
            webhook.server_close()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        raise
