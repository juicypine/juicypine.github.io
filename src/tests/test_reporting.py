"""2단계 검색/통계 로직 단위 테스트. DB 서버 접속 없이 실행.

실행 (프로젝트 폴더에서): python -m unittest discover -s tests -v
"""
import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from reporting import get_history, get_statistics, parse_history_filters


class FakeConnection:
    def __init__(self):
        self.sql_calls = []
        self.params = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.sql_calls.append(sql)
        self.params.append(params)
        self.last_sql = sql
        return self

    def fetchone(self):
        if "COUNT(*) AS total" in self.last_sql:
            return {"total": 12}
        raise AssertionError("Unexpected fetchone")

    def fetchall(self):
        if "SELECT service_id, service_name" in self.last_sql:
            return [{"service_id": 1, "service_name": "OpenAI (Demo)"}]
        if "SELECT m.model_id, m.service_id" in self.last_sql:
            return [{"model_id": 2, "service_id": 1, "model_name": "Model-A", "service_name": "OpenAI (Demo)"}]
        if "SELECT r.usage_id, r.used_at" in self.last_sql:
            return [{"usage_id": 15, "used_at": datetime(2026, 11, 18, 3, 0, tzinfo=ZoneInfo("UTC")),
                     "input_tokens": 300, "output_tokens": 100, "cost_usd": Decimal("0.000100"),
                     "service_name": "OpenAI (Demo)", "model_name": "Model-A"}]
        if "FROM generate_series" in self.last_sql:
            return [{"month": datetime(2026, 11, 1), "use_count": 1, "total_tokens": 400, "total_cost": Decimal("0.0001")}]
        if "GROUP BY s.service_id, s.service_name, m.model_id" in self.last_sql:
            return [{"service_name": "OpenAI (Demo)", "model_name": "Model-A", "use_count": 1,
                     "total_tokens": 400, "total_cost": Decimal("0.0001")} ]
        if "GROUP BY s.service_id, s.service_name" in self.last_sql:
            return [{"service_name": "OpenAI (Demo)", "use_count": 1, "input_tokens": 300,
                     "output_tokens": 100, "total_cost": Decimal("0.0001")}]
        raise AssertionError("Unexpected query: " + self.last_sql)


class ReportingTests(unittest.TestCase):
    def test_invalid_date_range(self):
        with self.assertRaises(ValueError):
            parse_history_filters({"from_date": "2026-11-19", "to_date": "2026-11-18"})

    def test_no_raw_sql_injection(self):
        with self.assertRaises(ValueError):
            parse_history_filters({"model_id": "1 OR 1=1"})

    def test_filters_pagination_and_user_scope(self):
        fake = FakeConnection()
        with patch("reporting.connect", return_value=fake):
            data = get_history(42, {"from_date": "2026-11-17", "to_date": "2026-11-18",
                                    "service_id": "1", "model_id": "2", "page": "2"})
        self.assertEqual(data["total"], 12)
        self.assertEqual(data["page_count"], 2)
        self.assertEqual(data["page"], 2)
        self.assertEqual(data["records"][0]["used_at_local"], "2026-11-18 12:00")
        sql = fake.sql_calls[-1]
        args = fake.params[-1]
        self.assertIn("r.user_id = %s", sql)
        self.assertIn("r.used_at >= %s", sql)
        self.assertIn("r.used_at < %s", sql)
        self.assertIn("s.service_id = %s", sql)
        self.assertIn("m.model_id = %s", sql)
        self.assertEqual(args[0], 42)
        self.assertEqual(args[3:5], [1, 2])
        self.assertEqual(args[-2:], [10, 10])
        self.assertEqual(args[1].hour, 0)
        self.assertEqual(args[2].day, 19)
        self.assertEqual(args[1].utcoffset().total_seconds(), 9*3600)

    def test_chart_data_are_json_ready(self):
        fake = FakeConnection()
        with patch("reporting.connect", return_value=fake):
            data = get_statistics(42)
        self.assertEqual(data["monthly_labels"], ["2026-11"])
        self.assertEqual(data["monthly_costs"], [0.0001])
        self.assertEqual(data["service_labels"], ["OpenAI (Demo)"])
        self.assertEqual(data["models"][0]["model_name"], "Model-A")
        self.assertEqual([p[0] for p in fake.params], [42, 42, 42])


if __name__ == "__main__":
    unittest.main()
