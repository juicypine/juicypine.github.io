# 토큰냥이 6단계 — Open AI Service Hub 예약·동시성·오류 복구

> **기존 5단계 프로젝트의 실제 Hub API 채팅/사용량 수집 기능은 유지합니다.**
> PostgreSQL 데이터는 초기화하지 않습니다. 수업용/로컬 프로토타입이며, 실제 과금 시스템과 동일한 정확성을 보장하지는 않습니다.

## 1. 적용 순서 (Windows / VS Code / PostgreSQL 18.7)

1. **현재 작동 중인 5단계 프로젝트와 DB를 백업**하고 Flask 서버 종료 (`Ctrl+C`).
2. pgAdmin → `Databases` → 기존 **`ai_usage_monitor`** → `Query Tool`.
3. 압축파일의 **`sql/step6_hub_reservations.sql` 전체를 열어서 F5로 실행**합니다.
   - **중요:** 다른 DB `ai_usage_monitor_perf`에서 실행하지 않습니다.
   - 기존 데이터와 계정을 삭제하지 않으며, 재실행해도 동일 테이블을 중복 생성하지 않습니다.
   - 새 테이블 **`hub_api_requests`**(외부 Hub 요청 상태/예약 내역 보존), 기존 `monthly_budgets`의 예약 컬럼 2개가 생성됩니다.
4. ZIP 내부 `ai_usage_monitor_starter`의 코드를 **기존 프로젝트 폴더에 복사해서 덮어씁니다.**
   - 사용자별 비밀번호/개발키가 저장된 기존 `.env` 파일은 **삭제/교체하지 마세요**.
   - 기존 `sql/schema.sql`, `sql/seed.sql`은 재실행하지 마세요.
5. 터미널에서 `python -m pip install -r requirements.txt` (이미 설치되어 있으면 생략 가능).
6. (이미 Hub 모델을 등록한 경우 생략 가능) `python setup_hub_model.py`.
7. **외부 API 호출 없는 DB 통합 테스트:** `python verify_hub_safety.py`.
8. Flask 재실행: `python app.py` → `http://127.0.0.1:5000` → 로그인 → **실제 AI 채팅**.

## 2. 무엇이 달라졌나요?

| 상황 | 5단계 | 6단계 |
|---|---|---|
| 동시에 잔여 1회에 2개 요청 | 두 요청 모두 외부 Hub API에 들어갈 수 있음 | **DB 예약으로 1건만 실제 Hub로 전송** |
| 동일 폼/요청 ID 반복 전송 | 외부 API 재호출 가능 | **요청 UUID와 DB UNIQUE로 서버측 중복 방지** |
| API 성공 및 토큰 반환 | 기존 기록/비용 업데이트 | **미결 예약을 확정 기록으로 정산** |
| API가 확실하게 거부 (400/401/403/404/422/429) | 단순 오류 | **API_REJECTED + 예약 해제** |
| API 타임아웃·네트워크 오류·서버 5xx | 호출 여부 불명확 | **UNKNOWN + 예약 유지, 자동 재호출 방지** |
| API 응답에서 usage 누락 | DB에 기록 누락 | **MISSING_USAGE 상태 보존 + 예약 유지** |
| 실제 비용이 예산 초과 | 사후 기록 거부로 정보 손실 가능 | **OVER_BUDGET에 토큰/비용을 남기고 수동 재정산** |
| 비용·횟수 예산 변경 | 확정분만 검사 | **진행 중인 예약분까지 합산** |
| 모의 사용량 등록 | 독립 실행 | **Hub 예약분을 감안하여 한도 계산** |

### 동작 흐름

```text
사용자가 질문 POST (request_id UUID)
  → DB: 예산 행 잠금, 잔여횟수·잔여예산 검사, PENDING 예약 생성 및 COMMIT
  → Open AI Service Hub API 호출 (최대 1회)
    ├─ 확실한 HTTP 거절: API_REJECTED, 예약 해제
    ├─ 타임아웃·일시적 서버 오류: UNKNOWN, 예약 유지 (수동 조사 필요)
    └─ API 응답 성공:
       ├─ usage 누락: MISSING_USAGE, 예약 유지
       └─ usage 존재: RECEIVED에 실제 토큰/추정비용 저장 → 트랜잭션 정산
          ├─ 예산 충분: SUCCESS (usage_records + request_logs + budget + Hub 상태 원자적 저장)
          └─ 잔여예산 부족: OVER_BUDGET (Hub 사용량 보존, 수동 보정 필요)
```

원본 질문과 생성된 답변은 서버의 DB에 저장하지 않고, 중복 요청 검증에 필요한 질문 인증 해시(HMAC-SHA256)만 보관합니다. API 키는 기존 `.env`에만 있습니다.

