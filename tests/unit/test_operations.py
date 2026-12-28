import tempfile
import unittest
from pathlib import Path
from van_article_publishing_system.operations.audit import OperationsStore, OperationError

class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'events.sqlite'
        self.store = OperationsStore(self.path)
    def tearDown(self): self.tmp.cleanup()
    def test_persists_history_across_restart(self):
        self.store.record('a1', 'edited', actor_id='editor1')
        self.store.record('a1', 'approved', actor_id='chief')
        self.assertEqual([e['event_type'] for e in OperationsStore(self.path).history('a1')], ['edited','approved'])
    def test_upload_failure_creates_alert(self):
        self.store.record('a1', 'upload_failed', outcome='failure', error_type='timeout', error_message='CMS timeout')
        alerts = self.store.pending_alerts()
        self.assertEqual(len(alerts),1)
        self.store.mark_alert_delivered(alerts[0]['alert_id'])
        self.assertEqual(self.store.pending_alerts(),[])
    def test_sensitive_alert_has_evidence(self):
        with self.assertRaises(OperationError): self.store.record('a1','sensitive_flagged')
        self.store.record('a1','sensitive_flagged',evidence_ref='report:17')
        self.assertEqual(self.store.pending_alerts()[0]['evidence_ref'],'report:17')
    def test_secret_like_message_rejected(self):
        with self.assertRaises(OperationError):
            self.store.record('a1','upload_failed',outcome='failure',error_type='auth',error_message='token=secret')
        self.assertEqual(self.store.history('a1'),[])
    def test_secrets_in_other_forms_are_rejected(self):
        for message in ('Bearer sk-abc123', 'api_key=abc', 'secret: hunter2', 'X-API-Key: abc123',
                        '{"access_token": "abc"}', 'client_secret = abc', 'PASSWORD : abc', '비밀번호: hunter2',
                        'Basic dXNlcjpwYXNz', '인증 실패 sk-abc123def', 'https://user:pass@cms.test/ 연결 실패',
                        'ghp_abcdefghijklmnop1234', 'eyJhbGciOiJI.eyJzdWIiOiIx.c2ln'):
            with self.subTest(message), self.assertRaises(OperationError):
                self.store.record('a1','upload_failed',outcome='failure',error_type='auth',error_message=message)
        self.assertEqual(self.store.history('a1'),[])
    def test_ordinary_messages_are_kept(self):
        messages = ('인증 토큰이 만료되었습니다.', '비밀번호: 확인 필요', '토큰: 만료됨', 'API 키가 설정되지 않았습니다.',
                    'CMS 응답 시간 초과 (30초)', '오류 코드: 401, 다시 로그인하세요.', 'Bearer 인증에 실패했습니다.',
                    'Bearer authentication failed', 'Secret 설정이 없습니다.', 'task-12345 처리 실패', 'SK-hynix 보도자료 전송 실패',
                    'https://cms.test/articles/1 연결 실패', 'Draft handoff failed')
        for message in messages:
            self.store.record('a1','upload_failed',outcome='failure',error_type='auth',error_message=message)
        self.assertEqual([e['error_message'] for e in self.store.history('a1')], list(messages))
    def test_invalid_event_rejected(self):
        with self.assertRaises(OperationError): self.store.record('a1','anything')
    def test_article_separation(self):
        self.store.record('a1','edited')
        self.store.record('a2','rejected')
        self.assertEqual(len(self.store.history('a1')),1)
if __name__=='__main__': unittest.main()
