#!/usr/bin/env python3
"""One private BlueZ MAP transaction. JSON stdin/stdout; Python 3.6+."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

# Replace XX:XX:XX:XX:XX:XX with your Android phone's Bluetooth MAC address
# (or set the PHONE_BT_MAC environment variable inside the container).
PHONE = os.environ.get('PHONE_BT_MAC', 'XX:XX:XX:XX:XX:XX')


class MapSession:
    def __enter__(self):
        self.directory = tempfile.mkdtemp(prefix='voip-sms-map-')
        self.log = open(self.directory + '/session.log', 'w+')
        self.daemon = subprocess.Popen(['/usr/lib/bluetooth/obexd', '-n'], stdout=self.log, stderr=self.log)
        self.client = subprocess.Popen(['obexctl'], stdin=subprocess.PIPE, stdout=self.log,
                                       stderr=self.log, universal_newlines=True)
        time.sleep(2)
        self.client.stdin.write('connect ' + PHONE + ' map\n')
        self.client.stdin.flush()
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            output = self.readlog()
            match = re.search(r'Session (/org/bluez/obex/client/session\d+)', output)
            if match and 'Connection successful' in output:
                self.session = match.group(1)
                self.call('MessageAccess1.SetFolder', 'telecom')
                self.call('MessageAccess1.SetFolder', 'msg')
                return self
            if 'Failed to connect:' in output:
                raise RuntimeError('MAP connection rejected')
            time.sleep(.2)
        raise RuntimeError('MAP connection timeout; unlock phone and approve message access')

    def readlog(self):
        with open(self.log.name) as source:
            return source.read()

    def call(self, method, *args, **kwargs):
        path = kwargs.get('path', self.session)
        command = ['gdbus', 'call', '--session', '--dest', 'org.bluez.obex',
                   '--object-path', path, '--method', 'org.bluez.obex.' + method] + list(args)
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True, timeout=25)
        if result.returncode:
            raise RuntimeError('MAP method failed: ' + method)
        return result.stdout

    def wait_transfer(self, reply):
        match = re.search(r"objectpath '([^']+/transfer\d+)'", reply)
        if not match:
            raise RuntimeError('No transfer returned')
        pattern = re.escape(match.group(1)) + r' Status: (complete|error)'
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = re.search(pattern, self.readlog())
            if status:
                if status.group(1) == 'complete':
                    return
                raise RuntimeError('MAP transfer failed')
            time.sleep(.2)
        raise RuntimeError('MAP transfer result unknown')

    def send(self, number, text):
        body = text.replace('\r\n', '\n').replace('\r', '\n').replace('END:MSG', '\\END:MSG')
        lines = ['BEGIN:BMSG', 'VERSION:1.0', 'STATUS:UNREAD', 'TYPE:SMS_GSM',
                 'FOLDER:telecom/msg/outbox', 'BEGIN:BENV', 'BEGIN:VCARD', 'VERSION:2.1',
                 'N:', 'TEL:' + number, 'END:VCARD', 'BEGIN:BBODY', 'CHARSET:UTF-8',
                 'LENGTH:' + str(len(body.encode('utf-8')) + 22), 'BEGIN:MSG']
        data = '\r\n'.join(lines) + '\r\n' + body + '\r\nEND:MSG\r\nEND:BBODY\r\nEND:BENV\r\nEND:BMSG\r\n'
        filename = self.directory + '/out.bmsg'
        with open(filename, 'wb') as target:
            target.write(data.encode('utf-8'))
        # From this point a failure is ambiguous; never auto-resend to the SIM.
        try:
            reply = self.call('MessageAccess1.PushMessage', filename, 'outbox',
                              "{'Charset': <'utf8'>, 'Transparent': <false>, 'Retry': <false>}")
            self.wait_transfer(reply)
            return {'status': 'submitted'}
        except Exception:
            return {'status': 'unknown', 'error': 'Phone submission result unknown; check recipient before retrying'}

    def scan(self, known, seed=False):
        results = []
        for offset in range(0, 200, 20):
            listing = self.call('MessageAccess1.ListMessages', 'inbox',
                                "{'MaxCount': <uint16 20>, 'Offset': <uint16 %d>}" % offset)
            handles = list(dict.fromkeys(re.findall(re.escape(self.session) + r'/message[0-9A-Za-z]+', listing)))
            if not handles:
                break
            new_count = 0
            reached_known = False
            for path in handles:
                handle = path.rsplit('/', 1)[-1]
                if handle in known:
                    reached_known = True
                    continue
                new_count += 1
                if seed:
                    results.append({'handle': handle})
                    continue
                filename = self.directory + '/in.bmsg'
                reply = self.call('Message1.Get', filename, 'false', path=path)
                self.wait_transfer(reply)
                with open(filename, encoding='utf-8') as source:
                    raw = source.read().replace('\r\n', '\n')
                if not re.search(r'^TYPE:SMS_(GSM|CDMA)$', raw, re.M):
                    results.append({'handle': handle})
                    continue
                origin = raw.split('BEGIN:BENV', 1)[0]
                sender = re.search(r'^TEL(?:;[^:]*)?:(.+)$', origin, re.M)
                start = raw.find('BEGIN:MSG\n')
                end = raw.rfind('\nEND:MSG')
                if not sender or start < 0 or end < start:
                    raise RuntimeError('Unexpected SMS bMessage framing')
                body = raw[start + len('BEGIN:MSG\n'):end].replace('\\END:MSG', 'END:MSG')
                results.append({'handle': handle, 'sender': sender.group(1).strip(), 'body': body})
            if seed or reached_known or new_count == 0 or len(handles) < 20:
                break
        return {'status': 'ok', 'messages': results}

    def __exit__(self, *_):
        for process in (getattr(self, 'client', None), getattr(self, 'daemon', None)):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if getattr(self, 'log', None):
            self.log.close()
        if getattr(self, 'directory', None):
            shutil.rmtree(self.directory, ignore_errors=True)


def main():
    if not os.environ.get('VOIP_SMS_PRIVATE_BUS'):
        env = dict(os.environ, VOIP_SMS_PRIVATE_BUS='1')
        os.execvpe('dbus-run-session', ['dbus-run-session', '--', sys.executable,
                                      os.path.abspath(__file__)], env)
    os.umask(0o077)
    request = json.load(sys.stdin)
    session = MapSession()
    try:
        with session:
            if request['action'] == 'send':
                number, text = request['number'], request['body']
                if not re.fullmatch(r'\+?[0-9]{8,15}', number) or not 0 < len(text) <= 320 or '\x00' in text:
                    raise ValueError('Invalid SMS number/body')
                result = session.send(number, text)
            else:
                result = session.scan(set(request.get('known', [])), request.get('seed', False))
    except Exception as error:
        session.__exit__()
        result = {'status': 'not_submitted', 'error': str(error)}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
