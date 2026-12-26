#!/usr/bin/env python3
"""Loopback FastAGI intake, durable SMS queue and local AMI/SIP handoff."""
import base64
import contextlib
import hashlib
import json
import os
import re
import socket
import socketserver
import sqlite3
import threading
import time
import unicodedata
import urllib.request
import uuid

with open(os.environ.get('VOIP_SMS_CONFIG', '/etc/voip-sms-cloud.json')) as config_file:
    CONFIG = json.load(config_file)
DB = '/var/lib/voip-sms-cloud/messages.sqlite3'
ACCOUNTS = ('2001', '2002')


@contextlib.contextmanager
def db():
    conn = sqlite3.connect(DB, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def api(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request('http://10.77.60.2:8766' + path, data=data,
                                 headers={'Authorization': 'Bearer ' + CONFIG['gateway_token'],
                                          'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=200) as response:
        return json.load(response)


def ami(action, fields=None, listing=False):
    def send(sock, values):
        for key, value in values.items():
            if '\r' in str(value) or '\n' in str(value):
                raise ValueError('Invalid AMI field')
        sock.sendall(('\r\n'.join(key + ': ' + str(value) for key, value in values.items()) + '\r\n\r\n').encode())

    def frame(stream):
        result = {}
        while True:
            line = stream.readline(65536)
            if not line:
                raise ConnectionError('AMI disconnected')
            line = line.decode('utf-8', 'replace').strip('\r\n')
            if not line:
                if result:
                    return result
                continue
            if ': ' in line:
                key, value = line.split(': ', 1)
                result[key] = value

    with socket.create_connection(('127.0.0.1', 5038), timeout=8) as sock:
        sock.settimeout(8)
        stream = sock.makefile('rb')
        stream.readline()  # AMI banner
        send(sock, {'Action': 'Login', 'Username': 'voip-sms', 'Secret': CONFIG['ami_secret'], 'Events': 'off'})
        if frame(stream).get('Response') != 'Success':
            raise RuntimeError('AMI login failed')
        action_id = uuid.uuid4().hex
        send(sock, dict({'Action': action, 'ActionID': action_id}, **(fields or {})))
        events = []
        while True:
            item = frame(stream)
            if item.get('ActionID') != action_id:
                continue
            if item.get('Response') == 'Error':
                if (listing and action == 'PJSIPShowContacts'
                        and item.get('Message', '').strip().lower() == 'no contacts found'):
                    return []
                raise RuntimeError('AMI action rejected: ' + action)
            if not listing:
                return item
            events.append(item)
            if item.get('EventList') == 'Complete':
                return events


def active_accounts():
    items = ami('PJSIPShowContacts', listing=True)
    return {item.get('Endpoint') or item.get('EndpointName') or item.get('AOR') for item in items
            if item.get('Status') in ('Reachable', 'Avail', 'Available')}


def notification_fields(row, active):
    """Resolve a notification route without changing its durable account/id."""
    account = row['account']
    domain = CONFIG.get('domain', 'voip.yourdomain.com')
    if account.endswith('-push'):
        base = account[:-5]
        route = CONFIG.get('notification_routes', {}).get(base) or CONFIG.get('notification_routes', {}).get(account)
    else:
        route = None

    if route:
        destination, target = route['destination'], route['to']
    else:
        if account not in active:
            return None
        destination = 'pjsip:' + account
        target = 'sip:' + account + '@' + domain
    return {
        'Destination': destination,
        'To': target,
        'From': 'sip:' + row['sender'] + '@' + domain,
        'Base64Body': base64.b64encode(row['body'].encode()).decode(),
    }


def notification_parts(body):
    """Keep every UTF-8 character, below AMI's single-line Base64 header limit."""
    if len(body.encode('utf-8')) <= 700:
        return [body]
    parts, current, size = [], [], 0
    for char in body:
        width = len(char.encode('utf-8'))
        if size + width > 640:
            parts.append(''.join(current))
            current, size = [], 0
        current.append(char)
        size += width
    if current:
        parts.append(''.join(current))
    return ['[%d/%d]\n%s' % (i, len(parts), part)
            for i, part in enumerate(parts, 1)]


def pending_notifications(conn, active):
    """Select reachable accounts first; atomically expand only unsent long rows."""
    routes = set(CONFIG.get('notification_routes', {}))
    # Direct accounts must be registered; their offline backlog must not block Push.
    push_accounts = {k if k.endswith('-push') else k + '-push' for k in routes}
    eligible = sorted(set(active) | push_accounts)
    if not eligible:
        return []
    query = ("SELECT * FROM notifications WHERE state='pending' AND account IN (" +
             ','.join('?' for _ in eligible) + ') ORDER BY created LIMIT 100')
    for row in conn.execute(query, eligible).fetchall():
        parts = notification_parts(row['body'])
        if len(parts) == 1:
            continue
        for index, part in enumerate(parts, 1):
            conn.execute('INSERT OR IGNORE INTO notifications VALUES(?,?,?,?,?,?)',
                         (row['id'] + ':part:' + str(index), row['account'],
                          row['sender'], part, 'pending', row['created'] + index * .000001))
        conn.execute("UPDATE notifications SET state='split' WHERE id=? AND state='pending'",
                     (row['id'],))
    return conn.execute(query, eligible).fetchall()


def phone_number(value):
    value = ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
    match = re.search(r'sips?:([+0-9]+)@', value, re.I)
    number = match.group(1) if match else value.strip()
    if not re.fullmatch(r'\+?[0-9]{8,15}', number):
        raise ValueError('Enter a full mobile number')
    return number


def notify(conn, account, sender, body, message_id):
    conn.execute('INSERT OR IGNORE INTO notifications VALUES(?,?,?,?,?,?)',
                 (message_id, account, sender, body, 'pending', time.time()))


def initialize_db():
    with db() as conn:
        conn.executescript('''CREATE TABLE IF NOT EXISTS outgoing(id TEXT PRIMARY KEY,account TEXT,number TEXT,body TEXT,state TEXT,attempt INTEGER,next_try REAL,created REAL,result TEXT);
        CREATE TABLE IF NOT EXISTS notifications(id TEXT PRIMARY KEY,account TEXT,sender TEXT,body TEXT,state TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS outgoing_parts(parent_id TEXT,part_id TEXT PRIMARY KEY,part_index INTEGER,parts INTEGER);
        CREATE INDEX IF NOT EXISTS outgoing_parts_parent ON outgoing_parts(parent_id);
        CREATE TABLE IF NOT EXISTS missed_calls(id TEXT PRIMARY KEY,number TEXT,call_time TEXT,received REAL);''')


def sms_parts(body):
    """Keep native short submissions unchanged; label long text without data loss.

    Each <=320-character submission still uses the handset's native multipart
    SMS support. There is no arbitrary whole-message character ceiling here.
    """
    if len(body) <= 320:
        return [body]
    chunks = [body[i:i+300] for i in range(0, len(body), 300)]
    return ['[%d/%d]\n%s' % (i, len(chunks), part)
            for i, part in enumerate(chunks, 1)]


def save_missed_calls(conn, events):
    """Commit caller history and notification together before gateway ack."""
    saved = []
    for event in events:
        event_id, number, call_time = event['id'], event['number'], event['call_time']
        if not re.fullmatch(r'[0-9a-f]{64}', event_id):
            raise ValueError('Invalid call event ID')
        if not isinstance(number, str) or not re.fullmatch(r'[+0-9]{1,24}|unknown', number):
            raise ValueError('Invalid caller number')
        if not isinstance(call_time, str) or not re.fullmatch(r'[0-9TZ:+-]{8,32}', call_time):
            raise ValueError('Invalid call timestamp')
        inserted = conn.execute('INSERT OR IGNORE INTO missed_calls VALUES(?,?,?,?)',
                                (event_id, number, call_time, time.time())).rowcount
        if inserted:
            body = 'تماس بی‌پاسخ\nشماره: %s\nزمان ثبت‌شده در گوشی: %s' % (number, call_time)
            notify(conn, '2001', 'missed-calls', body, 'call:' + event_id + ':2001')
            if '2001' in CONFIG.get('notification_routes', {}):
                notify(conn, '2001-push', 'missed-calls', body, 'call:' + event_id + ':2001-push')
        saved.append(event_id)
    return saved


def history_request(account, destination, body, request_id):
    """Message CALLS to 601 on the direct account; never submit it to the SIM."""
    match = re.search(r'sips?:([+0-9]+)@', destination, re.I)
    target = match.group(1) if match else destination.strip()
    if target != '601' or body.strip().upper() not in ('CALLS', 'MISSED', 'لیست'):
        return False
    with db() as conn:
        rows = conn.execute('SELECT number,call_time FROM missed_calls ORDER BY received DESC LIMIT 50').fetchall()
        text = 'تماس‌های بی‌پاسخ (حداکثر ۵۰ مورد اخیر):\n' + '\n'.join('%s — %s' % tuple(row) for row in rows)
        if not rows:
            text = 'هنوز تماس بی‌پاسخ تازه‌ای پس از راه‌اندازی گزارش ثبت نشده است.'
        notify(conn, account, 'missed-calls', text, 'history:' + request_id)
    return True


def enqueue_sms(request_id, account, number, body):
    """Commit once per server-generated request ID, including concurrent replays."""
    if not re.fullmatch(r'[0-9a-f-]{36}', request_id) or str(uuid.UUID(request_id)) != request_id:
        raise ValueError('Invalid SMS request ID')
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        existing = conn.execute('SELECT account,number,body FROM outgoing WHERE id=?',
                                (request_id,)).fetchone()
        if existing:
            if tuple(existing) != (account, number, body):
                raise ValueError('SMS request ID conflicts with an existing request')
            return False
        recent = conn.execute('SELECT COUNT(*) FROM outgoing WHERE account=? AND created>? AND id NOT IN (SELECT part_id FROM outgoing_parts)',
                              (account, time.time() - 60)).fetchone()[0]
        if recent >= 10:
            raise ValueError('Too many SMS requests; wait one minute')
        parts = sms_parts(body)
        created = time.time()
        conn.execute('INSERT INTO outgoing VALUES(?,?,?,?,?,?,?,?,?)',
                     (request_id, account, number, body, 'pending' if len(parts) == 1 else 'split', 0, 0, created, ''))
        if len(parts) > 1:
            for index, part in enumerate(parts, 1):
                part_id = str(uuid.uuid5(uuid.UUID(request_id), 'sms-part:' + str(index)))
                conn.execute('INSERT INTO outgoing VALUES(?,?,?,?,?,?,?,?,?)',
                             (part_id, account, number, part, 'pending', 0, 0, created + index*.000001, ''))
                conn.execute('INSERT INTO outgoing_parts VALUES(?,?,?,?)', (request_id, part_id, index, len(parts)))
        text = ('SMS queued for the SIM.' if len(parts) == 1 else
                'Long text queued as %d submissions; carrier multipart SMS charges apply.' % len(parts))
        notify(conn, account, number, text, 'queued:' + request_id)
    return True


class Intake(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(8)
        fields = {}
        total = 0
        try:
            while True:
                line = self.rfile.readline(16000)
                total += len(line)
                if not line or total > 40000:
                    return
                if line in (b'\n', b'\r\n'):
                    break
                key, _, value = line.decode('utf-8', 'replace').strip('\r\n').partition(': ')
                fields[key] = value
            account = fields.get('agi_arg_1')
            if account not in ACCOUNTS:
                return
            request_id = fields.get('agi_arg_4', '')
            try:
                destination = base64.b64decode(fields['agi_arg_2'], validate=True).decode('utf-8')
                body = base64.b64decode(fields['agi_arg_3'], validate=True).decode('utf-8')
                if not body or '\x00' in body:
                    raise ValueError('SMS must contain nonempty text without NUL')
                if body.lstrip().startswith('<?xml'):
                    return  # IMDN notification, not an SMS submission
                if history_request(account, destination, body, request_id):
                    fresh = False
                else:
                    number = phone_number(destination)
                    fresh = enqueue_sms(request_id, account, number, body)
                event = 'SMS_REQUEST_QUEUED' if fresh else 'SMS_DUPLICATE_IGNORED'
                print(event + ' account=' + account + ' id=' + request_id, flush=True)
            except (ValueError, KeyError, UnicodeError) as error:
                with db() as conn:
                    notify(conn, account, 'sms-service', 'SMS not sent: ' + str(error), 'error:' + request_id)
            self.wfile.write(b'SET VARIABLE SMS_QUEUE_ACCEPTED "1"\n')
            self.wfile.flush()
            self.rfile.readline(4096)
        except Exception as error:
            print('SMS_INTAKE_ERROR ' + type(error).__name__, flush=True)


class IntakeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def settle_outgoing(conn, row, status, result):
    conn.execute('UPDATE outgoing SET state=?,result=? WHERE id=?',
                 (status, json.dumps(result), row['id']))
    part = conn.execute('SELECT parent_id,part_index,parts FROM outgoing_parts WHERE part_id=?', (row['id'],)).fetchone()
    if part:
        children = conn.execute('SELECT o.state FROM outgoing o JOIN outgoing_parts p ON p.part_id=o.id WHERE p.parent_id=?', (part['parent_id'],)).fetchall()
        states = [child['state'] for child in children]
        if any(state in ('pending', 'in_progress') for state in states):
            return
        final = 'submitted' if all(state == 'submitted' for state in states) else 'unknown'
        conn.execute('UPDATE outgoing SET state=?,result=? WHERE id=?',
                     (final, json.dumps({'status': final, 'parts': states}), part['parent_id']))
        text = ('Long SMS submitted in %d parts; carrier delivery is not yet confirmed.' % len(states)
                if final == 'submitted' else 'Long SMS partly submitted or uncertain. Check recipient; do not resend the whole message.')
        notify(conn, row['account'], row['number'], text, 'result:' + part['parent_id'])
        return
    text = {'submitted': 'SMS submitted to gateway phone. Carrier delivery is not yet confirmed.',
            'unknown': 'SMS result unknown. Check the recipient before sending again.',
            'not_submitted': 'SMS was not sent: Bluetooth/phone unavailable.'}.get(status, 'SMS failed.')
    notify(conn, row['account'], row['number'], text, 'result:' + row['id'])


def submissions():
    while True:
        try:
            with db() as conn:
                row = conn.execute("SELECT * FROM outgoing WHERE state='pending' AND next_try<=? ORDER BY created LIMIT 1",
                                   (time.time(),)).fetchone()
            if row:
                attempt_id = str(uuid.uuid5(uuid.UUID(row['id']), str(row['attempt'])))
                result = api('/send', {'id': attempt_id, 'number': row['number'], 'body': row['body']})
                status = result['status']
                with db() as conn:
                    if status in ('in_progress',):
                        conn.execute('UPDATE outgoing SET next_try=? WHERE id=?', (time.time() + 20, row['id']))
                    elif status == 'not_submitted' and row['attempt'] < 5:
                        conn.execute('UPDATE outgoing SET attempt=attempt+1,next_try=? WHERE id=?',
                                     (time.time() + min(300, 15 * 2 ** row['attempt']), row['id']))
                    else:
                        settle_outgoing(conn, row, status, result)
                print('SMS_OUTGOING_STATE ' + status, flush=True)
                continue
        except Exception as error:
            print('SMS_OUTGOING_RETRY ' + type(error).__name__, flush=True)
            time.sleep(10)
        time.sleep(2)


def incoming():
    while True:
        try:
            for message in api('/inbox')['messages']:
                sender = message['sender']
                if re.fullmatch(r'\+989[0-9]{9}', sender):
                    sender = '0' + sender[3:]
                if not re.fullmatch(r'[+0-9A-Za-z._-]{1,40}', sender):
                    sender = 'sms-' + hashlib.sha256(sender.encode()).hexdigest()[:12]
                with db() as conn:
                    for account in ACCOUNTS:
                        notify(conn, account, sender, message['body'], 'in:%s:%s' % (message['id'], account))
                        if account in CONFIG.get('notification_routes', {}):
                            notify(conn, account + '-push', sender, message['body'], 'in:%s:%s-push' % (message['id'], account))
                api('/ack', {'id': message['id']})
                print('SMS_INCOMING_SAVED id=' + str(message['id']), flush=True)
        except Exception as error:
            print('SMS_INBOX_RETRY ' + type(error).__name__, flush=True)
        time.sleep(8)


def missed_calls():
    while True:
        try:
            events = api('/calls')['calls']
            with db() as conn:
                saved = save_missed_calls(conn, events)
            for event_id in saved:
                api('/calls/ack', {'id': event_id})
            if saved:
                print('MISSED_CALLS_SAVED count=' + str(len(saved)), flush=True)
        except Exception as error:
            print('MISSED_CALLS_RETRY ' + type(error).__name__, flush=True)
        time.sleep(15)


def delivery():
    while True:
        try:
            active = active_accounts()
            with db() as conn:
                rows = pending_notifications(conn, active)
            for row in rows:
                fields = notification_fields(row, active)
                if fields is None:
                    continue
                response = ami('MessageSend', fields)
                if response.get('Response') == 'Success':
                    with db() as conn:
                        conn.execute("UPDATE notifications SET state='sip_queued' WHERE id=?", (row['id'],))
                    # AMI acknowledges enqueueing, not carrier or user delivery.
                    print('SMS_SIP_HANDOFF account=' + row['account'], flush=True)
        except Exception as error:
            print('SMS_SIP_RETRY ' + type(error).__name__, flush=True)
        time.sleep(5)


if __name__ == '__main__':
    os.umask(0o077)
    initialize_db()
    for worker in (submissions, incoming, missed_calls, delivery):
        threading.Thread(target=worker, daemon=True).start()
    print('SMS_FASTAGI_LISTEN 127.0.0.1:4573', flush=True)
    IntakeServer(('127.0.0.1', 4573), Intake).serve_forever()
