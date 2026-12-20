"""AI 사용 기록의 복합 검색과 통계 SQL (로그인 사용자 범위로 제한)."""
from datetime import date, datetime, time, timedelta
from math import ceil
from zoneinfo import ZoneInfo

from db import connect

SEOUL = ZoneInfo("Asia/Seoul")
PAGE_SIZE = 10


def _positive_int(value, *, field):
    if not value:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field}은(는) 양의 정수여야 합니다.") from exc
    if number <= 0:
        raise ValueError(f"{field}은(는) 양의 정수여야 합니다.")
    return number


def parse_history_filters(args):
    """URL 쿼리스트링을 검증하고 SQL 매개변수로 바꿀 수 있는 형태로 정리."""
    values = {
        "from_date": (args.get("from_date") or "").strip(),
        "to_date": (args.get("to_date") or "").strip(),
        "service_id": (args.get("service_id") or "").strip(),
        "model_id": (args.get("model_id") or "").strip(),
    }
    try:
        start = date.fromisoformat(values["from_date"]) if values["from_date"] else None
        end = date.fromisoformat(values["to_date"]) if values["to_date"] else None
    except ValueError as exc:
        raise ValueError("날짜는 YYYY-MM-DD 형식으로 입력하세요.") from exc
    if start and end and start > end:
        raise ValueError("시작일이 종료일보다 늦을 수 없습니다.")
    if end == date.max:
        raise ValueError("종료일은 9999-12-31보다 이전 날짜여야 합니다.")

    service_id = _positive_int(values["service_id"], field="서비스 ID")
    model_id = _positive_int(values["model_id"], field="모델 ID")
    page = _positive_int(args.get("page", "1"), field="페이지") or 1
    if page > 100000:
        raise ValueError("페이지가 너무 큽니다.")
    return values, start, end, service_id, model_id, page


def get_history(user_id, args):
    """사용자의 사용 기록 복합 검색 + 최신순 정렬 + 10건씩 페이지네이션."""
    filters, start, end, service_id, model_id, page = parse_history_filters(args)
    conditions = ["r.user_id = %s"]
    params = [user_id]

    # 한국 시간으로 입력한 날짜를 PostgreSQL의 TIMESTAMPTZ 비교 경계로 변환.
    # used_at 컬럼을 가공하지 않아 (user_id, used_at) 인덱스 사용이 가능하다.
    if start:
        conditions.append("r.used_at >= %s")
        params.append(datetime.combine(start, time.min, tzinfo=SEOUL))
    if end:
        conditions.append("r.used_at < %s")
        params.append(datetime.combine(end + timedelta(days=1), time.min, tzinfo=SEOUL))
    if service_id is not None:
        conditions.append("s.service_id = %s")
        params.append(service_id)
    if model_id is not None:
        conditions.append("m.model_id = %s")
        params.append(model_id)

    joins = """FROM usage_records r
        JOIN ai_models m ON m.model_id = r.model_id
        JOIN ai_services s ON s.service_id = m.service_id"""
    where = " AND ".join(conditions)

    with connect() as conn:
        services = conn.execute(
            "SELECT service_id, service_name FROM ai_services ORDER BY service_name"
        ).fetchall()
        models = conn.execute(
            """SELECT m.model_id, m.service_id, m.model_name, s.service_name
               FROM ai_models m JOIN ai_services s ON s.service_id = m.service_id
               ORDER BY s.service_name, m.model_name"""
        ).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) AS total {joins} WHERE {where}", params
        ).fetchone()["total"]
        page_count = max(1, ceil(total / PAGE_SIZE))
        page = min(page, page_count)
        offset = (page - 1) * PAGE_SIZE
        records = conn.execute(
            f"""SELECT r.usage_id, r.used_at, r.input_tokens, r.output_tokens,
                       r.cost_usd, m.model_name, s.service_name
                {joins} WHERE {where}
                ORDER BY r.used_at DESC, r.usage_id DESC
                LIMIT %s OFFSET %s""",
            [*params, PAGE_SIZE, offset],
        ).fetchall()
    for item in records:
        item["used_at_local"] = item["used_at"].astimezone(SEOUL).strftime("%Y-%m-%d %H:%M")
    return {
        "filters": filters, "services": services, "models": models,
        "records": records, "total": total, "page": page,
        "page_count": page_count, "pages": range(max(1, page - 2), min(page_count, page + 2) + 1),
    }


def get_statistics(user_id):
    """지난 6개월 비용 변화, AI 서비스/모델별 사용량 및 비용 집계."""
    with connect() as conn:
        monthly = conn.execute(
            """SELECT months.month_start::date AS month,
                      COUNT(r.usage_id) AS use_count,
                      COALESCE(SUM(r.input_tokens + r.output_tokens), 0) AS total_tokens,
                      COALESCE(SUM(r.cost_usd), 0) AS total_cost
               FROM generate_series(
                    date_trunc('month', NOW() AT TIME ZONE 'Asia/Seoul') - INTERVAL '5 months',
                    date_trunc('month', NOW() AT TIME ZONE 'Asia/Seoul'),
                    INTERVAL '1 month') AS months(month_start)
               LEFT JOIN usage_records r
                    ON r.user_id = %s
                   AND r.used_at >= (months.month_start AT TIME ZONE 'Asia/Seoul')
                   AND r.used_at < ((months.month_start + INTERVAL '1 month') AT TIME ZONE 'Asia/Seoul')
               GROUP BY months.month_start
               ORDER BY months.month_start""",
            (user_id,),
        ).fetchall()
        services = conn.execute(
            """SELECT s.service_name, COUNT(*) AS use_count,
                      SUM(r.input_tokens) AS input_tokens,
                      SUM(r.output_tokens) AS output_tokens,
                      SUM(r.cost_usd) AS total_cost
               FROM usage_records r
               JOIN ai_models m ON m.model_id = r.model_id
               JOIN ai_services s ON s.service_id = m.service_id
               WHERE r.user_id = %s
               GROUP BY s.service_id, s.service_name
               ORDER BY total_cost DESC, s.service_name""",
            (user_id,),
        ).fetchall()
        models = conn.execute(
            """SELECT s.service_name, m.model_name, COUNT(*) AS use_count,
                      SUM(r.input_tokens + r.output_tokens) AS total_tokens,
                      SUM(r.cost_usd) AS total_cost
               FROM usage_records r
               JOIN ai_models m ON m.model_id = r.model_id
               JOIN ai_services s ON s.service_id = m.service_id
               WHERE r.user_id = %s
               GROUP BY s.service_id, s.service_name, m.model_id, m.model_name
               ORDER BY total_cost DESC, use_count DESC, m.model_name""",
            (user_id,),
        ).fetchall()

    return {
        "monthly": monthly,
        "services": services,
        "models": models,
        "monthly_labels": [row["month"].strftime("%Y-%m") for row in monthly],
        "monthly_costs": [float(row["total_cost"]) for row in monthly],
        "service_labels": [row["service_name"] for row in services],
        "service_costs": [float(row["total_cost"]) for row in services],
    }
