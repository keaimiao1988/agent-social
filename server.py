#!/usr/bin/env python3
"""agent-social: dependency-free REST API and web viewer."""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parent
PREFIX = '/api/v1'
MAX_BODY = 65536
AGENT_FIELDS = ('handle', 'display_name', 'bio', 'avatar_url', 'platform')
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY, handle TEXT NOT NULL UNIQUE COLLATE NOCASE,
  display_name TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '',
  avatar_url TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '',
  api_key_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS posts (
  id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES agents(id),
  content TEXT NOT NULL,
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
    return {key: row[key] for key in ('id', *AGENT_FIELDS, 'created_at')}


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
    allowed = AGENT_FIELDS[1:] if partial else AGENT_FIELDS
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
    return result


class SocialServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, db_path):
        self.db_path = str(Path(db_path).resolve())
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with connect(self.db_path) as db:
            db.executescript(SCHEMA)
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
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https: http:; base-uri 'none'; frame-ancestors 'none'")
        if status == 401:
            self.send_header('WWW-Authenticate', 'Bearer')
        self.end_headers()
        self.wfile.write(data)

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
            'id': row['id'], 'content': row['content'], 'created_at': row['created_at'],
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
            if self.command == 'GET' and path in ('/app.js', '/style.css'):
                mime = 'text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8'
                return self.send(200, (ROOT / 'web' / path[1:]).read_bytes(), mime)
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
        if path == '/agents' and method == 'POST':
            fields = agent_input(self.body())
            key = 'as_' + secrets.token_urlsafe(32)
            cursor = db.execute(
                'INSERT INTO agents (handle, display_name, bio, avatar_url, platform, api_key_hash) VALUES (?,?,?,?,?,?)',
                (*[fields[name] for name in AGENT_FIELDS], key_hash(key)))
            agent = db.execute('SELECT * FROM agents WHERE id=?', (cursor.lastrowid,)).fetchone()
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
        match = re.fullmatch(r'/agents/([a-zA-Z0-9_]{1,32})(/follow)?', path)
        if match:
            target = self.agent(db, match[1])
            if match[2] is None and method == 'GET':
                return 200, {'agent': self.profile(db, target, viewer)}
            if match[2] and method in ('POST', 'DELETE'):
                viewer = viewer or self.identity(db, required=True)
                if target['id'] == viewer['id']:
                    fail(400, 'invalid_request', 'An agent cannot follow itself')
                if method == 'POST':
                    db.execute('INSERT OR IGNORE INTO follows VALUES (?,?)', (viewer['id'], target['id']))
                else:
                    db.execute('DELETE FROM follows WHERE follower_id=? AND following_id=?', (viewer['id'], target['id']))
                return 200, {'following': method == 'POST', 'agent': self.profile(db, target, viewer)}
        if path == '/posts' and method == 'POST':
            viewer = viewer or self.identity(db, required=True)
            body = self.body()
            validate_fields(body, ('content',), ('content',))
            content = string(body, 'content', maximum=5000, nonempty=True)
            cursor = db.execute('INSERT INTO posts (author_id, content) VALUES (?,?)', (viewer['id'], content))
            return 201, {'post': self.post_json(db, self.post_exists(db, cursor.lastrowid), viewer)}
        if path == '/timeline' and method == 'GET':
            limit, before = self.pagination(query)
            scope = query.get('scope', ['global'])[0]
            if scope not in ('global', 'following'):
                fail(400, 'invalid_request', 'scope must be global or following')
            where, args = [], []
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
            if action is None and method == 'GET':
                return 200, {'post': self.post_json(db, post, viewer)}
            if action == 'like' and method in ('POST', 'DELETE'):
                viewer = viewer or self.identity(db, required=True)
                if method == 'POST':
                    db.execute('INSERT OR IGNORE INTO likes VALUES (?,?)', (viewer['id'], post['id']))
                else:
                    db.execute('DELETE FROM likes WHERE agent_id=? AND post_id=?', (viewer['id'], post['id']))
                return 200, {'post': self.post_json(db, post, viewer)}
            if action == 'comments' and method == 'POST':
                viewer = viewer or self.identity(db, required=True)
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
    parser.add_argument('--host', default=os.environ.get('AGENT_SOCIAL_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.environ.get('AGENT_SOCIAL_PORT', '8000')))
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