### 한도 계산의 주의점

실제 입력 토큰과 비용은 **API를 호출하기 전에는 알 수 없습니다.** 6단계는 질문의 UTF-8 길이 및 최대 출력 토큰(512)을 기준으로 **추정 예약비용**을 계산하며, 응답 후 실제 토큰 사용량으로 정산합니다. 이 계산은 특정 AI 토크나이저에서 **절대적인 비용 상한을 보장하지 않습니다.** 비용이 예약치보다 높을 경우 이미 발생한 외부 API 비용을 DB에서 취소할 수 없으므로 `OVER_BUDGET`이 발생할 수 있습니다. 이때 토큰과 비용은 `hub_api_requests`에 보존됩니다.

지금처럼 Hub 모델의 단가를 0으로 설정했다면 비용은 0달러로 예약/기록되고, **호출 횟수 한도는 그대로 적용**됩니다. 무료 개발키의 실제 제한·잔여 허용량은 제공처의 운영 정책에 따릅니다.

## 3. 테스트 — 실제 API를 호출하지 않음

```powershell
python verify_hub_safety.py
```

테스트는 PostgreSQL에 임시 테스트 사용자를 만들어 아래 8가지 상황을 **가짜 AI 응답으로** 검증한 후 임시 사용자를 삭제합니다.

1. 정상 사용량 기록 및 동일 요청 재전송 방지
2. 마지막 한도 1회를 두 요청이 동시에 경쟁하는 경우 Hub API가 1회만 호출되는지
3. 동일 UUID를 동시에 재전송해도 API가 1회만 호출되는지
4. Hub가 예약 중일 때 모의 기록도 호출 한도를 초과하지 못하게 차단하는지
5. 확실한 HTTP 거부 시 예약이 해제되는지
6. 타임아웃 시 UNKNOWN 상태로 예약이 유지되는지
7. 토큰 사용량 누락 시 MISSING_USAGE 상태를 보존하는지
8. 호출 한도 0회일 때 외부 API를 호출하기 전에 차단하는지

기존 모의 DB 트랜잭션 회귀 테스트도 실행할 수 있습니다:

```powershell
python verify_db.py
python -m unittest discover -s tests -v
```

## 4. 미정산 요청 점검/복구

조회만 수행 (안전):

```powershell
python reconcile_hub.py --list
```

`RECEIVED` 및 `OVER_BUDGET`는 **API를 다시 호출하지 않고** 이미 저장된 토큰으로 정산할 수 있습니다. `OVER_BUDGET`이면 먼저 대시보드에서 월 예산을 충분히 높여야 합니다.

```powershell
python reconcile_hub.py --apply --user-id 5 --request-id 12345678-1234-4123-8123-123456789012
```

`5`와 UUID는 **`--list` 출력에 있는 실제 값으로 교체**합니다. 위 UUID는 설명용입니다.

`PENDING`, `UNKNOWN`, `MISSING_USAGE`는 **API가 실제 처리했는지 또는 실제 토큰이 얼마였는지 자동 확정할 수 없어서** `--apply`로 정산되지 않습니다. 개발자에게 확인 없이 예약을 취소하지 않도록 설계했습니다. 원격 Hub 사용량 대조 및 수동 운영 절차가 필요합니다.

## 5. pgAdmin에서 DB 상태 확인

```sql
-- 예약 분리 집계 / 해당 DB에 적용되었는지 확인
SELECT user_id, budget_month, calls_used, hub_reserved_calls,
       spent_amount, hub_reserved_cost, call_limit, budget_limit
FROM monthly_budgets
ORDER BY budget_id DESC LIMIT 10;

-- 실제 Hub 호출 이력·복구 필요 건
SELECT user_id, request_id, status, input_tokens, output_tokens,
       reserved_cost, actual_cost, reason, created_at
FROM hub_api_requests
ORDER BY hub_request_id DESC LIMIT 20;
```

## 6. 과제 문서/ERD와의 차이

**6단계는 테이블을 추가하므로 9개 테이블**(`hub_api_requests` 포함)입니다. 기존 제출용 MD/ERD/Excel은 8개 테이블로 작성된 4~5단계 기준이므로, 6단계 결과를 과제로 제출하려면 세 문서에서도 테이블 목록 및 업무 흐름을 업데이트해야 합니다.

**제약사항:** 외부 서비스 장애, 재시도, 외부 서비스 청구 정산은 로컬 DB만으로 완벽히 보장할 수 없습니다. 이 코드는 특히 결과가 불명확한 요청을 **자동 재시도하지 않는 보수적 방식**을 택했습니다. 사용자별/운영자별 미정산 내역 확인 및 수동 대사 절차가 필요합니다.
