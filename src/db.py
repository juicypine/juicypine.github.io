"""DB 연결 및 현재 월 계산 유틸리티."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

load_dotenv()
SEOUL = ZoneInfo("Asia/Seoul")


def this_month():
    return datetime.now(SEOUL).date().replace(day=1)


def connect():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(".env에 DATABASE_URL을 설정하세요.")
    # SELECT는 즉시 종료되고, 복합 변경은 with conn.transaction()으로 묶음
    return psycopg.connect(url, autocommit=True, row_factory=dict_row)


def ensure_monthly_budget(conn, user_id):
    """데모 기본 예산: 한 달 5달러, 100회. 설정 후 변경 가능."""
    conn.execute(
        """INSERT INTO monthly_budgets (user_id, budget_month)
           VALUES (%s, %s) ON CONFLICT (user_id, budget_month) DO NOTHING""",
        (user_id, this_month()),
    )
