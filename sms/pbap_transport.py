#!/usr/bin/env python3
"""Read only the phone's missed-call book over PBAP; no root/ADB on Android.

Run inside the gateway container: python3 pbap_transport.py (private bus starts).
Success JSON status=ok with count; diagnostic status=unavailable/error type.
Call numbers are JSON IPC only, never diagnostic logs. No phone counters reset.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

# Replace XX:XX:XX:XX:XX:XX with your Android phone's Bluetooth MAC address
# (or set the PHONE_BT_MAC environment variable inside the container).
PHONE = os.environ.get('PHONE_BT_MAC', 'XX:XX:XX:XX:XX:XX')


def parse_missed_vcards(raw):
    raw = re.sub(r'\r?\n[ \t]', '', raw).replace('\r\n', '\n')
    events = {}
    cards = re.findall(r'BEGIN:VCARD\n(.*?)\nEND:VCARD', raw, re.I | re.S)
    for card in cards:
        stamp = re.search(r'^X-IRMC-CALL-DATETIME(?:;([^:\n]*))?:([^\n]+)', card, re.I | re.M)
        phone = re.search(r'^TEL(?:;[^:\n]*)?:([^\n]*)', card, re.I | re.M)
        if not stamp or not phone:
            continue
        if stamp.group(1) and 'MISSED' not in stamp.group(1).upper():
            continue
        call_time = stamp.group(2).strip()
        if not re.fullmatch(r'[0-9TZ:+-]{8,32}', call_time):
            continue
        number = ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in phone.group(1))
        number = re.sub(r'[\s()-]', '', number)
        if not re.fullmatch(r'[+0-9]{1,24}', number):
            number = 'unknown'
        event_id = hashlib.sha256((PHONE + '\0' + number + '\0' + call_time).encode()).hexdigest()
        events[event_id] = {'id': event_id, 'number': number, 'call_time': call_time}
    return list(events.values()), len(cards)


def fetch():
    folder = tempfile.mkdtemp(prefix='voip-pbap-')
    log = open(folder + '/session.log', 'w+')
    processes = []
    try:
        processes.append(subprocess.Popen(['/usr/lib/bluetooth/obexd', '-n'], stdout=log, stderr=log))
        client = subprocess.Popen(['obexctl'], stdin=subprocess.PIPE, stdout=log, stderr=log, universal_newlines=True)
        processes.append(client)
        time.sleep(2)
        client.stdin.write('connect ' + PHONE + ' pbap\n')
        client.stdin.flush()
        deadline = time.monotonic() + 30
        session = None
        while time.monotonic() < deadline:
            with open(log.name) as f:
                output = f.read()
            match = re.search(r'Session (/org/bluez/obex/client/session\d+)', output)
            if match and 'Connection successful' in output:
                session = match.group(1)
                break
            if 'Failed to connect:' in output:
                raise RuntimeError('PBAP connection rejected')
            time.sleep(.2)
        if session is None:
            raise RuntimeError('PBAP timeout: unlock phone and approve call history')

        def call(method, *args):
            result = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.bluez.obex',
                                     '--object-path', session, '--method',
                                     'org.bluez.obex.PhonebookAccess1.' + method] + list(args),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    universal_newlines=True, timeout=30)
            if result.returncode:
                raise RuntimeError('PBAP method failed: ' + method)
            return result.stdout

        call('Select', 'int', 'mch')
        target = folder + '/missed.vcf'
        reply = call('PullAll', target, "{'Format': <'vcard21'>, 'Fields': <['TEL', 'X-IRMC-CALL-DATETIME']>, 'MaxCount': <uint16 65535>, 'ResetNewMissedCalls': <false>}")
        transfer = re.search(r"objectpath '([^']+/transfer\d+)'", reply)
        if not transfer:
            raise RuntimeError('PBAP transfer path missing')
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            with open(log.name) as f:
                output = f.read()
            match = re.search(re.escape(transfer.group(1)) + r' Status: (complete|error)', output)
            if match:
                if match.group(1) != 'complete':
                    raise RuntimeError('PBAP transfer failed')
                break
            time.sleep(.2)
        else:
            raise RuntimeError('PBAP transfer timeout')
        with open(target, encoding='utf-8', errors='replace') as f:
            events, count = parse_missed_vcards(f.read())
        if count and not events:
            raise RuntimeError('PBAP missing parseable timestamps: do not seed')
        return {'status': 'ok', 'calls': events, 'cards': count}
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        log.close()
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == '__main__':
    if not os.environ.get('VOIP_PBAP_PRIVATE_BUS'):
        env = dict(os.environ, VOIP_PBAP_PRIVATE_BUS='1')
        os.execvpe('dbus-run-session', ['dbus-run-session', '--', sys.executable, os.path.abspath(__file__)], env)
    os.umask(0o077)
    try:
        result = fetch()
    except Exception as error:
        result = {'status': 'unavailable', 'error': type(error).__name__}
    print(json.dumps(result, ensure_ascii=True))
