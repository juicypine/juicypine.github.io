-- 토큰냥이 본 프로젝트: 기존 데이터 보존, 실제 Hub API 예약/복구 스키마
-- pgAdmin: 기존 ai_usage_monitor DB의 Query Tool에서 1회 실행.
-- 기존 sql/schema.sql / sql/seed.sql 재실행 불필요.
BEGIN;

ALTER TABLE monthly_budgets
  ADD COLUMN IF NOT EXISTS hub_reserved_calls INTEGER NOT NULL DEFAULT 0
    CHECK (hub_reserved_calls >= 0),
  ADD COLUMN IF NOT EXISTS hub_reserved_cost NUMERIC(18,6) NOT NULL DEFAULT 0
    CHECK (hub_reserved_cost >= 0);

-- 실제 확정 사용량 + 미정산 예약분을 합산한 한도를 DB에서도 보호한다.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_budget_hub_reserved_within_limits'
                 AND conrelid = 'public.monthly_budgets'::regclass) THEN
    ALTER TABLE monthly_budgets ADD CONSTRAINT ck_budget_hub_reserved_within_limits
      CHECK (calls_used + hub_reserved_calls <= call_limit
             AND spent_amount + hub_reserved_cost <= budget_limit);
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS hub_api_requests (
  hub_request_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id BIGINT NOT NULL REFERENCES app_users(user_id),
  request_id UUID NOT NULL,
  question_sha256 CHAR(64) NOT NULL,
  budget_id BIGINT NOT NULL,
  model_id BIGINT NOT NULL REFERENCES ai_models(model_id),
  pricing_id BIGINT NOT NULL,
  reserved_cost NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (reserved_cost >= 0),
  input_per_1m NUMERIC(18,8) NOT NULL CHECK (input_per_1m >= 0),
  output_per_1m NUMERIC(18,8) NOT NULL CHECK (output_per_1m >= 0),
  input_tokens INTEGER CHECK (input_tokens >= 0),
  output_tokens INTEGER CHECK (output_tokens >= 0),
  actual_cost NUMERIC(18,6) CHECK (actual_cost >= 0),
  usage_id BIGINT,
  status VARCHAR(20) NOT NULL CHECK
    (status IN ('PENDING', 'RECEIVED', 'SUCCESS', 'DENIED',
                'API_REJECTED', 'UNKNOWN', 'MISSING_USAGE', 'OVER_BUDGET')),
  reason VARCHAR(255),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (user_id, request_id),
  FOREIGN KEY (budget_id, user_id) REFERENCES monthly_budgets(budget_id, user_id),
  FOREIGN KEY (pricing_id, model_id) REFERENCES model_pricing(pricing_id, model_id),
  FOREIGN KEY (usage_id, user_id) REFERENCES usage_records(usage_id, user_id),
  CHECK (
    (status = 'SUCCESS' AND usage_id IS NOT NULL)
    OR (status <> 'SUCCESS' AND usage_id IS NULL)
  )
);

CREATE INDEX IF NOT EXISTS ix_hub_requests_status_created
  ON hub_api_requests(status, created_at);

COMMIT;
