"""DB 트랜잭션으로 모의 AI 사용 기록과 월별 한도를 원자적으로 관리한다.
본 프로젝트: Hub 미결 요청 예약분도 한도 판단에 포함.
"""
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID, uuid4

from psycopg.errors import UniqueViolation

from db import connect, this_month

USD_PRECISION = Decimal("0.000001")
MAX_TOKENS = 10_000_000


def calculate_cost(input_tokens, output_tokens, input_per_1m, output_per_1m):
    """실제 요금이 아닌 DB에 등록된 가상 단가로 비용 계산."""
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        raise ValueError("토큰 수는 정수여야 합니다.")
    if input_tokens < 0 or output_tokens < 0 or input_tokens + output_tokens == 0:
        raise ValueError("토큰 수는 음수가 아니며 합계는 1 이상이어야 합니다.")
    if input_tokens > MAX_TOKENS or output_tokens > MAX_TOKENS:
        raise ValueError("데모에서는 각 토큰 수가 1천만 개 이하여야 합니다.")

    result = (
        Decimal(input_tokens) * Decimal(input_per_1m)
        + Decimal(output_tokens) * Decimal(output_per_1m)
    ) / Decimal(1_000_000)
    return result.quantize(USD_PRECISION, rounding=ROUND_HALF_UP)


def record_usage(user_id, model_id, input_tokens, output_tokens,
                 request_id=None, simulate_failure=False):
    """
    반환 status: SUCCESS / DENIED / REPLAY
    - 성공: 월별 한도 UPDATE + 사용 기록 INSERT + 성공 로그 INSERT (같은 트랜잭션)
    - 한도 초과: 한도는 변경하지 않고 거부 로그만 저장
    - simulate_failure=True: UPDATE 직후 오류 발생시켜 ROLLBACK을 검증
    """
    if user_id <= 0 or model_id <= 0:
        raise ValueError("올바른 사용자와 모델 ID를 입력하세요.")
    # DB를 변경하기 전에 입력 유효성을 확인한다.
    calculate_cost(input_tokens, output_tokens, 0, 0)
    req_id = UUID(str(request_id)) if request_id else uuid4()

    with connect() as conn:
        try:
            with conn.transaction():
                old = conn.execute(
                    """SELECT request_status FROM request_logs
                       WHERE user_id = %s AND request_id = %s""",
                    (user_id, req_id),
                ).fetchone()
                if old:
                    return {"status": "REPLAY", "original_status": old["request_status"],
                            "request_id": str(req_id)}

                pricing = conn.execute(
                    """SELECT pricing_id, input_per_1m, output_per_1m
                       FROM model_pricing
                       WHERE model_id = %s AND valid_from <= NOW()
                         AND EXISTS (SELECT 1 FROM ai_models m
                                     WHERE m.model_id = %s AND m.is_active = TRUE)
                         AND (valid_to IS NULL OR valid_to > NOW())
                       ORDER BY valid_from DESC LIMIT 1""",
                    (model_id, model_id),
                ).fetchone()
                if not pricing:
                    raise ValueError("이 모델의 유효한 요금 정책이 없습니다.")

                cost = calculate_cost(input_tokens, output_tokens,
                                      pricing["input_per_1m"], pricing["output_per_1m"])

                # UPDATE는 대상 행에 잠금을 획득하며, 대기 중인 경쟁 요청의 WHERE를 다시 평가한다.
                updated = conn.execute(
                    """UPDATE monthly_budgets
                       SET spent_amount = spent_amount + %s,
                           calls_used = calls_used + 1
                       WHERE user_id = %s AND budget_month = %s
                         AND spent_amount + hub_reserved_cost + %s <= budget_limit
                         AND calls_used + hub_reserved_calls < call_limit
                       RETURNING budget_id, spent_amount, calls_used,
                                 budget_limit, call_limit""",
                    (cost, user_id, this_month(), cost),
                ).fetchone()
                if updated is None:
                    conn.execute(
                        """INSERT INTO request_logs(user_id, request_id, request_status, reason)
                           VALUES (%s, %s, 'DENIED', '한도 초과 또는 예산 미설정')""",
                        (user_id, req_id),
                    )
                    return {"status": "DENIED", "request_id": str(req_id)}

                if simulate_failure:
                    raise RuntimeError("검증용 인위적 오류: 트랜잭션 ROLLBACK 확인")

                usage = conn.execute(
                    """INSERT INTO usage_records
                       (user_id, budget_id, model_id, pricing_id, request_id,
                        input_tokens, output_tokens, cost_usd)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                       RETURNING usage_id""",
                    (user_id, updated["budget_id"], model_id, pricing["pricing_id"],
                     req_id, input_tokens, output_tokens, cost),
                ).fetchone()
                conn.execute(
                    """INSERT INTO request_logs
                       (user_id, request_id, usage_id, request_status)
                       VALUES (%s, %s, %s, 'SUCCESS')""",
                    (user_id, req_id, usage["usage_id"]),
                )

                if (updated["budget_limit"] > 0 and
                        updated["spent_amount"] * 100 >= updated["budget_limit"] * 80):
                    conn.execute(
                        """INSERT INTO budget_alerts(budget_id, alert_type)
                           VALUES (%s, 'COST_80') ON CONFLICT DO NOTHING""",
                        (updated["budget_id"],),
                    )
                if (updated["call_limit"] > 0 and
                        updated["calls_used"] * 100 >= updated["call_limit"] * 80):
                    conn.execute(
                        """INSERT INTO budget_alerts(budget_id, alert_type)
                           VALUES (%s, 'CALL_80') ON CONFLICT DO NOTHING""",
                        (updated["budget_id"],),
                    )
                return {"status": "SUCCESS", "request_id": str(req_id),
                        "cost_usd": str(cost), "calls_used": updated["calls_used"]}
        except UniqueViolation:
            # 동일 request_id가 동시에 제출됐다면 실패 쪽의 변경은 모두 롤백됨.
            # 먼저 확정된 요청 결과를 읽어 재처리(이중 과금)하지 않는다.
            old = conn.execute(
                """SELECT request_status FROM request_logs
                   WHERE user_id = %s AND request_id = %s""",
                (user_id, req_id),
            ).fetchone()
            if old:
                return {"status": "REPLAY", "original_status": old["request_status"],
                        "request_id": str(req_id)}
            raise
