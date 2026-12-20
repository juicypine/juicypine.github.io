"""관리자용 서비스/모델/가상 요금 정책 관리. 모두 PostgreSQL 매개변수 질의 사용."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from db import connect


def clean_name(raw, *, max_length=100):
    value = (raw or "").strip()
    if not 1 <= len(value) <= max_length:
        raise ValueError(f"이름은 1~{max_length}글자로 입력하세요.")
    return value


def parse_price(raw):
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("단가는 올바른 숫자로 입력하세요.") from None
    if not value.is_finite() or value < 0 or value > Decimal("1000000"):
        raise ValueError("단가는 0~1,000,000 사이의 유한한 숫자여야 합니다.")
    # DB NUMERIC(18,8), UI 소수점 8자리. 더 긴 소수는 조용히 반올림하지 않음.
    if value.as_tuple().exponent < -8 and value != value.quantize(Decimal("0.00000001")):
        raise ValueError("단가는 소수점 8자리까지만 입력하세요.")
    return value.quantize(Decimal("0.00000001"))


def get_admin_data():
    with connect() as conn:
        services = conn.execute(
            "SELECT service_id, service_name FROM ai_services ORDER BY service_name"
        ).fetchall()
        models = conn.execute(
            """SELECT m.model_id, m.model_name, m.is_active,
                      s.service_name, s.service_id,
                      p.pricing_id, p.input_per_1m, p.output_per_1m, p.valid_from
               FROM ai_models m
               JOIN ai_services s ON m.service_id = s.service_id
               LEFT JOIN model_pricing p ON p.model_id = m.model_id AND p.valid_to IS NULL
               ORDER BY s.service_name, m.model_name"""
        ).fetchall()
        pricing_history = conn.execute(
            """SELECT p.pricing_id, s.service_name, m.model_name,
                      p.input_per_1m, p.output_per_1m, p.valid_from, p.valid_to
               FROM model_pricing p
               JOIN ai_models m ON m.model_id = p.model_id
               JOIN ai_services s ON s.service_id = m.service_id
               ORDER BY p.valid_from DESC, p.pricing_id DESC
               LIMIT 30"""
        ).fetchall()
    return {"services": services, "models": models, "pricing_history": pricing_history}


def create_service(name):
    name = clean_name(name)
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO ai_services(service_name) VALUES (%s)
                   ON CONFLICT (service_name) DO NOTHING RETURNING service_id""", (name,)
            ).fetchone()
            if row is None:
                raise ValueError("이미 등록된 AI 서비스입니다.")
    return row["service_id"]


def create_model(service_id, name, input_price, output_price):
    service_id = int(service_id)
    if service_id <= 0:
        raise ValueError("서비스를 선택하세요.")
    name = clean_name(name)
    in_price = parse_price(input_price)
    out_price = parse_price(output_price)
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO ai_models(service_id, model_name)
                   SELECT service_id, %s FROM ai_services WHERE service_id = %s
                   ON CONFLICT (service_id, model_name) DO NOTHING
                   RETURNING model_id""", (name, service_id)
            ).fetchone()
            if row is None:
                raise ValueError("존재하지 않는 서비스이거나 중복된 모델명입니다.")
            conn.execute(
                """INSERT INTO model_pricing(model_id, input_per_1m, output_per_1m)
                   VALUES (%s, %s, %s)""", (row["model_id"], in_price, out_price)
            )
    return row["model_id"]


def toggle_model(model_id):
    model_id = int(model_id)
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """UPDATE ai_models SET is_active = NOT is_active
                   WHERE model_id = %s RETURNING is_active""", (model_id,)
            ).fetchone()
            if row is None:
                raise ValueError("존재하지 않는 모델입니다.")
    return row["is_active"]


def change_pricing(model_id, input_price, output_price):
    """모델 행을 잠가 동시 요금 변경을 직렬화. 기존 사용 기록의 정책 ID는 보존."""
    model_id = int(model_id)
    in_price = parse_price(input_price)
    out_price = parse_price(output_price)
    with connect() as conn:
        with conn.transaction():
            model = conn.execute(
                "SELECT model_id FROM ai_models WHERE model_id = %s FOR UPDATE", (model_id,)
            ).fetchone()
            if model is None:
                raise ValueError("존재하지 않는 모델입니다.")
            current = conn.execute(
                """SELECT pricing_id, valid_from, input_per_1m, output_per_1m
                   FROM model_pricing WHERE model_id = %s AND valid_to IS NULL FOR UPDATE""",
                (model_id,)
            ).fetchone()
            if current is not None and (current["input_per_1m"] == in_price and
                                        current["output_per_1m"] == out_price):
                raise ValueError("기존 단가와 동일합니다.")
            # 트랜잭션 시작시각이 아닌 실제 시각 사용; 이력 구간의 겹침 방지.
            changed_at = conn.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]
            if current is not None:
                if changed_at <= current["valid_from"]:
                    changed_at = current["valid_from"] + timedelta(microseconds=1)
                conn.execute(
                    "UPDATE model_pricing SET valid_to = %s WHERE pricing_id = %s",
                    (changed_at, current["pricing_id"]),
                )
            row = conn.execute(
                """INSERT INTO model_pricing(model_id, input_per_1m, output_per_1m, valid_from)
                   VALUES (%s, %s, %s, %s) RETURNING pricing_id""",
                (model_id, in_price, out_price, changed_at),
            ).fetchone()
    return row["pricing_id"]
