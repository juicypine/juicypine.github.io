"""Hub 클라이언트 흐름 단위 테스트 (PostgreSQL / 외부 API 연결 불필요)."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from hub_service import send_hub_message, estimated_reserved_cost


class FakeHub:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise self.fail
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="안녕하세요"))],
            usage=SimpleNamespace(prompt_tokens=15, completion_tokens=23),
        )


class StatusError(Exception):
    def __init__(self, status_code):
        self.status_code = status_code


class HubLogicTests(unittest.TestCase):
    def test_reservation_denied_does_not_call_api(self):
        req = uuid4()
        fake = FakeHub()
        with patch('hub_service._reserve_request', return_value={"status": "DENIED", "request_id": str(req)}):
            result = send_hub_message(1, "질문", client=fake, request_id=req)
        self.assertEqual(result['status'], 'DENIED')
        self.assertEqual(fake.calls, 0)

    def test_replay_does_not_call_api(self):
        req = uuid4()
        fake = FakeHub()
        with patch('hub_service._reserve_request', return_value={"status": "REPLAY", "request_id": str(req),
                                                                  "original_status": "SUCCESS"}):
            result = send_hub_message(1, "질문", client=fake, request_id=req)
        self.assertEqual(result['status'], 'REPLAY')
        self.assertEqual(fake.calls, 0)

    def test_success_stores_usage_before_settlement(self):
        req = uuid4()
        fake = FakeHub()
        events = []
        def record(user_id, request_id, usage):
            events.append(('stored', usage.prompt_tokens, usage.completion_tokens))
        def settle(user_id, request_id):
            events.append(('settled',))
            return {"status": "SUCCESS", "request_id": str(req), "tokens": {"input": 15, "output": 23,
                    "total": 38}, "cost_usd": "0.000000", "answer": ""}
        with patch('hub_service._reserve_request', return_value={"status": "PENDING"}), \
             patch('hub_service._store_api_response', side_effect=record), \
             patch('hub_service.settle_hub_request', side_effect=settle):
            result = send_hub_message(1, "질문", client=fake, request_id=req)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(events, [('stored', 15, 23), ('settled',)])
        self.assertEqual(result['answer'], '안녕하세요')

    def test_http_rejection_refunds(self):
        req = uuid4()
        fake = FakeHub(fail=StatusError(429))
        with patch('hub_service._reserve_request', return_value={"status": "PENDING"}), \
             patch('hub_service._finish_error') as finish:
            result = send_hub_message(1, "질문", client=fake, request_id=req)
        self.assertEqual(result['status'], 'API_REJECTED')
        finish.assert_called_once_with(1, req, definite=True, http_status=429)

    def test_timeout_keeps_reservation(self):
        req = uuid4()
        fake = FakeHub(fail=TimeoutError('test'))
        with patch('hub_service._reserve_request', return_value={"status": "PENDING"}), \
             patch('hub_service._finish_error') as finish:
            result = send_hub_message(1, "질문", client=fake, request_id=req)
        self.assertEqual(result['status'], 'UNKNOWN')
        finish.assert_called_once_with(1, req, definite=False, http_status=None)

    def test_zero_pricing_reservation_is_zero(self):
        self.assertEqual(str(estimated_reserved_cost("질문", 0, 0)), "0.000000")

    def test_invalid_request_id_is_rejected(self):
        with self.assertRaises(ValueError):
            send_hub_message(1, '질문', client=FakeHub(), request_id='invalid-id')


if __name__ == '__main__':
    unittest.main()
