"""Hub 호출 예약/중복/실패 흐름의 DB 통합 검증. 실제 외부 Hub 호출은 하지 않음.

실행 전 `sql/step6_hub_reservations.sql` 적용, `python setup_hub_model.py` 완료.
검증용 사용자는 테스트가 끝나면 삭제 (테스트 중단 시 자동 정리가 안 될 수 있음).
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4
import secrets
import time

from werkzeug.security import generate_password_hash

from db import connect, this_month
from hub_service import send_hub_message
from usage_service import record_usage


class FakeClient:
    def __init__(self, *, usage=(22, 35), error=None, delay=0, on_call=None):
        self.usage = usage
        self.error = error
        self.delay = delay
        self.on_call = on_call
        self._count = 0
        self._lock = Lock()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    @property
    def count(self):
        with self._lock:
            return self._count

    def create(self, **kwargs):
        with self._lock:
            self._count += 1
        if self.on_call:
            self.on_call.set()
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        usage = (None if self.usage is None else
                 SimpleNamespace(prompt_tokens=self.usage[0],
                                 completion_tokens=self.usage[1]))
        return SimpleNamespace(
            usage=usage,
            choices=[SimpleNamespace(message=SimpleNamespace(content="테스트 응답"))],
        )


class DummyHTTPError(Exception):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__("의도적으로 발생시킨 테스트용 HTTP 오류")


created_users = []


def new_user(call_limit=5, budget_limit=10):
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO app_users(email, password_hash)
                   VALUES (%s, %s) RETURNING user_id""",
                (f"hub-safety-{uuid4().hex}@example.invalid",
                 generate_password_hash(secrets.token_urlsafe(32))),
            ).fetchone()
            user_id = row["user_id"]
            conn.execute(
                """INSERT INTO monthly_budgets
                   (user_id, budget_month, budget_limit, call_limit)
                   VALUES (%s, %s, %s, %s)""",
                (user_id, this_month(), budget_limit, call_limit),
            )
    created_users.append(user_id)
    return user_id


def state(user_id):
    with connect() as conn:
        b = conn.execute(
            """SELECT calls_used, hub_reserved_calls, spent_amount, hub_reserved_cost
               FROM monthly_budgets WHERE user_id=%s AND budget_month=%s""",
            (user_id, this_month()),
        ).fetchone()
        n = conn.execute("SELECT COUNT(*) AS n FROM usage_records WHERE user_id=%s",
                         (user_id,)).fetchone()["n"]
    return b, n


def cleanup():
    for user_id in reversed(created_users):
        with connect() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM budget_alerts WHERE budget_id IN "
                             "(SELECT budget_id FROM monthly_budgets WHERE user_id=%s)",
                             (user_id,))
                conn.execute("DELETE FROM request_logs WHERE user_id=%s", (user_id,))
                conn.execute("DELETE FROM hub_api_requests WHERE user_id=%s", (user_id,))
                conn.execute("DELETE FROM usage_records WHERE user_id=%s", (user_id,))
                conn.execute("DELETE FROM monthly_budgets WHERE user_id=%s", (user_id,))
                conn.execute("DELETE FROM app_users WHERE user_id=%s", (user_id,))


