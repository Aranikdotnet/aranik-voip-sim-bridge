#!/usr/bin/env python3
"""Offline routing tests: no network, carrier SMS, or live queue mutations."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import io
import sqlite3
from types import SimpleNamespace


class NotificationRouteTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        config = Path(self.folder.name) / 'config.json'
        config.write_text(json.dumps({}), encoding='utf-8')
        self.previous = os.environ.get('VOIP_SMS_CONFIG')
        os.environ['VOIP_SMS_CONFIG'] = str(config)
        spec = importlib.util.spec_from_file_location('notification_cloud', Path(__file__).with_name('cloud.py'))
        self.cloud = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.cloud)
        self.row = {'account': '2001', 'sender': '09120000000', 'body': 'سلام test'}
        self.route = {'destination': 'pjsip:push/sip:recipient@example.invalid;transport=tls',
                      'to': 'sip:recipient@example.invalid'}

    def tearDown(self):
        if self.previous is None:
            os.environ.pop('VOIP_SMS_CONFIG', None)
        else:
            os.environ['VOIP_SMS_CONFIG'] = self.previous
        self.folder.cleanup()

    def test_direct_offline_stays_pending(self):
        self.assertIsNone(self.cloud.notification_fields(self.row, set()))

    def test_direct_online_route_unchanged(self):
        fields = self.cloud.notification_fields(self.row, {'2001'})
        self.assertEqual(fields['Destination'], 'pjsip:2001')
        self.assertEqual(fields['To'], 'sip:2001@voip.yourdomain.com')

    def test_push_route_does_not_require_direct_registration(self):
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        self.row['account'] = '2001-push'
        original = dict(self.row)
        fields = self.cloud.notification_fields(self.row, set())
        self.assertEqual(fields['Destination'], self.route['destination'])
        self.assertEqual(fields['To'], self.route['to'])
        self.assertEqual(fields['From'], 'sip:09120000000@voip.yourdomain.com')
        self.assertEqual(base64.b64decode(fields['Base64Body']).decode(), self.row['body'])
        self.assertEqual(self.row, original)

    def test_online_direct_account_keeps_its_copy_with_push_configured(self):
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        fields = self.cloud.notification_fields(self.row, {'2001'})
        self.assertEqual(fields['Destination'], 'pjsip:2001')
        self.assertEqual(set(fields), {'Destination', 'To', 'From', 'Base64Body'})

    def test_other_account_keeps_its_direct_route(self):
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        self.row['account'] = '2002'
        self.assertIsNone(self.cloud.notification_fields(self.row, set()))
        self.assertEqual(self.cloud.notification_fields(self.row, {'2002'})['Destination'], 'pjsip:2002')

    def ami_error(self, action, message, listing):
        self.cloud.CONFIG['ami_secret'] = 'offline-test-secret'
        frames = ('Asterisk Call Manager/1.0\r\n'
                  'Response: Success\r\n\r\n'
                  'Response: Error\r\nActionID: test-action\r\nMessage: ' + message + '\r\n\r\n')
        fake_socket = mock.MagicMock()
        fake_socket.__enter__.return_value = fake_socket
        fake_socket.makefile.return_value = io.BytesIO(frames.encode())
        with mock.patch.object(self.cloud.socket, 'create_connection', return_value=fake_socket), \
                mock.patch.object(self.cloud.uuid, 'uuid4', return_value=SimpleNamespace(hex='test-action')):
            return self.cloud.ami(action, listing=listing)

    def test_no_registered_contacts_is_empty_listing(self):
        self.assertEqual(self.ami_error('PJSIPShowContacts', 'No Contacts found', True), [])

    def test_permission_failure_is_not_an_empty_listing(self):
        with self.assertRaises(RuntimeError):
            self.ami_error('PJSIPShowContacts', 'Permission denied', True)

    def test_other_action_error_is_not_swallowed(self):
        with self.assertRaises(RuntimeError):
            self.ami_error('MessageSend', 'No Contacts found', False)

    def notification_db(self):
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.execute('CREATE TABLE notifications(id TEXT PRIMARY KEY,account TEXT,sender TEXT,body TEXT,state TEXT,created REAL)')
        self.addCleanup(conn.close)
        return conn

    def test_multiline_unicode_long_message_is_lossless_and_ami_safe(self):
        body = ('سلام دنیا🙂\n' * 180) + 'پایان'
        parts = self.cloud.notification_parts(body)
        self.assertGreater(len(parts), 1)
        self.assertEqual(''.join(part.split('\n', 1)[1] for part in parts), body)
        for part in parts:
            header = b'Base64Body: ' + base64.b64encode(part.encode()) + b'\r\n'
            self.assertLess(len(header), 1000)

    def test_offline_backlog_cannot_starve_push_notification(self):
        conn = self.notification_db()
        conn.executemany('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                         [(str(i), '2002', 'sender', 'offline', 'pending', i) for i in range(150)])
        conn.execute('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                     ('live', '2001-push', 'sender', 'reply', 'pending', 151))
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        with conn:
            rows = self.cloud.pending_notifications(conn, set())
        self.assertEqual([row['id'] for row in rows], ['live'])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM notifications WHERE account='2002' AND state='pending'").fetchone()[0], 150)

    def test_split_restart_keeps_handed_off_part_and_original_body(self):
        conn = self.notification_db()
        body = 'متن🙂\n' * 180
        conn.execute('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                     ('long', '2001-push', 'sender', body, 'pending', 1))
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        with conn:
            rows = self.cloud.pending_notifications(conn, set())
            conn.execute("UPDATE notifications SET state='sip_queued' WHERE id=?", (rows[0]['id'],))
        first_id = rows[0]['id']
        count = conn.execute('SELECT COUNT(*) FROM notifications').fetchone()[0]
        with conn:
            next_rows = self.cloud.pending_notifications(conn, set())
        self.assertNotIn(first_id, [row['id'] for row in next_rows])
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM notifications').fetchone()[0], count)
        self.assertEqual(conn.execute("SELECT body,state FROM notifications WHERE id='long'").fetchone()[:], (body, 'split'))

    def test_offline_2001_backlog_cannot_block_its_push_copy(self):
        conn = self.notification_db()
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        conn.executemany('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                         [(str(i), '2001', 'sender', 'offline', 'pending', i) for i in range(150)])
        conn.execute('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                     ('push', '2001-push', 'sender', 'fresh', 'pending', 151))
        with conn:
            rows = self.cloud.pending_notifications(conn, set())
        self.assertEqual([row['id'] for row in rows], ['push'])
        self.assertIsNotNone(self.cloud.notification_fields(rows[0], set()))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM notifications WHERE account='2001' AND state='pending'").fetchone()[0], 150)
        with conn:
            direct_rows = self.cloud.pending_notifications(conn, {'2001'})
        self.assertEqual(len(direct_rows), 100)
        self.assertTrue(all(self.cloud.notification_fields(row, {'2001'}) for row in direct_rows))

    def test_explicit_push_key_does_not_create_double_suffix(self):
        conn = self.notification_db()
        self.cloud.CONFIG['notification_routes'] = {'2001-push': self.route}
        conn.execute('INSERT INTO notifications VALUES(?,?,?,?,?,?)',
                     ('push', '2001-push', 'sender', 'fresh', 'pending', 1))
        rows = self.cloud.pending_notifications(conn, set())
        self.assertEqual([row['id'] for row in rows], ['push'])
        self.assertEqual(self.cloud.notification_fields(rows[0], set())['Destination'], self.route['destination'])

    def test_inbox_replay_forks_once_and_commits_before_ack(self):
        self.cloud.DB = str(Path(self.folder.name) / 'inbox.sqlite3')
        self.cloud.initialize_db()
        self.cloud.CONFIG['notification_routes'] = {'2001': self.route}
        message = {'id': 'synthetic-event', 'sender': '+989120000000', 'body': 'SYNTHETIC-ONLY'}
        acked = []
        class StopLoop(BaseException):
            pass
        def fake_api(path, payload=None):
            if path == '/inbox':
                return {'messages': [message]}
            self.assertEqual(path, '/ack')
            with self.cloud.db() as conn:
                rows = conn.execute('SELECT account,sender,body FROM notifications ORDER BY account').fetchall()
            self.assertEqual([row['account'] for row in rows], ['2001', '2001-push', '2002'])
            self.assertTrue(all(row['sender'] == '09120000000' and row['body'] == message['body'] for row in rows))
            acked.append(payload['id'])
            return {}
        with mock.patch.object(self.cloud, 'api', side_effect=fake_api), \
                mock.patch.object(self.cloud.time, 'sleep', side_effect=[None, StopLoop()]), \
                mock.patch('builtins.print'):
            with self.assertRaises(StopLoop):
                self.cloud.incoming()
        self.assertEqual(acked, ['synthetic-event', 'synthetic-event'])

    def test_short_message_has_no_extra_parts(self):
        self.assertEqual(self.cloud.notification_parts('SMS-REPLY-1110'), ['SMS-REPLY-1110'])


if __name__ == '__main__':
    unittest.main()
