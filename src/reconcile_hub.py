"""외부 API를 다시 호출하지 않고 Hub 미정산 요청을 점검/재정산.

사용법:
    python reconcile_hub.py --list
    python reconcile_hub.py --apply --user-id 5 --request-id UUID

RECEIVED, OVER_BUDGET만 자동 재정산 가능. UNKNOWN, MISSING_USAGE, PENDING은
실제 Hub 처리 여부/토큰을 자동 확정할 수 없으므로 검토 대상으로만 표시한다.
"""
import argparse
from uuid import UUID

from db import connect
from hub_service import settle_hub_request


def main():
    parser = argparse.ArgumentParser(description="토큰냥이 Hub API 예약 상태 점검 및 재정산")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="미정산 요청 100건 조회")
    mode.add_argument("--apply", action="store_true", help="저장된 사용량으로 1건 재정산")
    parser.add_argument("--user-id", type=int)
    parser.add_argument("--request-id")
    args = parser.parse_args()
    if args.list:
        with connect() as conn:
            rows = conn.execute(
                """SELECT user_id, request_id, status, reserved_cost, actual_cost,
                          input_tokens, output_tokens, created_at, reason
                   FROM hub_api_requests
                   WHERE status IN ('PENDING', 'RECEIVED', 'UNKNOWN',
                                    'MISSING_USAGE', 'OVER_BUDGET')
                   ORDER BY created_at DESC LIMIT 100""",
            ).fetchall()
        if not rows:
            print("[정상] 미정산 Hub 요청이 없습니다.")
        for row in rows:
            print(f"user_id={row['user_id']} request_id={row['request_id']} "
                  f"status={row['status']} reserved=${row['reserved_cost']} "
                  f"actual=${row['actual_cost']} tokens={row['input_tokens']}/{row['output_tokens']} "
                  f"date={row['created_at']} reason={row['reason']}")
        if rows:
            print("\nRECEIVED / OVER_BUDGET: 예산이 충분할 때 --apply로 재정산 가능")
            print("PENDING / UNKNOWN / MISSING_USAGE: 호출 여부·토큰을 검토하기 전 "
                  "예약을 임의 해제하거나 자동 재호출하지 마세요.")
        return
    if args.user_id is None or args.user_id <= 0 or not args.request_id:
        parser.error("--apply에는 --user-id 양의 정수와 --request-id UUID가 필요합니다.")
    UUID(args.request_id)
    result = settle_hub_request(args.user_id, args.request_id)
    print(f"재정산 결과: status={result['status']} request_id={result['request_id']}")
    if result['status'] == 'OVER_BUDGET':
        print("예산 부족: 웹사이트에서 월 예산을 증액한 뒤 다시 실행하세요.")
    elif result['status'] not in ('SUCCESS', 'REPLAY'):
        print("사용량이 아직 확정되지 않아 정산하지 않았습니다. Hub 제공 측 기록을 확인하세요.")


if __name__ == '__main__':
    main()
