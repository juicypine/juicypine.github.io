-- 성능 실습 데이터. 실제 사용 DB에서는 절대 실행하지 마세요.
-- 반드시 ai_usage_monitor_perf 데이터베이스에 연결한 뒤 실행하세요.
-- 먼저 schema.sql, seed.sql을 실행해야 합니다.
BEGIN;

DO $$
BEGIN
    IF current_database() <> 'ai_usage_monitor_perf' THEN
        RAISE EXCEPTION '안전 중단: ai_usage_monitor_perf DB에서만 실행하세요. 현재 DB: %', current_database();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM model_pricing WHERE valid_to IS NULL) THEN
        RAISE EXCEPTION 'seed.sql을 먼저 실행하여 모델 요금 정책을 입력하세요.';
    END IF;
    IF EXISTS (SELECT 1 FROM app_users WHERE email LIKE 'perf_user_%@example.invalid') THEN
        RAISE EXCEPTION '성능 테스트 데이터가 이미 있습니다. 중복 생성을 중지합니다.';
    END IF;
END $$;

-- 가입할 수 없는 테스트 계정 30개, 비밀번호는 무작위 비밀값을 해시한 값.
INSERT INTO app_users(email, password_hash, user_role)
SELECT 'perf_user_' || LPAD(n::text, 2, '0') || '@example.invalid',
       'pbkdf2:sha256:600000$2f913a186f210f77$fc74aa80e7802a0b5bde48ed88e99a6db11d69b0a53cebe989ffd7ebda5441bc',
       'USER'
FROM generate_series(1, 30) n;

-- 이력 생성과 일치하도록 현재 달 예산/호출 한도를 충분히 높게 생성.
INSERT INTO monthly_budgets(user_id, budget_month, budget_limit, call_limit)
SELECT user_id, date_trunc('month', CURRENT_DATE)::date,
       100000::numeric(18,6), 100000
FROM app_users
WHERE email LIKE 'perf_user_%@example.invalid';

-- 사용자별 2,000건, 총 60,000건 사용 기록 생성.
-- 모든 이력은 현재 달 내에서 생성되며, 적용 정책을 FK로 참조.
WITH sample_model AS (
    SELECT p.model_id, p.pricing_id, p.input_per_1m, p.output_per_1m
    FROM model_pricing p
    JOIN ai_models m ON m.model_id = p.model_id
    WHERE p.valid_to IS NULL AND m.is_active
    ORDER BY p.model_id
    LIMIT 1
), inserted AS (
    INSERT INTO usage_records
        (user_id, budget_id, model_id, pricing_id, request_id,
         input_tokens, output_tokens, cost_usd, used_at)
    SELECT u.user_id, b.budget_id, p.model_id, p.pricing_id, gen_random_uuid(),
           600 + g.n % 5000,
           400 + (g.n * 3) % 2000,
           ROUND(((600 + g.n % 5000) * p.input_per_1m
               + (400 + (g.n * 3) % 2000) * p.output_per_1m)
               / 1000000, 6),
           date_trunc('month', NOW())
               + random() * (NOW() - date_trunc('month', NOW()))
    FROM app_users u
    JOIN monthly_budgets b ON b.user_id = u.user_id
       AND b.budget_month = date_trunc('month', CURRENT_DATE)::date
    CROSS JOIN generate_series(1, 2000) g(n)
    CROSS JOIN sample_model p
    WHERE u.email LIKE 'perf_user_%@example.invalid'
    RETURNING usage_id, user_id, request_id
)
INSERT INTO request_logs(user_id, request_id, usage_id, request_status)
SELECT user_id, request_id, usage_id, 'SUCCESS'
FROM inserted;

-- 모의 기록과 월별 누적 값의 일치 유지.
UPDATE monthly_budgets b
SET calls_used = v.cnt,
    spent_amount = v.cost
FROM (
    SELECT r.budget_id, COUNT(*)::integer AS cnt, SUM(r.cost_usd) AS cost
    FROM usage_records r
    JOIN app_users u ON u.user_id = r.user_id
    WHERE u.email LIKE 'perf_user_%@example.invalid'
    GROUP BY r.budget_id
) v
WHERE b.budget_id = v.budget_id;

COMMIT;

ANALYZE usage_records;

SELECT COUNT(*) AS test_usage_count
FROM usage_records r
JOIN app_users u ON u.user_id = r.user_id
WHERE u.email LIKE 'perf_user_%@example.invalid';
-- 기대값: 60000