def main():
    with connect() as conn:
        cols = conn.execute(
            """SELECT 1 FROM information_schema.columns
               WHERE table_name='monthly_budgets' AND column_name='hub_reserved_calls'""",
        ).fetchone()
        if not cols:
            raise RuntimeError("sql/step6_hub_reservations.sql을 먼저 적용하세요.")
    try:
        u = new_user()
        fake = FakeClient()
        request_id = uuid4()
        a = send_hub_message(u, "테스트 질문 A", client=fake, request_id=request_id)
        b = send_hub_message(u, "테스트 질문 A", client=fake, request_id=request_id)
        budget, count = state(u)
        assert a["status"] == "SUCCESS", a
        assert b["status"] == "REPLAY" and b["original_status"] == "SUCCESS", b
        assert fake.count == 1 and count == 1
        assert budget["calls_used"] == 1 and budget["hub_reserved_calls"] == 0
        assert budget["hub_reserved_cost"] == 0
        print("[PASS] 정상 호출 토큰 기록 + 동일 요청 중복 호출 방지")

        u = new_user(call_limit=1)
        fake = FakeClient(delay=.2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: send_hub_message(u, "경쟁 요청", client=fake, request_id=uuid4()),
                range(2),
            ))
        budget, count = state(u)
        assert sorted(r["status"] for r in results) == ["DENIED", "SUCCESS"], results
        assert fake.count == 1 and count == 1 and budget["calls_used"] == 1
        assert budget["hub_reserved_calls"] == 0
        print("[PASS] 마지막 한도 1회에 동시 요청 2개 → API 호출 1회")

        u = new_user(call_limit=1)
        fake = FakeClient(delay=.1)
        same_req_id = uuid4()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda _: send_hub_message(u, "같은 요청", client=fake, request_id=same_req_id),
                range(2),
            ))
        budget, count = state(u)
        assert sorted(r["status"] for r in results) == ["REPLAY", "SUCCESS"], results
        assert fake.count == 1 and count == 1 and budget["calls_used"] == 1
        print("[PASS] 동일 UUID 동시 재전송 → Hub API 1회 / 사용 기록 1개")

        u = new_user(call_limit=1)
        reached_api = Event()
        fake = FakeClient(delay=.3, on_call=reached_api)
        with connect() as conn:
            model_id = conn.execute("SELECT model_id FROM ai_models ORDER BY model_id LIMIT 1").fetchone()["model_id"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(send_hub_message, u, "Hub 예약 중", fake, uuid4())
            assert reached_api.wait(timeout=10), "Hub 가짜 호출 시작 신호가 오지 않았습니다."
            manual = record_usage(u, model_id, 10, 10)
            final = pending.result(timeout=10)
        budget, count = state(u)
        assert manual["status"] == "DENIED" and final["status"] == "SUCCESS"
        assert count == 1 and budget["calls_used"] == 1
        print("[PASS] Hub 처리 중 모의 사용량 등록 → 예약분 반영하여 차단")

        u = new_user()
        fake = FakeClient(error=DummyHTTPError(429))
        result = send_hub_message(u, "거절 테스트", client=fake, request_id=uuid4())
        budget, count = state(u)
        assert result["status"] == "API_REJECTED" and count == 0
        assert budget["hub_reserved_calls"] == 0 and budget["calls_used"] == 0
        print("[PASS] 명백한 HTTP 거부 → 예약 해제, 이용횟수 무차감")

        u = new_user()
        fake = FakeClient(error=TimeoutError("테스트용 시간초과"))
        result = send_hub_message(u, "불명확 오류 테스트", client=fake, request_id=uuid4())
        budget, count = state(u)
        assert result["status"] == "UNKNOWN" and count == 0
        assert budget["hub_reserved_calls"] == 1 and budget["calls_used"] == 0
        print("[PASS] 타임아웃 → UNKNOWN, 예약 유지 및 임의 재호출 차단")

        u = new_user()
        fake = FakeClient(usage=None)
        result = send_hub_message(u, "토큰 누락 테스트", client=fake, request_id=uuid4())
        budget, count = state(u)
        assert result["status"] == "MISSING_USAGE" and count == 0
        assert budget["hub_reserved_calls"] == 1 and budget["calls_used"] == 0
        print("[PASS] 토큰 누락 → MISSING_USAGE, 예약 유지")

        u = new_user(call_limit=0)
        fake = FakeClient()
        result = send_hub_message(u, "한도 차단 테스트", client=fake, request_id=uuid4())
        assert result["status"] == "DENIED" and fake.count == 0
        print("[PASS] 잔여 호출 0회 → 외부 API 호출 전 차단")
    finally:
        cleanup()
    print("[완료] 외부 API 호출 없이 DB 안전 검증 8개 통과. 검증용 사용자 데이터 정리 완료")


if __name__ == '__main__':
    main()
