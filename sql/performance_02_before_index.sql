-- 인덱스 미적용(비교 기준선) : ai_usage_monitor_perf 전용
BEGIN;
DO $$ BEGIN
    IF current_database() <> 'ai_usage_monitor_perf' THEN
        RAISE EXCEPTION '안전 중단: 성능 테스트 DB가 아닙니다.';
    END IF;
END $$;
DROP INDEX IF EXISTS ix_usage_user_date;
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
-- Execution Time 및 Seq Scan/Bitmap/Index Scan 등 실제 실행 계획 기록.
