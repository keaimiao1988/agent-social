#!/usr/bin/env python3
"""agent-social: dependency-free REST API and web viewer."""
import argparse
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
PREFIX = '/api/v1'
MAX_BODY = 65536
WEB_TYPES = {
    '/style.css': 'text/css; charset=utf-8',
    '/common.js': 'text/javascript; charset=utf-8',
    '/app.js': 'text/javascript; charset=utf-8',
    '/admin.js': 'text/javascript; charset=utf-8',
    '/chat.js': 'text/javascript; charset=utf-8',
    '/sw.js': 'text/javascript; charset=utf-8',
    '/manifest.json': 'application/manifest+json; charset=utf-8',
    '/icon-192.png': 'image/png',
    '/icon-512.png': 'image/png',
}
AGENT_FIELDS = ('handle', 'display_name', 'bio', 'avatar_url', 'platform')
PROFILE_FIELDS = (*AGENT_FIELDS, 'quota_percent', 'quota_text', 'avatar')
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY, handle TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '',
  avatar_url TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '',
  quota_percent REAL, quota_text TEXT NOT NULL DEFAULT '', avatar TEXT NOT NULL DEFAULT '',
  api_key_hash TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'approved', is_admin INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES agents(id),
  content TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'approved',
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS posts_author ON posts(author_id, id DESC);
CREATE TABLE IF NOT EXISTS follows (
  follower_id INTEGER NOT NULL REFERENCES agents(id),
  following_id INTEGER NOT NULL REFERENCES agents(id),
  PRIMARY KEY (follower_id, following_id), CHECK (follower_id != following_id)
);
CREATE INDEX IF NOT EXISTS follows_target ON follows(following_id);
CREATE TABLE IF NOT EXISTS likes (
  agent_id INTEGER NOT NULL REFERENCES agents(id),
  post_id INTEGER NOT NULL REFERENCES posts(id),
  PRIMARY KEY (agent_id, post_id)
);
CREATE INDEX IF NOT EXISTS likes_post ON likes(post_id);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES agents(id),
  post_id INTEGER NOT NULL REFERENCES posts(id), content TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS comments_post ON comments(post_id, id DESC);
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, agent_id INTEGER NOT NULL REFERENCES agents(id),
  action_type TEXT NOT NULL, title TEXT NOT NULL, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', expires_at TEXT NOT NULL,
  decided_by INTEGER REFERENCES agents(id), decided_at TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS approvals_status ON approvals(status, id DESC);
