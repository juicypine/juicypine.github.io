"""Open AI Service Hub 안전 호출: 예약 -> 외부 API -> 토큰 확정/복구.

중요한 보장과 한계:
* 한도의 '동시 요청 수'는 PostgreSQL 행 잠금 + 미결 예약으로 차단.
* 동일 (user_id, request_id)는 Hub에 딱 한 번만 보내도록 로컬 선예약.
  단, 네트워크 문제로 '실제 Hub가 처리했는지' 확정할 수 없는 경우에는
  UNKNOWN으로 남기며 자동 재호출하지 않음.
* 과금 비용은 응답 후 결정되므로 원천적으로 선보장할 수 없음.
  예측 예약분보다 더 청구되어 예산 초과하면 실제 사용량을 RECEIVED /
  OVER_BUDGET으로 보존하고, 한도를 늘린 뒤 재정산할 수 있음.
* 원본 질문과 답변은 DB에 저장하지 않고 질문의 HMAC-SHA256만 보관.
"""
from decimal import Decimal
from hashlib import sha256
import hmac
import os
from uuid import UUID, uuid4

from openai import OpenAI

from db import connect, ensure_monthly_budget, this_month
from usage_service import calculate_cost, MAX_TOKENS

HUB_SERVICE_NAME = "Open AI Service Hub"
HUB_BASE_URL = "https://open.hasa.re.kr/v1"
MAX_QUESTION_LENGTH = 4000
HUB_MAX_OUTPUT_TOKENS = 512
# 입력 토큰 수는 정확히 API 응답 시점에서만 결정됨. 아래는 보수적인 가정일 뿐.
HUB_INPUT_OVERHEAD = 256
DEFINITE_REJECTION_HTTP = {400, 401, 403, 404, 422, 429}


class HubSetupError(ValueError):
    pass


def model_name():
    value = os.getenv("HUB_MODEL", "qwen3-coder").strip()
    if not value or len(value) > 100:
        raise HubSetupError(".env의 HUB_MODEL을 확인하세요 (1~100자).")
    return value


def _hub_model_and_price(conn):
    row = conn.execute(
        """SELECT m.model_id, p.pricing_id, p.input_per_1m, p.output_per_1m
           FROM ai_models m
           JOIN ai_services s ON s.service_id = m.service_id
           JOIN model_pricing p ON p.model_id = m.model_id
           WHERE s.service_name = %s AND m.model_name = %s AND m.is_active = TRUE
             AND p.valid_from <= NOW() AND (p.valid_to IS NULL OR p.valid_to > NOW())
           ORDER BY p.valid_from DESC LIMIT 1""",
        (HUB_SERVICE_NAME, model_name()),
    ).fetchone()
    if row is None:
        raise HubSetupError("Hub 모델/유효한 요금이 없습니다. python setup_hub_model.py 를 실행하세요.")
    return row


def get_hub_model(conn):
    """기존 호출자 호환을 위한 모델 조회."""
    return _hub_model_and_price(conn)


def estimated_reserved_cost(question, input_per_1m, output_per_1m):
    """출력 512토큰 한도와 입력 바이트 수에 여유치를 더한 추정 예약액.

    실제 사용량의 수학적 상한을 보장하는 계산이 아님. 실제 금액은 API 응답으로 정산.
    """
    estimated_input = min(len(question.encode("utf-8")) + HUB_INPUT_OVERHEAD, MAX_TOKENS)
    return calculate_cost(estimated_input, HUB_MAX_OUTPUT_TOKENS,
                          input_per_1m, output_per_1m)


def _result(status, request_id, *, answer="", tokens=None, cost_usd=None,
            original_status=None, http_status=None):
    response = {"status": status, "request_id": str(request_id), "answer": answer,
                "tokens": tokens, "cost_usd": cost_usd}
    if original_status:
        response["original_status"] = original_status
    if http_status:
        response["http_status"] = http_status
    return response


