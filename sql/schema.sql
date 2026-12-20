-- AI Usage Monitor / PostgreSQL 16+ / 1단계 DB 스키마
-- 빈 데이터베이스에서 실행하세요. 기존 데이터를 삭제하지 않습니다.

CREATE TABLE IF NOT EXISTS app_users (
    user_id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email            VARCHAR(255) NOT NULL UNIQUE,
    password_hash    TEXT NOT NULL,
    user_role        VARCHAR(10) NOT NULL DEFAULT 'USER'
                     CHECK (user_role IN ('USER', 'ADMIN')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_services (
    service_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service_name     VARCHAR(100) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS ai_models (
    model_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service_id       BIGINT NOT NULL REFERENCES ai_services(service_id),
    model_name       VARCHAR(100) NOT NULL,
    is_active        BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (service_id, model_name)
);

CREATE TABLE IF NOT EXISTS model_pricing (
    pricing_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_id         BIGINT NOT NULL REFERENCES ai_models(model_id),
    input_per_1m     NUMERIC(18,8) NOT NULL CHECK (input_per_1m >= 0),
    output_per_1m    NUMERIC(18,8) NOT NULL CHECK (output_per_1m >= 0),
    valid_from       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_to         TIMESTAMPTZ,
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    UNIQUE (model_id, valid_from),
    UNIQUE (pricing_id, model_id)
);

-- 모델당 현재 열린 요금 정책은 한 개만 허용
CREATE UNIQUE INDEX IF NOT EXISTS ux_pricing_current
    ON model_pricing(model_id) WHERE valid_to IS NULL;

CREATE TABLE IF NOT EXISTS monthly_budgets (
    budget_id        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES app_users(user_id),
    budget_month     DATE NOT NULL CHECK (EXTRACT(DAY FROM budget_month) = 1),
    budget_limit     NUMERIC(18,6) NOT NULL DEFAULT 5 CHECK (budget_limit >= 0),
    spent_amount     NUMERIC(18,6) NOT NULL DEFAULT 0 CHECK (spent_amount >= 0),
    call_limit       INTEGER NOT NULL DEFAULT 100 CHECK (call_limit >= 0),
    calls_used       INTEGER NOT NULL DEFAULT 0 CHECK (calls_used >= 0),
    CHECK (spent_amount <= budget_limit),
    CHECK (calls_used <= call_limit),
    UNIQUE (user_id, budget_month),
    UNIQUE (budget_id, user_id)
);

CREATE TABLE IF NOT EXISTS usage_records (
    usage_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES app_users(user_id),
    budget_id        BIGINT NOT NULL,
    model_id         BIGINT NOT NULL REFERENCES ai_models(model_id),
    pricing_id       BIGINT NOT NULL,
    request_id       UUID NOT NULL,
    input_tokens     INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens    INTEGER NOT NULL CHECK (output_tokens >= 0),
    cost_usd         NUMERIC(18,6) NOT NULL CHECK (cost_usd >= 0),
    used_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (input_tokens + output_tokens > 0),
    UNIQUE (user_id, request_id),
    UNIQUE (usage_id, user_id),
    FOREIGN KEY (budget_id, user_id) REFERENCES monthly_budgets(budget_id, user_id),
    FOREIGN KEY (pricing_id, model_id) REFERENCES model_pricing(pricing_id, model_id)
);

CREATE TABLE IF NOT EXISTS request_logs (
    log_id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES app_users(user_id),
    request_id       UUID NOT NULL,
    usage_id         BIGINT,
    request_status   VARCHAR(10) NOT NULL CHECK (request_status IN ('SUCCESS', 'DENIED')),
    reason           VARCHAR(100),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, request_id),
    UNIQUE (usage_id),
    CHECK (
        (request_status = 'SUCCESS' AND usage_id IS NOT NULL)
        OR (request_status = 'DENIED' AND usage_id IS NULL)
    ),
    FOREIGN KEY (usage_id, user_id) REFERENCES usage_records(usage_id, user_id)
);

CREATE TABLE IF NOT EXISTS budget_alerts (
    alert_id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    budget_id        BIGINT NOT NULL REFERENCES monthly_budgets(budget_id),
    alert_type       VARCHAR(15) NOT NULL CHECK (alert_type IN ('COST_80', 'CALL_80')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (budget_id, alert_type)
);

CREATE INDEX IF NOT EXISTS ix_usage_user_date
    ON usage_records(user_id, used_at DESC);
CREATE INDEX IF NOT EXISTS ix_usage_model_date
    ON usage_records(model_id, used_at DESC);
CREATE INDEX IF NOT EXISTS ix_logs_user_date
    ON request_logs(user_id, created_at DESC);


-- 본 프로젝트의 실제 AI Hub 연동: 신규 빈 DB에 9개 테이블 완전 생성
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

