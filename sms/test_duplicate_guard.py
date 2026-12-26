#!/usr/bin/env python3
"""Isolated regression tests: no network, SIM calls, or real SMS."""
import concurrent.futures
import contextlib
import base64
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import socket
import tempfile
import threading
import unittest
import uuid


class DuplicateGuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.config = Path(self.folder.name) / 'config.json'
        self.config.write_text(json.dumps({}))
        self.old_config = os.environ.get('VOIP_SMS_CONFIG')
        os.environ['VOIP_SMS_CONFIG'] = str(self.config)
        spec = importlib.util.spec_from_file_location('tested_sms_cloud', Path(__file__).with_name('cloud.py'))
        self.cloud = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.cloud)
        self.cloud.DB = str(Path(self.folder.name) / 'queue.sqlite3')
        self.cloud.initialize_db()

    def tearDown(self):
        if self.old_config is None:
            os.environ.pop('VOIP_SMS_CONFIG', None)
        else:
            os.environ['VOIP_SMS_CONFIG'] = self.old_config
        self.folder.cleanup()

    def counts(self):
        with contextlib.closing(sqlite3.connect(self.cloud.DB)) as conn:
            return (conn.execute('SELECT COUNT(*) FROM outgoing').fetchone()[0],
                    conn.execute('SELECT COUNT(*) FROM notifications').fetchone()[0])

    def test_concurrent_replay_commits_once(self):
        request = str(uuid.uuid4())
        def enqueue(_):
            return self.cloud.enqueue_sms(request, '2002', '09120000001', 'test')
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(enqueue, range(24)))
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.counts(), (1, 1))

    def test_replay_after_queue_reopen_is_ignored(self):
        request = str(uuid.uuid4())
        self.assertTrue(self.cloud.enqueue_sms(request, '2002', '09120000001', 'test'))
        self.cloud.initialize_db()
        self.assertFalse(self.cloud.enqueue_sms(request, '2002', '09120000001', 'test'))
        self.assertEqual(self.counts(), (1, 1))

    def test_distinct_requests_can_repeat_same_text(self):
        for _ in range(2):
            self.assertTrue(self.cloud.enqueue_sms(str(uuid.uuid4()), '2002', '09120000001', 'test'))
        self.assertEqual(self.counts(), (2, 2))

    def test_conflicting_replay_cannot_change_recipient(self):
        request = str(uuid.uuid4())
        self.cloud.enqueue_sms(request, '2002', '09120000001', 'test')
        with self.assertRaises(ValueError):
            self.cloud.enqueue_sms(request, '2002', '09120000002', 'test')
        self.assertEqual(self.counts(), (1, 1))

    def test_missing_request_id_cannot_enqueue(self):
        with self.assertRaises(ValueError):
            self.cloud.enqueue_sms('', '2002', '09120000001', 'test')
        self.assertEqual(self.counts(), (0, 0))

    def test_fastagi_replay_reaches_queue_only_once(self):
        request = str(uuid.uuid4())
        to = base64.b64encode(b'pjsip:09120000001@voip.yourdomain.com').decode()
        body = base64.b64encode(b'isolated regression test').decode()
        server = self.cloud.IntakeServer(('127.0.0.1', 0), self.cloud.Intake)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for _ in range(2):
                with socket.create_connection(server.server_address, timeout=3) as client:
                    client.sendall(('agi_arg_1: 2002\nagi_arg_2: ' + to + '\nagi_arg_3: ' + body
                                    + '\nagi_arg_4: ' + request + '\n\n').encode())
                    self.assertIn(b'SMS_QUEUE_ACCEPTED', client.recv(4096))
                    client.sendall(b'200 result=1\n')
            self.assertEqual(self.counts(), (1, 1))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main(verbosity=2)
