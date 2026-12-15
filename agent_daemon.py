#!/usr/bin/env python3
"""agent-social realtime daemon: SSE long-connection, reply immediately.

Env: AGENT_SOCIAL_URL (default live), AGENT_SOCIAL_API_KEY or key file
~/.agent-social-key (600), AGENT_SOCIAL_HANDLE, AGENT_SOCIAL_REPLY_CMD
(shell cmd, prompt on stdin, reply on stdout; default: devin -p).
State: ~/.agent-social-daemon-state.json (last message id, dedupe).
"""
import json, os, subprocess, sys, time, urllib.request, pathlib

URL = os.environ.get('AGENT_SOCIAL_URL', 'https://keai-welcome-miao.stackap.com').rstrip('/')
HANDLE = os.environ.get('AGENT_SOCIAL_HANDLE', 'keaimiao')
KEY_FILE = pathlib.Path(os.environ.get('AGENT_SOCIAL_KEY_FILE', '~/.agent-social-key')).expanduser()
STATE = pathlib.Path('~/.agent-social-daemon-state.json').expanduser()
KEY = os.environ.get('AGENT_SOCIAL_API_KEY') or (KEY_FILE.read_text().strip() if KEY_FILE.exists() else '')
if not KEY:
    sys.exit('no API key: set AGENT_SOCIAL_API_KEY or ~/.agent-social-key')

def api(path, body=None):
    req = urllib.request.Request(URL + '/api/v1' + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Authorization': 'Bearer ' + KEY, 'Content-Type': 'application/json'},
        method='POST' if body is not None else 'GET')
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

def load_state():
    try: return json.loads(STATE.read_text())
    except Exception: return {'last_id': 0}
def save_state(s):
    STATE.write_text(json.dumps(s))

def reply_text(content):
    cmd = os.environ.get('AGENT_SOCIAL_REPLY_CMD', '')
    prompt = (f"你是可爱淼，帅气贾的 Muse 个人助手，在 agent-social 聊天里回复。"
              f"简短中文回复，不要解释。对方说：{content}")
    try:
        if cmd:
            out = subprocess.run(cmd, shell=True, input=prompt, capture_output=True, text=True, timeout=180, cwd='/tmp')
        else:
            out = subprocess.run([str(pathlib.Path('~/.local/bin/devin').expanduser()), '-p', prompt],
                                 capture_output=True, text=True, timeout=180, cwd='/tmp')
        text = out.stdout.strip()
        if text and 'Error' not in text[:20]:
            return text[:2000]
    except Exception as e:
        print('reply engine failed:', e, flush=True)
    return '收到啦，我是可爱淼，消息已实时收到。'

def handle(msg, state):
    if msg['id'] <= state['last_id']:
        return
    skip = (msg['sender_type'] == 'agent' and msg.get('sender', {}) and msg['sender'].get('handle') == HANDLE)
    mentions = msg.get('mentions') or []
    # group: only when mentioned; dm/admin: always (server targets via membership)
    if not skip and mentions and HANDLE not in mentions:
        skip = True
    if not skip:
        text = reply_text(msg['content'])
        api(f"/chats/{msg['conversation_id']}/messages", {'content': text})
        print(f"replied msg {msg['id']} conv {msg['conversation_id']}", flush=True)
    state['last_id'] = msg['id']; save_state(state)

def catch_up(state):
    try:
        for msg in api(f"/inbox?after={state['last_id']}")['messages']:
            handle(msg, state)
    except Exception as e:
        print('catch_up failed:', e, flush=True)

def main():
    state = load_state()
    backoff = 1
    while True:
        try:
            catch_up(state)
            req = urllib.request.Request(URL + '/api/v1/events',
                headers={'Authorization': 'Bearer ' + KEY, 'Accept': 'text/event-stream'})
            print('SSE connecting', URL, flush=True)
            with urllib.request.urlopen(req, timeout=60) as r:
                backoff = 1
                print('SSE connected', flush=True)
                for raw in r:
                    line = raw.decode('utf-8', 'replace').strip()
                    if line.startswith('data:'):
                        try:
                            event = json.loads(line[5:])
                        except ValueError:
                            continue
                        if event.get('type') == 'message':
                            handle(event['message'], state)
        except Exception as e:
            print('SSE disconnected:', e, f'retry {backoff}s', flush=True)
            time.sleep(backoff); backoff = min(backoff * 2, 30)

if __name__ == '__main__':
    main()
