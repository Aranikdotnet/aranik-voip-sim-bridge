#!/usr/bin/env python3
"""Private VPN-only SMS API and durable inbox/outgoing idempotency ledger."""
import hmac
import contextlib
import http.server
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse

with open(os.environ.get('VOIP_SMS_GATEWAY_CONFIG', '/etc/voip-sms-gateway.json')) as config_file:
    CONFIG = json.load(config_file)
DB = '/var/lib/voip-sms-gateway/messages.sqlite3'
MAP_LOCK = threading.Lock()


@contextlib.contextmanager
def db():
    connection = sqlite3.connect(DB, timeout=20)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def transport(request, kind='map'):
    with MAP_LOCK:
        name = 'pbap' if kind == 'pbap' else 'map'
        subprocess.run(['docker', 'cp', '/opt/voip-sms/' + name + '_transport.py',
                        'asterisk-mobile:/tmp/voip-' + name + '-transport.py'], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        result = subprocess.run(['docker', 'exec', '-i', 'asterisk-mobile', 'python3',
                                 '/tmp/voip-' + name + '-transport.py'], input=json.dumps(request),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180)
        if result.returncode:
            raise RuntimeError('MAP helper process failed')
        return json.loads(result.stdout)


def initialize_db():
    with db() as conn:
        conn.executescript('''CREATE TABLE IF NOT EXISTS meta(name TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE IF NOT EXISTS seen(handle TEXT PRIMARY KEY,created REAL);
        CREATE TABLE IF NOT EXISTS inbox(id INTEGER PRIMARY KEY,handle TEXT UNIQUE,sender TEXT,body TEXT,created REAL,ack INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS outgoing(id TEXT PRIMARY KEY,number TEXT,body TEXT,result TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS missed_calls(id TEXT PRIMARY KEY,number TEXT,call_time TEXT,created REAL,ack INTEGER DEFAULT 0);''')
        conn.execute("UPDATE outgoing SET result=? WHERE result=?",
                     (json.dumps({'status': 'unknown', 'error': 'Worker restarted during submission'}),
                      json.dumps({'status': 'in_progress'})))


def store_missed_calls(conn, events):
    seeded = bool(conn.execute("SELECT 1 FROM meta WHERE name='calls_seeded'").fetchone())
    fresh = 0
    for event in events:
        if not re.fullmatch(r'[0-9a-f]{64}', event['id']):
            raise ValueError('Invalid call event ID')
        inserted = conn.execute('INSERT OR IGNORE INTO missed_calls VALUES(?,?,?,?,?)',
                               (event['id'], event['number'], event['call_time'], time.time(), 0 if seeded else 1)).rowcount
        fresh += inserted if seeded else 0
    conn.execute("INSERT OR IGNORE INTO meta VALUES('calls_seeded','1')")
    return fresh, not seeded


def voice_idle():
    try:
        result = subprocess.run(['docker', 'exec', 'asterisk-mobile', 'asterisk', '-rx',
                                 'core show channels count'], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, universal_newlines=True, timeout=8)
        return result.returncode == 0 and bool(re.search(r'(?m)^0 active channels\s*$', result.stdout))
    except Exception:
        return False


def poll_calls():
    while True:
        try:
            if voice_idle():
                result = transport({'action': 'missed_scan'}, kind='pbap')
                if result.get('status') != 'ok':
                    raise RuntimeError('Missed-call history unavailable')
                with db() as conn:
                    fresh, baseline = store_missed_calls(conn, result['calls'])
                if fresh or baseline:
                    print('MISSED_CALLS_BASELINE_READY' if baseline else 'MISSED_CALLS_QUEUED count=' + str(fresh), flush=True)
        except Exception as error:
            print('MISSED_CALLS_POLL_RETRY ' + type(error).__name__, flush=True)
        time.sleep(45)


def poll():
    while True:
        try:
            with db() as conn:
                known = [row[0] for row in conn.execute('SELECT handle FROM seen ORDER BY created DESC LIMIT 2000')]
                seeded = bool(conn.execute("SELECT 1 FROM meta WHERE name='seeded'").fetchone())
            result = transport({'action': 'scan', 'known': known, 'seed': not seeded})
            if result['status'] != 'ok':
                raise RuntimeError('MAP inbox unavailable')
            with db() as conn:
                for message in reversed(result['messages']):
                    fresh = conn.execute('INSERT OR IGNORE INTO seen VALUES(?,?)',
                                         (message['handle'], time.time())).rowcount
                    if fresh and 'body' in message:
                        conn.execute('INSERT INTO inbox(handle,sender,body,created) VALUES(?,?,?,?)',
                                     (message['handle'], message['sender'], message['body'], time.time()))
                        print('SMS_INBOUND_QUEUED', flush=True)
                if not seeded:
                    conn.execute("INSERT OR IGNORE INTO meta VALUES('seeded','1')")
                    print('MAP_INBOX_BASELINE_READY', flush=True)
        except Exception as error:
            print('MAP_POLL_RETRY ' + type(error).__name__, flush=True)
        time.sleep(12)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, code, data):
        payload = json.dumps(data, ensure_ascii=True).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def authorized(self):
        supplied = self.headers.get('Authorization', '')
        if self.client_address[0] != '10.77.60.1' or not hmac.compare_digest(supplied, 'Bearer ' + CONFIG['token']):
            self.reply(403, {'error': 'Forbidden'})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        path = urllib.parse.urlparse(self.path)
        if path.path == '/inbox':
            with db() as conn:
                rows = conn.execute('SELECT id,sender,body,created FROM inbox WHERE ack=0 ORDER BY id LIMIT 30').fetchall()
            self.reply(200, {'messages': [dict(row) for row in rows]})
        elif path.path == '/health':
            with db() as conn:
                seeded = bool(conn.execute("SELECT 1 FROM meta WHERE name='seeded'").fetchone())
                calls_seeded = bool(conn.execute("SELECT 1 FROM meta WHERE name='calls_seeded'").fetchone())
            self.reply(200, {'ready': seeded, 'calls_ready': calls_seeded})
        elif path.path == '/calls':
            with db() as conn:
                rows = conn.execute('SELECT id,number,call_time FROM missed_calls WHERE ack=0 ORDER BY created LIMIT 100').fetchall()
            self.reply(200, {'calls': [dict(row) for row in rows]})
        else:
            self.reply(404, {'error': 'Not found'})

    def do_POST(self):
        if not self.authorized():
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 12000:
                raise ValueError('Invalid payload size')
            request = json.loads(self.rfile.read(size))
            if self.path == '/calls/ack':
                event_id = request['id']
                if not isinstance(event_id, str) or not re.fullmatch(r'[0-9a-f]{64}', event_id):
                    raise ValueError('Invalid call event ID')
                with db() as conn:
                    conn.execute('UPDATE missed_calls SET ack=1 WHERE id=?', (event_id,))
                self.reply(200, {'status': 'acked'})
                return
            if self.path == '/ack':
                with db() as conn:
                    conn.execute('UPDATE inbox SET ack=1 WHERE id=?', (int(request['id']),))
                self.reply(200, {'status': 'acked'})
                return
            if self.path != '/send':
                self.reply(404, {'error': 'Not found'})
                return
            request_id, number, body = request['id'], request['number'], request['body']
            if not re.fullmatch(r'[0-9a-f-]{36}', request_id):
                raise ValueError('Invalid request id')
            if not re.fullmatch(r'\+?[0-9]{8,15}', number) or not isinstance(body, str) or not 0 < len(body) <= 320 or '\x00' in body:
                raise ValueError('Invalid SMS')
            with db() as conn:
                cached = conn.execute('SELECT number,body,result FROM outgoing WHERE id=?', (request_id,)).fetchone()
                if cached:
                    if cached['number'] != number or cached['body'] != body:
                        raise ValueError('Idempotency conflict')
                    self.reply(200, json.loads(cached['result']))
                    return
                conn.execute('INSERT INTO outgoing VALUES(?,?,?,?,?)',
                             (request_id, number, body, json.dumps({'status': 'in_progress'}), time.time()))
            try:
                result = transport({'action': 'send', 'number': number, 'body': body})
            except Exception:
                result = {'status': 'unknown', 'error': 'Check recipient before retrying'}
            with db() as conn:
                conn.execute('UPDATE outgoing SET result=? WHERE id=?', (json.dumps(result), request_id))
            print('SMS_SUBMIT_RESULT ' + result['status'], flush=True)
            self.reply(200, result)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            self.reply(400, {'error': 'Invalid request'})
        except Exception:
            self.reply(503, {'error': 'Gateway unavailable'})


if __name__ == '__main__':
    os.umask(0o077)
    initialize_db()
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=poll_calls, daemon=True).start()
    print('SMS_GATEWAY_LISTEN 10.77.60.2:8766', flush=True)
    http.server.ThreadingHTTPServer(('10.77.60.2', 8766), Handler).serve_forever()
