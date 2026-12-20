"""동시 요청·중복 요청·ROLLBACK 실제 검증 (PostgreSQL 연결 필요)."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from uuid import uuid4
import secrets

from werkzeug.security import generate_password_hash

from db import connect, this_month
from usage_service import record_usage


def new_test_user(call_limit):
    with connect() as conn:
        with conn.transaction():
            user = conn.execute(
                """INSERT INTO app_users(email, password_hash)
                   VALUES (%s, %s) RETURNING user_id""",
                (f"auto-test-{uuid4().hex}@example.test",
                 generate_password_hash(secrets.token_urlsafe(40))),
            ).fetchone()
            conn.execute(
                """INSERT INTO monthly_budgets(user_id, budget_month, budget_limit, call_limit)
                   VALUES (%s, %s, 10.000000, %s)""",
                (user["user_id"], this_month(), call_limit),
            )
            return user["user_id"]


def first_model():
    with connect() as conn:
        result = conn.execute("SELECT model_id FROM ai_models ORDER BY model_id LIMIT 1").fetchone()
        if result is None:
            raise RuntimeError("sql/seed.sql부터 실행하세요.")
        return result["model_id"]


def assert_budget(user_id, calls, successful_records):
    with connect() as conn:
        budget = conn.execute(
            "SELECT calls_used, spent_amount FROM monthly_budgets WHERE user_id = %s",
            (user_id,),
        ).fetchone()
        count = conn.execute(
            "SELECT COUNT(*) AS count FROM usage_records WHERE user_id = %s",
            (user_id,),
        ).fetchone()["count"]
    assert budget["calls_used"] == calls, budget
    assert count == successful_records, count
    return budget


def test_concurrent_last_call(model_id):
    user_id = new_test_user(call_limit=1)
    gate = Barrier(2)

    def run_one():
        gate.wait()
        return record_usage(user_id, model_id, 1000, 500)

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(lambda _: run_one(), range(2)))
    statuses = sorted(item["status"] for item in result)
    assert statuses == ["DENIED", "SUCCESS"], statuses
    budget = assert_budget(user_id, calls=1, successful_records=1)
    print("[PASS] 마지막 1회 동시 요청: 성공 1건 / 거부 1건")
    print("       실제 최종 호출 횟수:", budget["calls_used"])


def test_rollback(model_id):
    user_id = new_test_user(call_limit=5)
    try:
        record_usage(user_id, model_id, 1000, 500, simulate_failure=True)
    except RuntimeError as exc:
        print("       예상된 강제 오류:", exc)
    else:
        raise AssertionError("강제 오류가 발생하지 않았습니다.")
    budget = assert_budget(user_id, calls=0, successful_records=0)
    assert budget["spent_amount"] == Decimal("0")
    with connect() as conn:
        log_count = conn.execute(
            "SELECT COUNT(*) AS n FROM request_logs WHERE user_id = %s", (user_id,)
        ).fetchone()["n"]
    assert log_count == 0
    print("[PASS] ROLLBACK: 사용량·비용·요청 로그 모두 원상 복구")


def test_idempotency(model_id):
    user_id = new_test_user(call_limit=5)
    req = uuid4()
    first = record_usage(user_id, model_id, 1000, 500, request_id=req)
    second = record_usage(user_id, model_id, 1000, 500, request_id=req)
    assert first["status"] == "SUCCESS", first
    assert second["status"] == "REPLAY" and second["original_status"] == "SUCCESS", second
    assert_budget(user_id, calls=1, successful_records=1)
    print("[PASS] 동일 request_id 재전송: 중복 기록 및 중복 차감 없음")


if __name__ == "__main__":
    model_id = first_model()
    test_concurrent_last_call(model_id)
    test_rollback(model_id)
    test_idempotency(model_id)
    print("검증 완료: 위 결과는 현재 연결된 PostgreSQL DB에서 실제 확인한 내용입니다.")
