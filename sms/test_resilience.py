#!/usr/bin/env python3
"""Isolated SQLite/payload regressions: no phone, network or live queues."""
import importlib.util
import base64
import json
import os
from pathlib import Path
import sqlite3
import socket
import threading
import tempfile
import unittest
import uuid


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = Path(self.tmp.name) / 'config.json'
        cfg.write_text('{}')
        self.old = {key: os.environ.get(key) for key in ('VOIP_SMS_CONFIG', 'VOIP_SMS_GATEWAY_CONFIG')}
        os.environ['VOIP_SMS_CONFIG'] = os.environ['VOIP_SMS_GATEWAY_CONFIG'] = str(cfg)
        self.addCleanup(self.restore_env)
        root = Path(__file__).parent
        self.cloud = load('resilience_cloud', root / 'cloud.py')
        self.gateway = load('resilience_gateway', root / 'gateway.py')
        self.pbap = load('resilience_pbap', root / 'pbap_transport.py')
        self.cloud.DB = str(Path(self.tmp.name) / 'cloud.sqlite3')
        self.gateway.DB = str(Path(self.tmp.name) / 'gateway.sqlite3')
        self.cloud.initialize_db()
        self.gateway.initialize_db()

    def restore_env(self):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_long_sms_is_lossless_bounded_and_replay_safe(self):
        body = 'متن بلند🙂\n' * 150
        request_id = str(uuid.uuid4())
        self.assertTrue(self.cloud.enqueue_sms(request_id, '2001', '09120000000', body))
        self.assertFalse(self.cloud.enqueue_sms(request_id, '2001', '09120000000', body))
        with self.cloud.db() as c:
            parts = c.execute('SELECT o.* FROM outgoing o JOIN outgoing_parts p ON p.part_id=o.id WHERE p.parent_id=? ORDER BY p.part_index', (request_id,)).fetchall()
            self.assertEqual(c.execute('SELECT state FROM outgoing WHERE id=?', (request_id,)).fetchone()[0], 'split')
        self.assertGreater(len(parts), 1)
        self.assertEqual(''.join(row['body'].split('\n', 1)[1] for row in parts), body)
        self.assertTrue(all(len(row['body']) <= 320 for row in parts))
        self.assertEqual(len({row['id'] for row in parts}), len(parts))

    def test_uncertain_part_does_not_resend_and_reports_parent_once(self):
        request_id = str(uuid.uuid4())
        self.cloud.enqueue_sms(request_id, '2001', '09120000000', 'x' * 650)
        with self.cloud.db() as c:
            parts = c.execute('SELECT o.* FROM outgoing o JOIN outgoing_parts p ON p.part_id=o.id WHERE p.parent_id=? ORDER BY p.part_index', (request_id,)).fetchall()
            for index, row in enumerate(parts):
                status = 'unknown' if index == 0 else 'submitted'
                self.cloud.settle_outgoing(c, row, status, {'status': status})
            self.assertEqual(c.execute('SELECT state FROM outgoing WHERE id=?', (request_id,)).fetchone()[0], 'unknown')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM outgoing WHERE state='pending'").fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM notifications WHERE id=?', ('result:' + request_id,)).fetchone()[0], 1)

    def test_parts_do_not_consume_parent_request_rate_limit(self):
        self.cloud.enqueue_sms(str(uuid.uuid4()), '2001', '09120000000', 'x' * 4000)
        self.assertTrue(self.cloud.enqueue_sms(str(uuid.uuid4()), '2001', '09120000000', 'short'))

    def test_pbap_parser_preserves_time_and_deduplicates(self):
        raw = 'BEGIN:VCARD\r\nVERSION:2.1\r\nTEL;TYPE=CELL:+98 912 000 0000\r\nX-IRMC-CALL-DATETIME;MISSED:20261110T040000\r\nEND:VCARD\r\n'
        events, count = self.pbap.parse_missed_vcards(raw + raw)
        self.assertEqual(count, 2)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['number'], '+989120000000')
        self.assertEqual(events[0]['call_time'], '20261110T040000')

    def test_baseline_reconnect_and_ack_are_durable(self):
        old = {'id': 'a'*64, 'number': '09120000000', 'call_time': '20261109T040000'}
        new = {'id': 'b'*64, 'number': '09120000001', 'call_time': '20261110T040000'}
        with self.gateway.db() as c:
            self.assertEqual(self.gateway.store_missed_calls(c, [old]), (0, True))
        self.gateway.initialize_db()
        with self.gateway.db() as c:
            self.assertEqual(self.gateway.store_missed_calls(c, [old, new]), (1, False))
            self.assertEqual(self.gateway.store_missed_calls(c, [old, new]), (0, False))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM missed_calls WHERE ack=0').fetchone()[0], 1)
        with self.cloud.db() as c:
            self.assertEqual(self.cloud.save_missed_calls(c, [new]), ['b'*64])
        with self.cloud.db() as c:
            self.cloud.save_missed_calls(c, [new])
            self.assertEqual(c.execute('SELECT COUNT(*) FROM missed_calls').fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM notifications WHERE id LIKE 'call:%'").fetchone()[0], 1)

    def test_history_command_never_enters_sim_outbox(self):
        self.assertTrue(self.cloud.history_request('2001', 'sip:601@example.invalid', 'CALLS', str(uuid.uuid4())))
        with self.cloud.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM outgoing').fetchone()[0], 0)

    def test_fastagi_accepts_text_over_old_character_ceiling(self):
        body = 'آزمون متن بلند ' * 40
        request_id = str(uuid.uuid4())
        server = self.cloud.IntakeServer(('127.0.0.1', 0), self.cloud.Intake)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with socket.create_connection(server.server_address, timeout=3) as client:
                destination = base64.b64encode(b'sip:09120000000@example.invalid').decode()
                encoded = base64.b64encode(body.encode()).decode()
                client.sendall(('agi_arg_1: 2001\nagi_arg_2: '+destination+'\nagi_arg_3: '+encoded+'\nagi_arg_4: '+request_id+'\n\n').encode())
                self.assertIn(b'SMS_QUEUE_ACCEPTED', client.recv(4096))
                client.sendall(b'200 result=1\n')
            with self.cloud.db() as c:
                row = c.execute('SELECT body,state FROM outgoing WHERE id=?', (request_id,)).fetchone()
                self.assertEqual(tuple(row), (body, 'split'))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