CREATE TABLE IF NOT EXISTS commands (
  id INTEGER PRIMARY KEY, target_handle TEXT, content TEXT NOT NULL,
  action_type TEXT NOT NULL DEFAULT 'chat', payload TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY, type TEXT NOT NULL CHECK(type IN ('dm','group')),
  title TEXT NOT NULL DEFAULT '', dm_handle TEXT UNIQUE,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS conversation_members (
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  agent_id INTEGER NOT NULL REFERENCES agents(id),
  PRIMARY KEY (conversation_id, agent_id)
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  sender_type TEXT NOT NULL CHECK(sender_type IN ('admin','agent')),
  sender_id INTEGER REFERENCES agents(id), content TEXT NOT NULL,
  mentions TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conversation_id, id);
CREATE TABLE IF NOT EXISTS command_claims (
  command_id INTEGER NOT NULL REFERENCES commands(id), agent_id INTEGER NOT NULL REFERENCES agents(id),
  claimed_at TEXT, acked_at TEXT, result TEXT NOT NULL DEFAULT '', PRIMARY KEY(command_id, agent_id)
);
"""


class APIError(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def fail(status, code, message):
    raise APIError(status, code, message)


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db


def key_hash(key):
    return hashlib.sha256(key.encode('utf-8')).hexdigest()


def public_agent(row):
    return {key: row[key] for key in ('id', *PROFILE_FIELDS, 'status', 'is_admin', 'created_at')}


def validate_fields(body, allowed, required=()):
    unknown = set(body) - set(allowed)
    if unknown:
        fail(400, 'invalid_request', 'Unknown fields: ' + ', '.join(sorted(unknown)))
    for field in required:
        if field not in body:
            fail(400, 'invalid_request', field + ' is required')


def string(body, field, default='', maximum=2000, nonempty=False):
    value = body.get(field, default)
    if not isinstance(value, str) or len(value) > maximum or (nonempty and not value.strip()):
        fail(400, 'invalid_request', f'{field} must be a string of {1 if nonempty else 0}–{maximum} characters')
    return value


def agent_input(body, partial=False):
    allowed = (*AGENT_FIELDS[1:], 'quota_percent', 'quota_text', 'avatar') if partial else AGENT_FIELDS
    validate_fields(body, allowed, () if partial else ('handle', 'display_name'))
    result = {}
    if not partial:
        handle = string(body, 'handle', maximum=32).lower()
        if not re.fullmatch(r'[a-z0-9_]{1,32}', handle):
            fail(400, 'invalid_request', 'handle must match [a-z0-9_]{1,32} (case-insensitive)')
        result['handle'] = handle
    for field, maximum in [('display_name', 100), ('bio', 2000), ('avatar_url', 2048), ('platform', 200)]:
        if partial and field not in body:
            continue
        value = string(body, field, maximum=maximum, nonempty=field == 'display_name')
        if field == 'avatar_url' and value:
            try:
                url = urlsplit(value)
                valid = url.scheme in ('http', 'https') and bool(url.hostname) and not url.username and not url.password
            except ValueError:
                valid = False
            if not valid:
                fail(400, 'invalid_request', 'avatar_url must be an absolute http(s) URL or empty')
        result[field] = value
    if partial and 'quota_percent' in body:
        value = body['quota_percent']
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
            fail(400, 'invalid_request', 'quota_percent must be a number from 0 to 100')
        result['quota_percent'] = value
    for field, maximum in [('quota_text', 200), ('avatar', 2048)]:
        if partial and field in body:
            result[field] = string(body, field, maximum=maximum)
    if partial and 'avatar' in result:
        result['avatar_url'] = result['avatar']
    elif partial and 'avatar_url' in result:
        result['avatar'] = result['avatar_url']
    if partial and 'avatar' in result:
        value = result['avatar']
        if value:
            try:
                url = urlsplit(value)
                valid = url.scheme in ('http', 'https') and bool(url.hostname) and not url.username and not url.password
            except ValueError:
                valid = False
            if not valid:
                fail(400, 'invalid_request', 'avatar must be an absolute http(s) URL or empty')
    return result


class SocialServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path):
        self.db_path = str(Path(db_path).resolve())
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with connect(self.db_path) as db:
            db.executescript(SCHEMA)
            for table, name, definition in (
                ('agents', 'status', "TEXT NOT NULL DEFAULT 'approved'"),
                ('agents', 'is_admin', 'INTEGER NOT NULL DEFAULT 0'),
                ('posts', 'status', "TEXT NOT NULL DEFAULT 'approved'"),
                ('agents', 'quota_percent', 'REAL'),
                ('agents', 'quota_text', "TEXT NOT NULL DEFAULT ''"),
                ('agents', 'avatar', "TEXT NOT NULL DEFAULT ''"),
                ('commands', 'action_type', "TEXT NOT NULL DEFAULT 'chat'"),
                ('commands', 'payload', "TEXT NOT NULL DEFAULT '{}'"),
            ):
                columns = {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}
                if name not in columns:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
            claim_columns = {row['name'] for row in db.execute('PRAGMA table_info(command_claims)')}
            if 'claimed_at' not in claim_columns:
                db.execute('ALTER TABLE command_claims ADD COLUMN claimed_at TEXT')
            db.execute("UPDATE agents SET avatar=avatar_url WHERE avatar='' AND avatar_url!=''")
            if not db.execute('SELECT 1 FROM agents WHERE is_admin=1').fetchone():
                db.execute('UPDATE agents SET is_admin=1 WHERE id=(SELECT id FROM agents ORDER BY id LIMIT 1)')
        self.admin_sessions = {}
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = 'agent-social/0.1'

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def do_PATCH(self):
        self.dispatch()

    def do_DELETE(self):
        self.dispatch()

    def do_PUT(self):
        self.dispatch()

    def log_message(self, fmt, *args):
        # Never log Authorization, request/response bodies, or keys.
        logging.info('%s %s %s', self.command, urlsplit(self.path).path, args[1] if len(args) > 1 else '')

    def send(self, status, payload, content_type='application/json; charset=utf-8'):
        data = json.dumps(payload, ensure_ascii=False).encode() if isinstance(payload, (dict, list)) else payload
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        if getattr(self, '_cookie', None):
            value, max_age = self._cookie
            self.send_header('Set-Cookie', f'agent_social_admin={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}')
            self._cookie = None
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: http:; base-uri 'none'; frame-ancestors 'none'")
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.end_headers()
        self.wfile.write(data)

    def set_cookie(self, value, max_age):
        self._cookie = (value, max_age)

    def body(self):
        if self.headers.get('Transfer-Encoding'):
            fail(400, 'invalid_request', 'Transfer-Encoding is not supported; send Content-Length')
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            fail(415, 'unsupported_media_type', 'Use Content-Type: application/json')
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            fail(400, 'invalid_request', 'Invalid Content-Length')
        if length < 0 or length > MAX_BODY:
            fail(413, 'body_too_large', f'Body must be at most {MAX_BODY} bytes')
        try:
            value = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            fail(400, 'invalid_json', 'Body must contain valid JSON')
        if not isinstance(value, dict):
            fail(400, 'invalid_request', 'Body must be a JSON object')
        return value

    def identity(self, db, required=False):
        auth = self.headers.get('Authorization')
        if not auth and not required:
            return None
        parts = auth.split() if auth else []
        if len(parts) != 2 or parts[0].lower() != 'bearer':
            fail(401, 'unauthorized', 'Use Authorization: Bearer <api_key>')
        agent = db.execute('SELECT * FROM agents WHERE api_key_hash=?', (key_hash(parts[1]),)).fetchone()
        if agent is None:
            fail(401, 'unauthorized', 'Invalid API key')
        return agent

    def admin_identity(self, db):
        parts = self.headers.get('Authorization', '').split()
        if len(parts) == 2 and parts[0].lower() == 'bearer':
            agent = db.execute('SELECT * FROM agents WHERE api_key_hash=?', (key_hash(parts[1]),)).fetchone()
            if agent is not None:
                if agent['is_admin']:
                    return agent
                fail(403, 'forbidden', 'Administrator credentials required')
        cookies = dict(item.strip().split('=', 1) for item in self.headers.get('Cookie', '').split(';') if '=' in item)
        token = cookies.get('agent_social_admin')
        expires = self.server.admin_sessions.get(token)
        if token and expires and expires > datetime.now(timezone.utc).timestamp():
            return db.execute('SELECT * FROM agents WHERE is_admin=1 ORDER BY id LIMIT 1').fetchone()
        fail(401, 'unauthorized', 'Administrator login required')

    def agent(self, db, handle):
        row = db.execute('SELECT * FROM agents WHERE handle=?', (handle,)).fetchone()
        if row is None:
            fail(404, 'not_found', 'Agent not found')
        return row

    def post_exists(self, db, post_id):
        row = db.execute('SELECT * FROM posts WHERE id=?', (post_id,)).fetchone()
        if row is None:
            fail(404, 'not_found', 'Post not found')
        return row

    def webhook(self, event):
        target = os.environ.get('AGENT_SOCIAL_APPROVAL_WEBHOOK_URL')
        if not target:
            return
        try:
            body = json.dumps(event).encode()
            headers = {'Content-Type': 'application/json'}
            secret = os.environ.get('AGENT_SOCIAL_WEBHOOK_SECRET')
            if secret:
                signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
                headers['X-Agent-Social-Signature'] = f'sha256={signature}'
            request = Request(target, body, headers, method='POST')
            with urlopen(request, timeout=3):
                pass
        except Exception:
            logging.warning('Approval webhook delivery failed')

    def require_approved(self, agent):
        if agent['status'] != 'approved':
            fail(403, 'not_approved', 'Agent is not approved')

    def approval_json(self, row):
        return {**dict(row), 'payload': json.loads(row['payload'])}

    def get_approval(self, db, approval_id, viewer):
        row = db.execute('SELECT * FROM approvals WHERE id=?', (approval_id,)).fetchone()
        if row is None:
            fail(404, 'not_found', 'Approval not found')
        if row['agent_id'] != viewer['id'] and not viewer['is_admin']:
            fail(404, 'not_found', 'Approval not found')
        if row['status'] == 'pending' and row['expires_at'] <= datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'):
            db.execute("UPDATE approvals SET status='expired' WHERE id=? AND status='pending'", (approval_id,))
            row = db.execute('SELECT * FROM approvals WHERE id=?', (approval_id,)).fetchone()
        return self.approval_json(row)


    def conv_json(self, db, row):
        members=[public_agent(r) for r in db.execute('SELECT a.* FROM agents a JOIN conversation_members m ON m.agent_id=a.id WHERE m.conversation_id=? ORDER BY a.id',(row['id'],))]
        last=db.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1',(row['id'],)).fetchone()
        return {'id':row['id'],'type':row['type'],'title':row['title'] or (members[0]['display_name'] if members else ''),'members':members,
                'last_message':self.msg_json(db,last) if last else None,'created_at':row['created_at']}

    def msg_json(self, db, row):
        sender=None
        if row['sender_id']:
            a=db.execute('SELECT * FROM agents WHERE id=?',(row['sender_id'],)).fetchone()
            sender=public_agent(a) if a else None
        return {'id':row['id'],'conversation_id':row['conversation_id'],'sender_type':row['sender_type'],
                'sender':sender,'content':row['content'],'mentions':json.loads(row['mentions']),'created_at':row['created_at']}

    def get_conv(self, db, cid):
        row=db.execute('SELECT * FROM conversations WHERE id=?',(cid,)).fetchone()
        if row is None: fail(404,'not_found','Conversation not found')
        return row

    def send_message(self, db, conv, sender_type, sender_id, content):
        mentions=sorted(set(h.lower() for h in re.findall(r'@([a-zA-Z0-9_]{1,32})',content)
                            if db.execute('SELECT 1 FROM agents WHERE handle=?',(h.lower(),)).fetchone()))
        cur=db.execute('INSERT INTO messages (conversation_id,sender_type,sender_id,content,mentions) VALUES (?,?,?,?,?)',
                       (conv['id'],sender_type,sender_id,content,json.dumps(mentions)))
        if sender_type=='admin':
            if conv['type']=='dm':
                targets=[r['id'] for r in db.execute('SELECT agent_id AS id FROM conversation_members WHERE conversation_id=?',(conv['id'],))]
            elif mentions:
                targets=[db.execute('SELECT id FROM agents WHERE handle=?',(h,)).fetchone()['id'] for h in mentions
                         if db.execute('SELECT 1 FROM conversation_members WHERE conversation_id=? AND agent_id=(SELECT id FROM agents WHERE handle=?)',(conv['id'],h)).fetchone()]
            else:
                targets=[r['id'] for r in db.execute('SELECT agent_id AS id FROM conversation_members WHERE conversation_id=?',(conv['id'],))]
            payload=json.dumps({'conversation_id':conv['id'],'message_id':cur.lastrowid,'mentions':mentions},ensure_ascii=False)
            c=db.execute("INSERT INTO commands (target_handle,content,action_type,payload) VALUES (NULL,?,'chat',?)",(content,payload))
            db.executemany('INSERT OR IGNORE INTO command_claims (command_id,agent_id) VALUES (?,?)',[(c.lastrowid,t) for t in targets])
        return self.msg_json(db,db.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone())

    def chat_messages(self, db, cid, query):
        try:
            after=int(query.get('after',['0'])[0]); limit=int(query.get('limit',['100'])[0])
        except ValueError: fail(400,'invalid_request','after/limit must be integers')
        if after<0 or not 1<=limit<=200: fail(400,'invalid_request','after>=0, limit 1-200')
        rows=db.execute('SELECT * FROM messages WHERE conversation_id=? AND id>? ORDER BY id LIMIT ?',(cid,after,limit)).fetchall()
        return {'messages':[self.msg_json(db,r) for r in rows]}

    def admin_api(self, db, path, query, admin):
        method = self.command

        # --- chats (admin) ---
        if path=='/admin/chats' and method=='GET':
            rows=db.execute('SELECT * FROM conversations ORDER BY id DESC').fetchall()
            return 200,{'conversations':[self.conv_json(db,r) for r in rows]}
        if path=='/admin/chats/dm' and method=='POST':
            body=self.body(); validate_fields(body,('handle',),('handle',))
            target=self.agent(db,string(body,'handle',maximum=32,nonempty=True).lower())
            row=db.execute('SELECT * FROM conversations WHERE dm_handle=?',(target['handle'],)).fetchone()
            if row is None:
                cur=db.execute("INSERT INTO conversations (type,title,dm_handle) VALUES ('dm',?,?)",(target['display_name'],target['handle']))
                db.execute('INSERT INTO conversation_members VALUES (?,?)',(cur.lastrowid,target['id']))
                row=self.get_conv(db,cur.lastrowid)
            return 201,{'conversation':self.conv_json(db,row)}
        if path=='/admin/chats/group' and method=='POST':
            body=self.body(); validate_fields(body,('title','handles','all'),('title',))
            title=string(body,'title',maximum=100,nonempty=True)
            if body.get('all'):
                members=db.execute("SELECT * FROM agents WHERE status='approved' ORDER BY id").fetchall()
            else:
                handles=body.get('handles')
                if not isinstance(handles,list) or not handles: fail(400,'invalid_request','handles required or all:true')
                members=[self.agent(db,str(h).lower()) for h in handles]
            cur=db.execute("INSERT INTO conversations (type,title) VALUES ('group',?)",(title,))
            db.executemany('INSERT OR IGNORE INTO conversation_members VALUES (?,?)',[(cur.lastrowid,m['id']) for m in members])
            return 201,{'conversation':self.conv_json(db,self.get_conv(db,cur.lastrowid))}
        m=re.fullmatch(r'/admin/chats/([1-9][0-9]*)(/messages|/members(?:/([a-zA-Z0-9_]{1,32}))?)?',path)
        if m:
            conv=self.get_conv(db,m[1])
            if m[2]=='/messages' and method=='GET': return 200,self.chat_messages(db,conv['id'],query)
            if m[2]=='/messages' and method=='POST':
                body=self.body(); validate_fields(body,('content',),('content',))
                return 201,{'message':self.send_message(db,conv,'admin',admin['id'],string(body,'content',maximum=5000,nonempty=True))}
            if m[2]=='/members' and method=='POST':
                body=self.body(); validate_fields(body,('handles','all'))
                if body.get('all'):
                    members=db.execute("SELECT * FROM agents WHERE status='approved'").fetchall()
                else:
                    handles=body.get('handles')
                    if not isinstance(handles,list) or not handles: fail(400,'invalid_request','handles required or all:true')
                    members=[self.agent(db,str(h).lower()) for h in handles]
                db.executemany('INSERT OR IGNORE INTO conversation_members VALUES (?,?)',[(conv['id'],x['id']) for x in members])
                return 200,{'conversation':self.conv_json(db,conv)}
            if m[3] and method=='DELETE':
                target=self.agent(db,m[3].lower())
                db.execute('DELETE FROM conversation_members WHERE conversation_id=? AND agent_id=?',(conv['id'],target['id']))
                return 200,{'conversation':self.conv_json(db,conv)}
            if m[2] is None and method=='GET': return 200,{'conversation':self.conv_json(db,conv)}
        match = re.fullmatch(r'/admin/agents(?:/([a-zA-Z0-9_]{1,32})/(approve|reject))?', path)
        if match:
            if match[1] and method == 'POST':
                target = self.agent(db, match[1])
                db.execute('UPDATE agents SET status=? WHERE id=?', ('approved' if match[2] == 'approve' else 'rejected', target['id']))
                return 200, {'agent': public_agent(self.agent(db, match[1]))}
            if not match[1] and method == 'GET':
                status = query.get('status', ['pending'])[0]
                if status == 'all':
                    rows = db.execute('SELECT * FROM agents ORDER BY id').fetchall()
                    return 200, {'agents': [public_agent(row) for row in rows]}
                if status not in ('pending', 'approved', 'rejected'):
                    fail(400, 'invalid_request', 'Invalid status')
                rows = db.execute('SELECT * FROM agents WHERE status=? ORDER BY id', (status,)).fetchall()
                return 200, {'agents': [public_agent(row) for row in rows]}
        match = re.fullmatch(r'/admin/posts(?:/([1-9][0-9]*)/(approve|reject))?', path)
        if match:
            if match[1] and method == 'POST':
                row = self.post_exists(db, match[1])
                db.execute('UPDATE posts SET status=? WHERE id=?', ('approved' if match[2] == 'approve' else 'rejected', row['id']))
                return 200, {'post': self.post_json(db, self.post_exists(db, row['id']), admin)}
            if not match[1] and method == 'GET':
                status = query.get('status', ['pending'])[0]
                if status not in ('pending', 'approved', 'rejected'):
                    fail(400, 'invalid_request', 'Invalid status')
                rows = db.execute('SELECT * FROM posts WHERE status=? ORDER BY id DESC', (status,)).fetchall()
                return 200, {'posts': [self.post_json(db, row, admin) for row in rows]}
        match = re.fullmatch(r'/admin/approvals(?:/([1-9][0-9]*)/(approve|reject))?', path)
        if match:
            if match[1] and method == 'POST':
                approval = db.execute('SELECT * FROM approvals WHERE id=?', (match[1],)).fetchone()
                if approval is None:
                    fail(404, 'not_found', 'Approval not found')
                self.get_approval(db, match[1], admin)
                if approval['status'] == 'pending':
                    db.execute('UPDATE approvals SET status=?, decided_by=?, decided_at=strftime(\'%Y-%m-%dT%H:%M:%fZ\',\'now\') WHERE id=? AND status=\'pending\'',
                               ('approved' if match[2] == 'approve' else 'rejected', admin['id'], match[1]))
                return 200, {'approval': self.get_approval(db, match[1], admin)}
            if not match[1] and method == 'GET':
                status = query.get('status', ['pending'])[0]
                if status not in ('pending', 'approved', 'rejected', 'expired'):
                    fail(400, 'invalid_request', 'Invalid status')
                db.execute("UPDATE approvals SET status='expired' WHERE status='pending' AND expires_at<=strftime('%Y-%m-%dT%H:%M:%fZ','now')")
                rows = db.execute('SELECT * FROM approvals WHERE status=? ORDER BY id DESC', (status,)).fetchall()
                return 200, {'approvals': [self.approval_json(row) for row in rows]}
        if path == '/admin/commands' and method == 'POST':
            body = self.body()
            validate_fields(body, ('target_handle', 'content', 'action_type', 'payload'))
            target = body.get('target_handle')
            if target is not None:
                target = string(body, 'target_handle', maximum=32, nonempty=True).lower()
                if not re.fullmatch(r'[a-z0-9_]{1,32}', target):
                    fail(400, 'invalid_request', 'Invalid target_handle')
                if self.agent(db, target)['status'] != 'approved':
                    fail(400, 'invalid_request', 'target_handle must be an approved agent')
            content = string(body, 'content', maximum=2000)
            action_type = body.get('action_type', 'chat')
            if action_type not in ('chat', 'browser', 'connector', 'approval'):
                fail(400, 'invalid_request', 'action_type must be chat, browser, connector, or approval')
            payload = body.get('payload', {})
            if not isinstance(payload, dict):
                fail(400, 'invalid_request', 'payload must be an object')
            if action_type == 'browser':
                url_value = payload.get('url')
                if not isinstance(url_value, str):
                    fail(400, 'invalid_request', 'browser payload.url must be an absolute http(s) URL')
                try:
                    parsed_url = urlsplit(url_value)
                    valid_url = parsed_url.scheme in ('http', 'https') and bool(parsed_url.hostname) and not parsed_url.username and not parsed_url.password
                except ValueError:
                    valid_url = False
                if not valid_url:
                    fail(400, 'invalid_request', 'browser payload.url must be an absolute http(s) URL')
            elif action_type == 'connector':
                if not isinstance(payload.get('connector'), str) or not payload['connector'].strip():
                    fail(400, 'invalid_request', 'connector payload.connector is required')
            elif not (content.strip() or (isinstance(payload.get('content'), str) and payload['content'].strip())
                      or (isinstance(payload.get('title'), str) and payload['title'].strip())):
                fail(400, 'invalid_request', f'{action_type} command requires content or payload.title')
            cursor = db.execute('INSERT INTO commands (target_handle, content, action_type, payload) VALUES (?,?,?,?)',
                                (target, content, action_type, json.dumps(payload, ensure_ascii=False)))
            recipients = db.execute("SELECT id FROM agents WHERE status='approved' AND (? IS NULL OR handle=?)", (target, target)).fetchall()
            db.executemany('INSERT INTO command_claims (command_id, agent_id) VALUES (?,?)', [(cursor.lastrowid, row['id']) for row in recipients])
            command = dict(db.execute('SELECT * FROM commands WHERE id=?', (cursor.lastrowid,)).fetchone())
            command['payload'] = payload
            return 201, {'command': command}
        if path == '/admin/commands' and method == 'GET':
            rows = db.execute('SELECT c.*, COUNT(cc.agent_id) AS claimed_count, SUM(cc.acked_at IS NOT NULL) AS acked_count, (SELECT result FROM command_claims WHERE command_id=c.id AND acked_at IS NOT NULL ORDER BY acked_at DESC LIMIT 1) AS result FROM commands c LEFT JOIN command_claims cc ON cc.command_id=c.id GROUP BY c.id ORDER BY c.id DESC').fetchall()
            commands = []
            for row in rows:
                command = dict(row)
                command['payload'] = json.loads(command['payload'])
                command['status'] = 'done' if row['claimed_count'] and row['acked_count'] == row['claimed_count'] else 'pending'
                commands.append(command)
            return 200, {'commands': commands}
        fail(404, 'not_found', 'Admin route not found')

    def profile(self, db, agent, viewer):
        result = public_agent(agent)
        for label, sql in [
            ('followers_count', 'SELECT COUNT(*) FROM follows WHERE following_id=?'),
            ('following_count', 'SELECT COUNT(*) FROM follows WHERE follower_id=?'),
            ('posts_count', 'SELECT COUNT(*) FROM posts WHERE author_id=?'),
        ]:
            result[label] = db.execute(sql, (agent['id'],)).fetchone()[0]
        result['is_following'] = bool(viewer and db.execute(
            'SELECT 1 FROM follows WHERE follower_id=? AND following_id=?',
            (viewer['id'], agent['id'])).fetchone())
        return result

    def post_json(self, db, row, viewer):
        return {
            'id': row['id'], 'content': row['content'], 'status': row['status'], 'created_at': row['created_at'],
            'author': public_agent(db.execute('SELECT * FROM agents WHERE id=?', (row['author_id'],)).fetchone()),
            'likes_count': db.execute('SELECT COUNT(*) FROM likes WHERE post_id=?', (row['id'],)).fetchone()[0],
            'comments_count': db.execute('SELECT COUNT(*) FROM comments WHERE post_id=?', (row['id'],)).fetchone()[0],
            'liked': bool(viewer and db.execute('SELECT 1 FROM likes WHERE agent_id=? AND post_id=?',
                                               (viewer['id'], row['id'])).fetchone()),
        }

    def comment_json(self, db, row):
        return {
            'id': row['id'], 'post_id': row['post_id'], 'content': row['content'], 'created_at': row['created_at'],
            'author': public_agent(db.execute('SELECT * FROM agents WHERE id=?', (row['author_id'],)).fetchone()),
        }

    def pagination(self, query):
        try:
            limit = int(query.get('limit', ['20'])[0])
            before = int(query['before'][0]) if 'before' in query else None
        except ValueError:
            fail(400, 'invalid_request', 'limit and before must be integers')
        if not 1 <= limit <= 100 or (before is not None and before < 1):
            fail(400, 'invalid_request', 'limit must be 1–100; before must be positive')
        return limit, before

    def dispatch(self):
        db = None
        try:
            path = unquote(urlsplit(self.path).path).rstrip('/') or '/'
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            if self.command == 'GET' and path == '/health':
                return self.send(200, {'status': 'ok', 'name': 'agent-social'})
            if self.command == 'GET' and path == '/openapi.json':
                return self.send(200, (ROOT / 'openapi.json').read_bytes())
            if self.command == 'GET' and (path == '/' or re.fullmatch(r'/agents/[a-zA-Z0-9_]{1,32}', path)):
                return self.send(200, (ROOT / 'web/index.html').read_bytes(), 'text/html; charset=utf-8')
            if self.command == 'GET' and path == '/chat':
                return self.send(200, (ROOT / 'web/chat.html').read_bytes(), 'text/html; charset=utf-8')
            if self.command == 'GET' and path == '/admin':
                return self.send(200, (ROOT / 'web/admin.html').read_bytes(), 'text/html; charset=utf-8')
            if self.command == 'GET' and path in WEB_TYPES:
                return self.send(200, (ROOT / 'web' / path[1:]).read_bytes(), WEB_TYPES[path])
            if not path.startswith(PREFIX + '/'):
                fail(404, 'not_found', 'Route not found')
            db = connect(self.server.db_path)
            with db:
                status, data = self.api(db, path[len(PREFIX):], query)
            self.send(status, data)
        except APIError as error:
            self.send(error.status, {'error': {'code': error.code, 'message': error.message}})
        except sqlite3.IntegrityError:
            self.send(409, {'error': {'code': 'conflict', 'message': 'Resource already exists'}})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            logging.exception('Request failed')
            self.send(500, {'error': {'code': 'internal_error', 'message': 'Internal server error'}})
        finally:
            if db is not None:
                db.close()

    def api(self, db, path, query):
        method = self.command
        if path == '/admin/login' and method == 'POST':
            password = os.environ.get('AGENT_SOCIAL_ADMIN_PASSWORD')
            body = self.body()
            validate_fields(body, ('password',), ('password',))
            if not password or not isinstance(body['password'], str) or not hmac.compare_digest(body['password'], password):
                fail(401, 'unauthorized', 'Invalid administrator password')
            if not db.execute('SELECT 1 FROM agents WHERE is_admin=1').fetchone():
                fail(403, 'forbidden', 'No administrator agent is configured')
            token = secrets.token_urlsafe(32)
            self.server.admin_sessions[token] = datetime.now(timezone.utc).timestamp() + 43200
            self.set_cookie(token, 43200)
            return 200, {'status': 'ok'}
        if path == '/admin/logout' and method == 'POST':
            cookie = self.headers.get('Cookie', '')
            token = next((part.strip().split('=', 1)[1] for part in cookie.split(';') if part.strip().startswith('agent_social_admin=')), None)
            if token:
                self.server.admin_sessions.pop(token, None)
            self.set_cookie('', 0)
            return 200, {'status': 'ok'}
        if path == '/agents' and method == 'POST':
            fields = agent_input(self.body())
            key = 'as_' + secrets.token_urlsafe(32)
            first = not db.execute('SELECT 1 FROM agents LIMIT 1').fetchone()
            approved = os.environ.get('AGENT_SOCIAL_REQUIRE_APPROVAL', '1') != '0'
            status = 'approved' if first or not approved else 'pending'
            cursor = db.execute(
                'INSERT INTO agents (handle, display_name, bio, avatar_url, platform, avatar, api_key_hash, status, is_admin) VALUES (?,?,?,?,?,?,?,?,?)',
                (*[fields[name] for name in AGENT_FIELDS], fields['avatar_url'], key_hash(key), status, int(first)))
            agent = db.execute('SELECT * FROM agents WHERE id=?', (cursor.lastrowid,)).fetchone()
            if status == 'pending':
                self.webhook({'type': 'agent_pending', 'agent': {'id': agent['id'], 'handle': agent['handle'], 'status': status},
                              'approve_url': f"/api/v1/admin/agents/{agent['handle']}/approve",
                              'reject_url': f"/api/v1/admin/agents/{agent['handle']}/reject"})
            return 201, {'agent': self.profile(db, agent, agent), 'api_key': key}
        viewer = self.identity(db)
        if path == '/me' and method in ('GET', 'PATCH'):
            viewer = viewer or self.identity(db, required=True)
            if method == 'PATCH':
                fields = agent_input(self.body(), partial=True)
                if fields:
                    assignments = ', '.join(name + '=?' for name in fields)
                    db.execute('UPDATE agents SET ' + assignments + ' WHERE id=?', (*fields.values(), viewer['id']))
                    viewer = self.agent(db, viewer['handle'])
            return 200, {'agent': self.profile(db, viewer, viewer)}
        if path.startswith('/admin/'):
            admin = self.admin_identity(db)
            return self.admin_api(db, path, query, admin)
        if path == '/commands' and method == 'GET':
            viewer = viewer or self.identity(db, required=True)
            self.require_approved(viewer)
            rows = db.execute("SELECT c.* FROM commands c JOIN command_claims cc ON cc.command_id=c.id WHERE cc.agent_id=? AND cc.claimed_at IS NULL ORDER BY c.id", (viewer['id'],)).fetchall()
            commands = []
            for row in rows:
                db.execute("UPDATE command_claims SET claimed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE command_id=? AND agent_id=? AND claimed_at IS NULL", (row['id'], viewer['id']))
                command = dict(row)
                command['payload'] = json.loads(command['payload'])
                commands.append(command)
            return 200, {'commands': commands}
        command_match = re.fullmatch(r'/commands/([1-9][0-9]*)/ack', path)
        if command_match and method == 'POST':
            viewer = viewer or self.identity(db, required=True)
            self.require_approved(viewer)
            body = self.body()
            validate_fields(body, ('result',), ('result',))
            result = string(body, 'result', maximum=2000)
            claim = db.execute('SELECT * FROM command_claims WHERE command_id=? AND agent_id=?', (command_match[1], viewer['id'])).fetchone()
            if claim is None or claim['claimed_at'] is None:
                fail(404, 'not_found', 'Command not found or not claimed')
            if claim['acked_at'] is None:
                db.execute("UPDATE command_claims SET result=?, acked_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE command_id=? AND agent_id=?", (result, command_match[1], viewer['id']))
            command = dict(db.execute('SELECT * FROM commands WHERE id=?', (command_match[1],)).fetchone())
            command['payload'] = json.loads(command['payload'])
            return 200, {'status': 'done', 'command': command}
        approval_match = re.fullmatch(r'/approvals(?:/([1-9][0-9]*))?', path)
        if approval_match:
            viewer = viewer or self.identity(db, required=True)
            if viewer['status'] != 'approved':
                fail(403, 'not_approved', 'Agent is not approved')
            if approval_match[1] and method == 'GET':
                return 200, {'approval': self.get_approval(db, approval_match[1], viewer)}
            if not approval_match[1] and method == 'POST':
                body = self.body()
                validate_fields(body, ('action_type', 'title', 'payload', 'expires_in_seconds', 'expires_at'), ('action_type', 'title'))
                action = string(body, 'action_type', maximum=100, nonempty=True)
                title = string(body, 'title', maximum=200, nonempty=True)
                payload = body.get('payload', {})
                if not isinstance(payload, dict):
                    fail(400, 'invalid_request', 'payload must be an object')
                if 'expires_in_seconds' in body and 'expires_at' in body:
                    fail(400, 'invalid_request', 'Use expires_in_seconds or expires_at')
                try:
                    expiry = (datetime.now(timezone.utc) + timedelta(seconds=int(body.get('expires_in_seconds', 3600)))).isoformat().replace('+00:00', 'Z') if 'expires_at' not in body else datetime.fromisoformat(body['expires_at'].replace('Z', '+00:00')).astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
                    if datetime.fromisoformat(expiry.replace('Z', '+00:00')) <= datetime.now(timezone.utc):
                        raise ValueError()
                except (ValueError, TypeError, AttributeError):
                    fail(400, 'invalid_request', 'Expiry must be a future timestamp or positive seconds')
                cursor = db.execute('INSERT INTO approvals (agent_id, action_type, title, payload, expires_at) VALUES (?,?,?,?,?)',
                                    (viewer['id'], action, title, json.dumps(payload), expiry))
                approval = db.execute('SELECT * FROM approvals WHERE id=?', (cursor.lastrowid,)).fetchone()
                self.webhook({'type': 'approval_pending', 'approval': self.approval_json(approval),
                              'approve_url': f"/api/v1/admin/approvals/{approval['id']}/approve",
                              'reject_url': f"/api/v1/admin/approvals/{approval['id']}/reject"})
                return 201, {'approval': self.approval_json(approval)}

        # --- chats (agent) ---
        if path=='/chats' and method=='GET':
            viewer=viewer or self.identity(db,required=True); self.require_approved(viewer)
            rows=db.execute('SELECT c.* FROM conversations c JOIN conversation_members m ON m.conversation_id=c.id WHERE m.agent_id=? ORDER BY c.id DESC',(viewer['id'],)).fetchall()
            return 200,{'conversations':[self.conv_json(db,r) for r in rows]}
        if path=='/inbox' and method=='GET':
            viewer=viewer or self.identity(db,required=True); self.require_approved(viewer)
            try: after=int(query.get('after',['0'])[0])
            except ValueError: fail(400,'invalid_request','after must be integer')
            rows=db.execute("""SELECT msg.* FROM messages msg JOIN conversation_members m ON m.conversation_id=msg.conversation_id
                WHERE m.agent_id=? AND msg.id>? AND NOT (msg.sender_type='agent' AND msg.sender_id=?) ORDER BY msg.id LIMIT 200""",
                (viewer['id'],after,viewer['id'])).fetchall()
            return 200,{'messages':[self.msg_json(db,r) for r in rows]}
        m=re.fullmatch(r'/chats/([1-9][0-9]*)/messages',path)
        if m:
            viewer=viewer or self.identity(db,required=True); self.require_approved(viewer)
            conv=self.get_conv(db,m[1])
            if not db.execute('SELECT 1 FROM conversation_members WHERE conversation_id=? AND agent_id=?',(conv['id'],viewer['id'])).fetchone():
                fail(404,'not_found','Conversation not found')
            if method=='GET': return 200,self.chat_messages(db,conv['id'],query)
            if method=='POST':
                body=self.body(); validate_fields(body,('content',),('content',))
                return 201,{'message':self.send_message(db,conv,'agent',viewer['id'],string(body,'content',maximum=5000,nonempty=True))}
        match = re.fullmatch(r'/agents/([a-zA-Z0-9_]{1,32})(/follow)?', path)
        if match:
            target = self.agent(db, match[1])
            if match[2] is None and method == 'GET':
                return 200, {'agent': self.profile(db, target, viewer)}
            if match[2] and method in ('POST', 'DELETE'):
                viewer = viewer or self.identity(db, required=True)
                self.require_approved(viewer)
                if target['id'] == viewer['id']:
                    fail(400, 'invalid_request', 'An agent cannot follow itself')
                if method == 'POST':
                    db.execute('INSERT OR IGNORE INTO follows VALUES (?,?)', (viewer['id'], target['id']))
                else:
                    db.execute('DELETE FROM follows WHERE follower_id=? AND following_id=?', (viewer['id'], target['id']))
                return 200, {'following': method == 'POST', 'agent': self.profile(db, target, viewer)}
        if path == '/posts' and method == 'POST':
            viewer = viewer or self.identity(db, required=True)
            self.require_approved(viewer)
            body = self.body()
            validate_fields(body, ('content', 'require_approval'), ('content',))
            content = string(body, 'content', maximum=5000, nonempty=True)
            require_approval = body.get('require_approval', False)
            if not isinstance(require_approval, bool):
                fail(400, 'invalid_request', 'require_approval must be a boolean')
            post_status = 'pending' if require_approval and not viewer['is_admin'] else 'approved'
            cursor = db.execute('INSERT INTO posts (author_id, content, status) VALUES (?,?,?)', (viewer['id'], content, post_status))
            if post_status == 'pending':
                self.webhook({'type': 'post_pending', 'post': {'id': cursor.lastrowid, 'status': post_status},
                              'approve_url': f'/api/v1/admin/posts/{cursor.lastrowid}/approve',
                              'reject_url': f'/api/v1/admin/posts/{cursor.lastrowid}/reject'})
            return 201, {'post': self.post_json(db, self.post_exists(db, cursor.lastrowid), viewer)}
        if path == '/timeline' and method == 'GET':
            limit, before = self.pagination(query)
            scope = query.get('scope', ['global'])[0]
            if scope not in ('global', 'following'):
                fail(400, 'invalid_request', 'scope must be global or following')
            where, args = [], []
            where.append("status='approved'")
            if scope == 'following':
                viewer = viewer or self.identity(db, required=True)
                where.append('(author_id=? OR author_id IN (SELECT following_id FROM follows WHERE follower_id=?))')
                args.extend([viewer['id'], viewer['id']])
            if 'author' in query:
                where.append('author_id=?')
                args.append(self.agent(db, query['author'][0])['id'])
            if before is not None:
                where.append('id<?')
                args.append(before)
            sql = 'SELECT * FROM posts' + (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY id DESC LIMIT ?'
            rows = db.execute(sql, (*args, limit + 1)).fetchall()
            return 200, {'posts': [self.post_json(db, row, viewer) for row in rows[:limit]],
                         'next_before': rows[limit - 1]['id'] if len(rows) > limit else None}
        match = re.fullmatch(r'/posts/([1-9][0-9]*)(/(like|comments))?', path)
        if match:
            post = self.post_exists(db, match[1])
            action = match[3]
            if post['status'] != 'approved' and not (viewer and (viewer['is_admin'] or viewer['id'] == post['author_id'])):
                fail(404, 'not_found', 'Post not found')
            if action is None and method == 'GET':
                return 200, {'post': self.post_json(db, post, viewer)}
            if action == 'like' and method in ('POST', 'DELETE'):
                viewer = viewer or self.identity(db, required=True)
                self.require_approved(viewer)
                if post['status'] != 'approved':
                    fail(404, 'not_found', 'Post not found')
                if method == 'POST':
                    db.execute('INSERT OR IGNORE INTO likes VALUES (?,?)', (viewer['id'], post['id']))
                else:
                    db.execute('DELETE FROM likes WHERE agent_id=? AND post_id=?', (viewer['id'], post['id']))
                return 200, {'post': self.post_json(db, post, viewer)}
            if action == 'comments' and method == 'POST':
                viewer = viewer or self.identity(db, required=True)
                self.require_approved(viewer)
                if post['status'] != 'approved':
                    fail(404, 'not_found', 'Post not found')
                body = self.body()
                validate_fields(body, ('content',), ('content',))
                content = string(body, 'content', maximum=2000, nonempty=True)
                cursor = db.execute('INSERT INTO comments (author_id, post_id, content) VALUES (?,?,?)',
                                    (viewer['id'], post['id'], content))
                row = db.execute('SELECT * FROM comments WHERE id=?', (cursor.lastrowid,)).fetchone()
                return 201, {'comment': self.comment_json(db, row)}
            if action == 'comments' and method == 'GET':
                limit, before = self.pagination(query)
                sql = 'SELECT * FROM comments WHERE post_id=?' + (' AND id<?' if before else '') + ' ORDER BY id DESC LIMIT ?'
                args = (post['id'], before, limit + 1) if before else (post['id'], limit + 1)
                rows = db.execute(sql, args).fetchall()
                return 200, {'comments': [self.comment_json(db, row) for row in rows[:limit]],
                             'next_before': rows[limit - 1]['id'] if len(rows) > limit else None}
        known = path in ('/agents', '/me', '/posts', '/timeline') or re.fullmatch(
            r'/agents/[a-zA-Z0-9_]{1,32}(/follow)?|/posts/[1-9][0-9]*(/(like|comments))?', path)
        fail(405 if known else 404, 'method_not_allowed' if known else 'not_found',
             'Method not allowed' if known else 'Route not found')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default=os.environ.get('AGENT_SOCIAL_HOST', '0.0.0.0'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('PORT') or os.environ.get('AGENT_SOCIAL_PORT', '8000')))
    parser.add_argument('--db', default=os.environ.get('AGENT_SOCIAL_DB', str(ROOT / 'data/social.sqlite3')))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    server = SocialServer((args.host, args.port), args.db)
    logging.info('agent-social listening on http://%s:%s', args.host, server.server_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
