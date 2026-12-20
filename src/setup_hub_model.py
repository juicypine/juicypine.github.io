"""현재 PostgreSQL DB에 Hub 서비스/모델/가상 단가 등록 (한 번만 실행).

기존 8개 테이블을 그대로 쓰며, API 키는 DB에 저장하지 않습니다.
"""
import os
from decimal import Decimal, InvalidOperation

from dotenv import load_dotenv
from db import connect
from hub_service import HUB_SERVICE_NAME, model_name

load_dotenv()


def parse_price(key):
    try:
        price = Decimal(os.getenv(key, "0"))
    except InvalidOperation as exc:
        raise ValueError(f"{key}에 숫자를 입력하세요.") from exc
    if not price.is_finite() or price < 0 or price > 1000000:
        raise ValueError(f"{key}는 0~1,000,000 사이의 양수/0이어야 합니다.")
    return price.quantize(Decimal("0.00000001"))


def setup():
    name = model_name()
    in_price = parse_price("HUB_INPUT_PER_1M")
    out_price = parse_price("HUB_OUTPUT_PER_1M")
    with connect() as conn:
        with conn.transaction():
            service = conn.execute(
                """INSERT INTO ai_services(service_name) VALUES (%s)
                   ON CONFLICT (service_name) DO UPDATE
                   SET service_name = EXCLUDED.service_name
                   RETURNING service_id""", (HUB_SERVICE_NAME,),
            ).fetchone()
            model = conn.execute(
                """INSERT INTO ai_models(service_id, model_name)
                   VALUES (%s, %s)
                   ON CONFLICT (service_id, model_name) DO UPDATE SET is_active = TRUE
                   RETURNING model_id""", (service["service_id"], name),
            ).fetchone()
            # 기존 가격이 있으면 덮어쓰지 않는다. 이후 가격 변경은 관리자 화면에서 실행.
            conn.execute(
                """INSERT INTO model_pricing(model_id, input_per_1m, output_per_1m)
                   SELECT %s, %s, %s
                   WHERE NOT EXISTS (SELECT 1 FROM model_pricing
                                     WHERE model_id = %s AND valid_to IS NULL)""",
                (model["model_id"], in_price, out_price, model["model_id"]),
            )
    print(f"[완료] Hub 모델 DB 등록: {HUB_SERVICE_NAME} / {name} / model_id={model['model_id']}")
    print("[안내] 첫 등록 시 입력·출력 단가는 .env 값으로 설정되며, 기본값은 0 USD입니다.")
    print("       실제 청구 단가가 아니며, 변경은 관리자 요금 관리 화면에서 가능합니다.")


if __name__ == '__main__':
    setup()
