-- 인덱스 적용 후 비교 : ai_usage_monitor_perf 전용
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'ai_usage_monitor_perf' THEN
        RAISE EXCEPTION '안전 중단: 성능 테스트 DB가 아닙니다.';
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS ix_usage_user_date
ON usage_records(user_id, used_at DESC);
COMMIT;

ANALYZE usage_records;
EXPLAIN (ANALYZE, BUFFERS)
SELECT r.usage_id, r.used_at, r.cost_usd, m.model_name, s.service_name
FROM usage_records r
JOIN ai_models m ON m.model_id = r.model_id
JOIN ai_services s ON s.service_id = m.service_id
WHERE r.user_id = (
    SELECT user_id FROM app_users WHERE email = 'perf_user_01@example.invalid'
)
  AND r.used_at >= NOW() - INTERVAL '1 day'
ORDER BY r.used_at DESC, r.usage_id DESC
LIMIT 50;
-- 두 계획의 Scan 방식, Sort 유무, Execution Time, Buffers를 비교.