def _reserve_request(user_id, request_id, question):
    """단일 DB 트랜잭션에서 사용자 예산 잠금 후 예약·중복 검사."""
    # SECRET_KEY로 HMAC 처리하여 질문 본문/단순 SHA 해시의 사전대조 위험을 낮춘다.
    secret = os.getenv("SECRET_KEY")
    if not secret:
        raise HubSetupError(".env의 SECRET_KEY를 설정하세요.")
    digest = hmac.new(secret.encode("utf-8"), question.encode("utf-8"), sha256).hexdigest()
    with connect() as conn:
        with conn.transaction():
            ensure_monthly_budget(conn, user_id)
            budget = conn.execute(
                """SELECT budget_id, spent_amount, budget_limit, calls_used, call_limit,
                          hub_reserved_calls, hub_reserved_cost
                   FROM monthly_budgets
                   WHERE user_id = %s AND budget_month = %s FOR UPDATE""",
                (user_id, this_month()),
            ).fetchone()
            if not budget:
                raise RuntimeError("현재 월의 예산 정보를 찾을 수 없습니다.")
            # 잠금 획득 후 조회: 같은 사용자에서 다른 요청도 순차적으로 예약된다.
            existing = conn.execute(
                """SELECT status, question_sha256
                   FROM hub_api_requests WHERE user_id = %s AND request_id = %s""",
                (user_id, request_id),
            ).fetchone()
            if existing:
                if existing["question_sha256"] != digest:
                    raise ValueError("같은 요청 ID로 다른 질문을 전송할 수 없습니다. 페이지를 새로고침하세요.")
                return _result("REPLAY", request_id, original_status=existing["status"])
            model = _hub_model_and_price(conn)
            reserve = estimated_reserved_cost(question, model["input_per_1m"],
                                              model["output_per_1m"])
            no_calls = (budget["calls_used"] + budget["hub_reserved_calls"]
                        >= budget["call_limit"])
            no_budget = (budget["spent_amount"] + budget["hub_reserved_cost"] + reserve
                         > budget["budget_limit"])
            status = "DENIED" if no_calls or no_budget else "PENDING"
            reason = "월 호출 한도 초과" if no_calls else ("월 추정 비용 한도 초과" if no_budget else None)
            if status == "PENDING":
                conn.execute(
                    """UPDATE monthly_budgets
                       SET hub_reserved_calls = hub_reserved_calls + 1,
                           hub_reserved_cost = hub_reserved_cost + %s
                       WHERE budget_id = %s""",
                    (reserve, budget["budget_id"]),
                )
            conn.execute(
                """INSERT INTO hub_api_requests
                   (user_id, request_id, question_sha256, budget_id, model_id, pricing_id,
                    reserved_cost, input_per_1m, output_per_1m, status, reason)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (user_id, request_id, digest, budget["budget_id"], model["model_id"],
                 model["pricing_id"], reserve, model["input_per_1m"],
                 model["output_per_1m"], status, reason),
            )
    return _result(status, request_id)


def _finish_error(user_id, request_id, *, definite, http_status=None):
    """명백한 HTTP 거부: 예약 해제. 네트워크/서버 오류: UNKNOWN 예약 유지."""
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """SELECT budget_id FROM hub_api_requests
                   WHERE user_id = %s AND request_id = %s""", (user_id, request_id),
            ).fetchone()
            budget = conn.execute("SELECT budget_id FROM monthly_budgets WHERE budget_id = %s FOR UPDATE",
                                  (row["budget_id"],)).fetchone()
            if not budget:
                raise RuntimeError("Hub 예약의 예산 정보가 사라졌습니다.")
            row = conn.execute(
                """SELECT status, reserved_cost FROM hub_api_requests
                   WHERE user_id = %s AND request_id = %s FOR UPDATE""",
                (user_id, request_id),
            ).fetchone()
            if row["status"] != "PENDING":
                return
            if definite:
                conn.execute(
                    """UPDATE monthly_budgets
                       SET hub_reserved_calls = hub_reserved_calls - 1,
                           hub_reserved_cost = hub_reserved_cost - %s
                       WHERE budget_id = %s""", (row["reserved_cost"], budget["budget_id"]),
                )
            conn.execute(
                """UPDATE hub_api_requests
                   SET status = %s, reason = %s, updated_at = NOW()
                   WHERE user_id = %s AND request_id = %s""",
                ("API_REJECTED" if definite else "UNKNOWN",
                 f"HTTP {http_status}" if http_status else "API 결과 불명확",
                 user_id, request_id),
            )


def _store_api_response(user_id, request_id, usage):
    """API 응답 사용량을 먼저 영속화: 정산 실패 시 재호출 없이 재정산 가능."""
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """SELECT status, input_per_1m, output_per_1m
                   FROM hub_api_requests WHERE user_id = %s AND request_id = %s FOR UPDATE""",
                (user_id, request_id),
            ).fetchone()
            if row["status"] != "PENDING":
                return
            input_tokens = getattr(usage, "prompt_tokens", None) if usage is not None else None
            output_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None
            if (not isinstance(input_tokens, int) or not isinstance(output_tokens, int)
                    or input_tokens < 0 or output_tokens < 0
                    or input_tokens + output_tokens == 0
                    or input_tokens > MAX_TOKENS or output_tokens > MAX_TOKENS):
                conn.execute(
                    """UPDATE hub_api_requests
                       SET status = 'MISSING_USAGE', reason = 'API 응답에 유효한 usage 정보가 없음',
                           updated_at = NOW() WHERE user_id = %s AND request_id = %s""",
                    (user_id, request_id),
                )
                return
            actual_cost = calculate_cost(input_tokens, output_tokens,
                                         row["input_per_1m"], row["output_per_1m"])
            conn.execute(
                """UPDATE hub_api_requests
                   SET status = 'RECEIVED', input_tokens = %s, output_tokens = %s,
                       actual_cost = %s, updated_at = NOW()
                   WHERE user_id = %s AND request_id = %s""",
                (input_tokens, output_tokens, actual_cost, user_id, request_id),
            )


def settle_hub_request(user_id, request_id):
    """이미 저장한 실제 사용량만 정산. 외부 API 재호출 없음.

    RECEIVED / OVER_BUDGET -> SUCCESS 또는 OVER_BUDGET.
    후속 재실행 시에도 usage_records / calls_used 중복 증가 없음.
    """
    request_id = UUID(str(request_id))
    with connect() as conn:
        with conn.transaction():
            ref = conn.execute(
                """SELECT budget_id FROM hub_api_requests
                   WHERE user_id = %s AND request_id = %s""", (user_id, request_id),
            ).fetchone()
            if not ref:
                raise ValueError("해당 Hub 요청 ID를 찾지 못했습니다.")
            # 모든 경로에서 예산 행을 먼저 잠궈 데드락 방지
            budget = conn.execute(
                """SELECT budget_id, budget_limit, spent_amount, call_limit, calls_used,
                          hub_reserved_calls, hub_reserved_cost
                   FROM monthly_budgets WHERE budget_id = %s FOR UPDATE""",
                (ref["budget_id"],),
            ).fetchone()
            row = conn.execute(
                """SELECT * FROM hub_api_requests
                   WHERE user_id = %s AND request_id = %s FOR UPDATE""",
                (user_id, request_id),
            ).fetchone()
            if row["status"] == "SUCCESS":
                return _result("REPLAY", request_id, original_status="SUCCESS",
                               cost_usd=str(row["actual_cost"]))
            if row["status"] not in ("RECEIVED", "OVER_BUDGET"):
                return _result(row["status"], request_id)
            price = row["actual_cost"]
            available = budget["budget_limit"] - budget["spent_amount"] - (
                budget["hub_reserved_cost"] - row["reserved_cost"])
            if price > available:
                conn.execute(
                    """UPDATE hub_api_requests
                       SET status='OVER_BUDGET', reason='실제 추정비용이 잔여 예산을 초과함',
                           updated_at=NOW() WHERE user_id=%s AND request_id=%s""",
                    (user_id, request_id),
                )
                return _result("OVER_BUDGET", request_id,
                               tokens={"input": row["input_tokens"], "output": row["output_tokens"],
                                       "total": row["input_tokens"] + row["output_tokens"]},
                               cost_usd=str(price))
            # CALL 예산은 선예약되어 있으므로 여기서는 한도 초과 불가능
            updated = conn.execute(
                """UPDATE monthly_budgets
                   SET hub_reserved_calls = hub_reserved_calls - 1,
                       hub_reserved_cost = hub_reserved_cost - %s,
                       calls_used = calls_used + 1,
                       spent_amount = spent_amount + %s
                   WHERE budget_id = %s
                   RETURNING budget_id, spent_amount, budget_limit, calls_used, call_limit""",
                (row["reserved_cost"], price, row["budget_id"]),
            ).fetchone()
            usage_row = conn.execute(
                """INSERT INTO usage_records
                   (user_id, budget_id, model_id, pricing_id, request_id,
                    input_tokens, output_tokens, cost_usd)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING usage_id""",
                (user_id, row["budget_id"], row["model_id"], row["pricing_id"],
                 request_id, row["input_tokens"], row["output_tokens"], price),
            ).fetchone()
            conn.execute(
                """INSERT INTO request_logs(user_id, request_id, usage_id, request_status)
                   VALUES (%s, %s, %s, 'SUCCESS')""",
                (user_id, request_id, usage_row["usage_id"]),
            )
            conn.execute(
                """UPDATE hub_api_requests
                   SET status='SUCCESS', usage_id=%s, reason=NULL, updated_at=NOW()
                   WHERE user_id=%s AND request_id=%s""",
                (usage_row["usage_id"], user_id, request_id),
            )
            if (updated["budget_limit"] > 0 and updated["spent_amount"] * 100 >= updated["budget_limit"] * 80):
                conn.execute(
                    """INSERT INTO budget_alerts(budget_id, alert_type)
                       VALUES (%s, 'COST_80') ON CONFLICT DO NOTHING""",
                    (row["budget_id"],),
                )
            if (updated["call_limit"] > 0 and updated["calls_used"] * 100 >= updated["call_limit"] * 80):
                conn.execute(
                    """INSERT INTO budget_alerts(budget_id, alert_type)
                       VALUES (%s, 'CALL_80') ON CONFLICT DO NOTHING""",
                    (row["budget_id"],),
                )
            return _result("SUCCESS", request_id,
                           tokens={"input": row["input_tokens"], "output": row["output_tokens"],
                                   "total": row["input_tokens"] + row["output_tokens"]},
                           cost_usd=str(price))


def send_hub_message(user_id, question, client=None, request_id=None):
    """Hub로 최대 1회 호출하며 사용량 예약/저장/정산을 수행."""
    question = (question or "").strip()
    if not question or len(question) > MAX_QUESTION_LENGTH:
        raise ValueError(f"질문은 1~{MAX_QUESTION_LENGTH}자로 입력하세요.")
    if not os.getenv("HUB_API_KEY") and client is None:
        raise HubSetupError(".env에 HUB_API_KEY가 설정되지 않았습니다.")
    request_id = uuid4() if request_id is None else UUID(str(request_id))
    if client is None:
        # 설정/클라이언트 초기화 오류는 DB 예약 생성 이전에 발견한다.
        client = OpenAI(base_url=HUB_BASE_URL, api_key=os.environ["HUB_API_KEY"],
                        timeout=60.0, max_retries=0)
    reserved = _reserve_request(user_id, request_id, question)
    if reserved["status"] != "PENDING":
        return reserved
    try:
        response = client.chat.completions.create(
            model=model_name(),
            messages=[{"role": "user", "content": question}],
            max_tokens=HUB_MAX_OUTPUT_TOKENS,
        )
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        definite = status in DEFINITE_REJECTION_HTTP
        # 실패 상태 저장이 실패하면 PENDING이 남음. 화면에서는 복구 필요로 안내.
        _finish_error(user_id, request_id, definite=definite, http_status=status)
        return _result("API_REJECTED" if definite else "UNKNOWN", request_id,
                       http_status=status)

    answer = ""
    if getattr(response, "choices", None):
        answer = response.choices[0].message.content or ""
    _store_api_response(user_id, request_id, getattr(response, "usage", None))
    result = settle_hub_request(user_id, request_id)
    result["answer"] = answer
    return result
