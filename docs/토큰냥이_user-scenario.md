# 사용자 시나리오 — AI Usage Monitor (생성형 AI 사용량 및 비용 관리 시스템)

| 항목 | 내용 |
|---|---|
| 팀명 | **토큰냥이** |
| 팀원 (조용준/2022112027) | 토큰냥이 — 1인 개발 |
| 제출일 | 2026-12-20 |
| 문서 버전 | v2.0 — 본 프로젝트의 실제 AI 연동·9개 테이블·학교 PostgreSQL 16 반영 |
| 구현 근거 | 본 프로젝트의 최종 소스: 데이터베이스 스키마, Flask 서버, DB 연결, 사용량 처리, 통계, 관리자 기능, 검증 프로그램 및 성능 측정 SQL |

> 이 문서는 실제 구현된 Flask + PostgreSQL 프로젝트의 소스 코드와 사용자 확인 결과를 기준으로 작성했다. 실제 Open AI Service Hub 개발용 API를 호출하고 토큰을 기록한다. 비용은 모델별 가상 단가에 기반한 추정치이며 실제 청구액이 아니다. 동시성·롤백·중복 UUID 테스트는 모두 PASS로 확인되었고 웹 기능과 인덱스 비교도 정상 동작이 보고되었다. 현재 학교 실습 서버는 **PostgreSQL 16.14**이며, 인덱스의 과거 로컬 성능 실험은 별도 PostgreSQL 18.7 환경에서 수행했다. 인덱스 비교는 실제 조회 결과가 있는 월간 조건으로 재측정했다. 1회 비교에서 실행 시간은 12.254 ms에서 2.034 ms로 감소했으나, 캐시 상태 차이 등을 고려해 반복 측정이 필요하다.

## 1. 프로젝트 개요

생성형 AI 모델을 여러 종류 사용하면 서비스별 토큰 사용량과 비용을 한곳에서 파악하기 어렵다. AI Usage Monitor는 사용자·모델·요금 정책·사용 기록·실제 Hub API 요청 상태를 PostgreSQL 16.14의 9개 테이블로 관리하는 Flask 웹 시스템이다. 실제 Open AI Service Hub 응답의 입력·출력 토큰을 수집하고, 모의 입력 기능도 지원한다. 사용자의 월별 예산 및 호출 횟수 한도를 초과하지 않도록 조건부 `UPDATE`와 트랜잭션을 적용한다. 사용 이력 검색, 서비스·모델별 통계, 관리자 요금 정책 변경과 변경 이력 조회를 제공하며 동시성·롤백·중복 요청과 인덱스 성능을 검증한다.

## 2. 사용자와 접근 범위

| 사용자 | 설명 | 조회·변경 가능 데이터 |
|---|---|---|
| 일반 사용자 (`USER`) | 자신의 AI 사용량과 비용을 관리하는 계정 | 자신의 `monthly_budgets`, `usage_records`, 집계 결과 조회 / 본인 예산 변경 / 사용량 등록; 공통 `ai_services`, `ai_models` 및 현재 단가 조회 |
| 관리자 (`ADMIN`) | 서비스·모델 및 요금 정책 유지 담당 | 일반 사용자 기능 + `ai_services`, `ai_models`, `model_pricing` 등록·상태 변경 및 요금 이력 조회. `/admin` 접근 시 DB의 `app_users.user_role` 재확인 |
| 자동화 검증 프로그램 | 개발자가 별도 테스트 계정으로 실행하는 검증 도구 | 별도 테스트 계정과 `monthly_budgets`, `usage_records`, `request_logs`를 생성·검사 (`verify_db.py`) |

## 3. 사용자 시나리오

### SC-01. 모의 AI 사용량 등록 및 월별 예산 반영 (정상)

- **사용자**: 일반 사용자
- **상황**: AI 모델별 입력·출력 토큰을 수동으로 기록하고 싶을 때
- **목표**: 정확한 비용 산출 및 관련 기록의 원자적 저장
- **관련 요구사항**: REQ-02, REQ-03, REQ-04, REQ-05, REQ-13

**진행 흐름**

1. 사용자가 `/login`에 로그인한 뒤 `/dashboard`에서 모델과 입력·출력 토큰 수를 입력한다.
2. `app.record()`가 `usage_service.record_usage()`를 호출하고 UUID 요청 ID를 생성한다.
3. PostgreSQL의 `request_logs`에서 동일한 `(user_id, request_id)`의 기존 처리 여부를 조회한다.
4. 활성 모델에 해당하는 `model_pricing` 정책을 조회하고 `calculate_cost()`가 사용 비용을 계산한다.
5. `monthly_budgets`에서 `spent_amount + cost <= budget_limit` 및 `calls_used < call_limit` 조건을 만족하는 행을 `UPDATE ... RETURNING`한다. 이 `UPDATE`가 대상 예산 행 잠금을 확보한다.
6. 성공하면 `usage_records`에 모의 사용 기록을 추가하고 `request_logs`에 `SUCCESS` 로그를 생성한다. 80% 경고 기준에 도달한 경우 `budget_alerts`에 알림을 중복 없이 추가한다.
7. 트랜잭션이 `COMMIT`되고 사용자는 대시보드에서 반영된 사용량과 비용을 확인한다.

**실행 예시** (실제 화면에서 수행한 흐름을 기준으로 하되, 입력값은 설명용이다. 비용은 `model_pricing`에 따라 다름)

```text
브라우저: http://127.0.0.1:5000/dashboard
모델: Model-A / 입력 토큰: 1000 / 출력 토큰: 500 / [기록 저장]
화면: '기록 저장 완료! 계산 비용: $...'
검증 SQL: SELECT * FROM usage_records ORDER BY usage_id DESC LIMIT 1;
```

**DB 결과**: `monthly_budgets.calls_used`가 1 증가하고 `spent_amount`는 산출 비용만큼 증가한다. 동일 `request_id`의 `usage_records` 1건과 `request_logs(SUCCESS)` 1건이 생성된다. 적용된 `pricing_id`와 `cost_usd`는 당시 값으로 보존된다.

### SC-02. 잔여 호출 1회에 동시 요청 2건 (예외/경쟁)

- **사용자**: 일반 사용자 요청을 재현하는 자동 테스트
- **상황**: 같은 월별 예산 행의 잔여 호출 가능 횟수가 1회일 때 서로 다른 요청 두 건이 동시에 도착한다.
- **기대 동작**: `SUCCESS` 1건, `DENIED` 1건; 최종 사용 횟수 1회 및 성공한 `usage_records` 1건만 생성
- **관련 요구사항**: REQ-04, REQ-06

**진행 흐름**

1. `verify_db.new_test_user(call_limit=1)`이 별도 검증 계정과 월별 예산을 생성한다.
2. `test_concurrent_last_call()`이 `ThreadPoolExecutor(max_workers=2)`와 `Barrier(2)`로 동시에 `record_usage()`를 실행한다.
3. 두 요청은 같은 `monthly_budgets` 행을 조건부 갱신하려 한다. 먼저 성공한 변경은 트랜잭션에서 확정된다.
4. 이후 경쟁 요청은 호출 한도 조건이 거짓이 되어 `UPDATE ... RETURNING`이 행을 반환하지 않으므로, 예산을 차감하지 않고 `DENIED` 로그만 저장한다.
5. `verify_db.assert_budget()`가 `calls_used=1`, 사용 기록 1건인지 확인한다.

**실행 예시 및 확인 결과**

```powershell
.\.venv\Scripts\python.exe verify_db.py
# 사용자 실행 확인: [PASS] 마지막 1회 동시 요청: 성공 1건 / 거부 1건
#                   실제 최종 호출 횟수: 1
```

**DB 결과**: `monthly_budgets.calls_used = 1`이고 `usage_records`는 1건만 증가한다. 두 요청의 `request_logs`에는 각각 `SUCCESS`, `DENIED` 상태가 1건씩 남는다. 별도의 테스트 사용자를 생성하므로 운영 테스트 계정의 데이터는 변경되지 않는다.

### SC-03. 관리자의 모델 요금 정책 변경 (정상)

- **사용자**: 관리자 (`ADMIN`)
- **상황**: 가상 모델의 토큰 단가를 변경할 때
- **목표**: 현재 단가 교체 및 과거 사용 비용 보존
- **관련 요구사항**: REQ-02, REQ-10, REQ-11

**진행 흐름**

1. 관리자는 `/admin` 페이지를 열며 서버가 `app_users.user_role = 'ADMIN'`인지 DB에서 확인한다.
2. 새 입력·출력 단가를 입력하고 `admin_service.change_pricing()`을 호출한다.
3. PostgreSQL에서 `ai_models`의 대상 행과 현재 `model_pricing` 행을 `FOR UPDATE`로 잠근다.
4. 현재 요금 행의 `valid_to`를 변경 시각으로 지정한 뒤, 새 요금 행을 `INSERT`한다.
5. 트랜잭션이 완료되면 새 요금이 적용되고 과거 `usage_records.pricing_id`는 수정되지 않는다.

**실행 예시**

```text
브라우저: /admin → 해당 모델의 입력/출력 단가 수정
화면: '요금 정책이 변경되었습니다.' (유사한 성공 안내)
확인 SQL: SELECT pricing_id, model_id, input_per_1m, output_per_1m, valid_from, valid_to
         FROM model_pricing WHERE model_id = 1 ORDER BY valid_from;
```

**DB 결과**: 같은 모델의 이전 요금 행은 `valid_to IS NOT NULL`, 새 현행 정책 행은 `valid_to IS NULL`이 된다. `usage_records.cost_usd` 및 기존 `pricing_id`는 유지된다.

### SC-04. 사용량 저장 중 오류 및 같은 요청 ID 재전송 (예외)

- **사용자**: 자동 테스트
- **상황**: 예산 행을 갱신한 직후 인위적으로 예외를 일으키거나, 이미 처리된 UUID를 재전송한다.
- **기대 동작**: 강제 오류는 트랜잭션 전체 롤백; 같은 요청 UUID 재전송은 중복 과금 방지
- **관련 요구사항**: REQ-05, REQ-07

**진행 흐름**

1. `test_rollback()`이 `record_usage(..., simulate_failure=True)`를 호출한다.
2. `monthly_budgets` 조건부 `UPDATE` 직후 예외가 발생하고 트랜잭션 전체가 `ROLLBACK`된다.
3. `assert_budget()`와 로그 COUNT 조회로 호출 수, 사용 비용, 기록 수가 원래 값과 같은지 확인한다.
4. `test_idempotency()`는 같은 `request_id`로 두 번 호출한다. 최초 호출은 `SUCCESS`, 두 번째는 `REPLAY`를 반환한다.

**실행 예시 및 확인 결과**

```powershell
.\.venv\Scripts\python.exe verify_db.py
# 사용자 실행 확인: [PASS] ROLLBACK: 사용량·비용·요청 로그 모두 원상 복구
#                   [PASS] 동일 request_id 재전송: 중복 기록 및 중복 차감 없음
```

**DB 결과**: 롤백 시 `monthly_budgets.calls_used = 0`, `spent_amount = 0`, `usage_records` 및 `request_logs` 0건을 유지한다. 중복 요청 검증에서는 한 번의 성공 사용 기록만 남는다.

### SC-05. 사용 이력 검색·통계 및 성능 분석 (정상)

- **사용자**: 일반 사용자 및 로컬 성능 검증 실행자
- **상황**: AI 사용 기록을 특정 기간/서비스/모델로 필터링하고 비용 추이를 확인할 때
- **목표**: 사용자별 자료만 조회하고 통계 SQL 및 인덱스의 효과를 확인
- **관련 요구사항**: REQ-08, REQ-09, REQ-12

**진행 흐름**

1. `/history`에서 검색 조건을 입력하면 `get_history()`가 `usage_records`, `ai_models`, `ai_services`를 JOIN하여 본인 `user_id`로 제한해 조회한다.
2. 목록은 `ORDER BY used_at DESC, usage_id DESC`로 정렬되며 `LIMIT 10 OFFSET ...`로 페이지를 구분한다.
3. `/statistics`의 `get_statistics()`가 월별·서비스별·모델별 집계를 조회하고 화면의 Chart.js 그래프 및 표로 제공한다.
4. 별도의 `ai_usage_monitor_perf` DB에서 `performance_01_seed.sql`로 60,000건을 생성하고, 인덱스 전후 `EXPLAIN (ANALYZE, BUFFERS)` 결과를 비교한다.

**실행 예시**

```text
브라우저: /history?from_date=2026-11-01&to_date=2026-12-20
브라우저: /statistics
pgAdmin: sql/performance_02_before_index.sql → sql/performance_03_after_index.sql
```

**DB 결과**: 조회 작업은 사용 기록을 변경하지 않는다. 성능 테스트 DB에서만 `ix_usage_user_date` 인덱스를 삭제·재생성하며, 실행 계획과 시간은 직접 측정한 값으로 기록한다.

## 4. UML 다이어그램

### 4.1 유스케이스 다이어그램 (PlantUML)

아래 코드는 PlantUML에서 유스케이스 다이어그램으로 렌더링할 수 있다.

```plantuml
@startuml
left to right direction
skinparam packageStyle rectangle
actor "일반 사용자" as User
actor "관리자" as Admin
actor "자동 검증 실행자" as Tester
Admin --|> User
rectangle "AI Usage Monitor" {
  usecase "회원가입 및 로그인" as UC1
  usecase "모의 AI 사용량 등록" as UC2
  usecase "월별 예산·호출 한도 설정" as UC3
  usecase "사용 기록 복합 검색" as UC4
  usecase "비용·토큰 통계 확인" as UC5
  usecase "AI 서비스·모델 관리" as UC6
  usecase "모델 요금 정책 변경" as UC7
  usecase "동시성·롤백 검증" as UC8
  usecase "인덱스 성능 측정" as UC9
}
User --> UC1
User --> UC2
User --> UC3
User --> UC4
User --> UC5
Admin --> UC6
Admin --> UC7
Tester --> UC8
Tester --> UC9
@enduml
```

### 4.2 시퀀스 다이어그램 — SC-01 / SC-02 (Mermaid)

```mermaid
sequenceDiagram
    autonumber
    actor U as 사용자(또는 동시 요청)
    participant W as Flask app.record()
    participant S as usage_service.record_usage()
    participant D as PostgreSQL
    U->>W: 모델 ID, 입력/출력 토큰 제출
    W->>S: record_usage(user_id, model_id, tokens)
    S->>D: BEGIN / 요청 UUID 중복 조회
    D-->>S: 기존 요청 없음
    S->>D: 현행 model_pricing SELECT
    D-->>S: 적용 단가
    Note over S: Decimal 기반 비용 계산
    S->>D: UPDATE monthly_budgets\nSET spent_amount+=cost, calls_used+=1\nWHERE 잔여 예산 및 호출 수 조건\nRETURNING ...
    Note over D: 해당 예산 행 UPDATE 동안 잠금 / 경쟁 요청 조건 재평가
    alt 갱신 성공
        D-->>S: budget_id와 갱신 수치
        S->>D: INSERT usage_records
        S->>D: INSERT request_logs(SUCCESS)
        opt 80% 경고 기준 도달
            S->>D: INSERT budget_alerts ON CONFLICT DO NOTHING
        end
        S->>D: COMMIT
        S-->>W: SUCCESS, cost_usd
        W-->>U: 저장 성공 안내
    else 갱신 실패(한도 초과)
        D-->>S: 반환 행 없음
        S->>D: INSERT request_logs(DENIED)
        S->>D: COMMIT
        S-->>W: DENIED
        W-->>U: 한도 초과 안내
    end
```

### 4.3 시퀀스 다이어그램 — SC-04 (Mermaid)

```mermaid
sequenceDiagram
    autonumber
    participant T as verify_db.test_rollback()
    participant S as usage_service.record_usage()
    participant D as PostgreSQL
    T->>S: simulate_failure=True
    S->>D: BEGIN / 요금 조회 / 예산 조건부 UPDATE
    D-->>S: 갱신 성공
    Note over S: 인위적 RuntimeError 발생
    S--xD: ROLLBACK (트랜잭션 컨텍스트)
    S-->>T: 예외 전달
    T->>D: 예산·사용기록·요청로그 SELECT
    D-->>T: calls_used=0, spent_amount=0, 기록 0건
    Note over T: 전체 변경이 취소되었는지 검증
```

## 5. 시스템 구조

### 5.1 구성 요소

```text
[일반 사용자/관리자 브라우저]
        | HTTP + 폼 입력
        v
[Flask app.py: 세션·권한·CSRF·라우팅]
        |--- [usage_service.py: 요금 계산, 사용기록 트랜잭션]
        |--- [reporting.py: 복합 검색·통계]
        |--- [admin_service.py: 서비스·모델·요금 관리]
        |--- [verify_db.py: DB 검증 스크립트]
        v
[db.py: psycopg3 / 환경변수 DATABASE_URL]
        | SQL (매개변수 %s)
        v
[PostgreSQL 16.14: 학교 본인 DB]
        |-- public: 9개 테이블 (본 프로젝트의 최종 구성, 아래 참조)
        +-- 분리된 성능 테스트 DB: ai_usage_monitor_perf
```

| 구성 요소 | 역할 | 사용 기술 |
|---|---|---|
| 사용자 화면 | 로그인·모의 사용 등록·검색·그래프·관리 | HTML/CSS/JavaScript, Chart.js |
| 웹 서버 | 라우팅, 쿠키 세션, 권한 확인 및 CSRF 보호 | Python, Flask (`app.py`) |
| 업무 로직 | 비용 계산 및 원자적 사용량 처리 | Python `Decimal`, `usage_service.py` |
| 통계/관리 | JOIN/집계 및 관리자용 요금 정책 관리 | `reporting.py`, `admin_service.py` |
| DB 연결 | PostgreSQL 연결, 월별 기간 계산 | psycopg 3, `db.py` |
| 데이터 저장 | 관계, 제약조건, 트랜잭션과 인덱스 | PostgreSQL 16.14 (학교 배포 DB) |
| 검증 | 동시 호출, ROLLBACK, UUID 중복·성능 | `verify_db.py`, `sql/performance_*.sql` |

### 5.2 테이블 구성 — `토큰냥이_erd.pdf`와 동일한 이름

| 테이블 | 설명 | 기본키 | 외래키 | 주요 제약조건 |
|---|---|---|---|---|
| `app_users` | 사용자 및 권한 | `user_id` | — | `email UNIQUE NOT NULL`, `user_role IN ('USER','ADMIN')` |
| `ai_services` | AI 제공 서비스 | `service_id` | — | `service_name UNIQUE NOT NULL` |
| `ai_models` | 서비스별 AI 모델 | `model_id` | `service_id → ai_services` | `UNIQUE(service_id,model_name)`, `is_active NOT NULL` |
| `model_pricing` | 모델별 버전 단가 | `pricing_id` | `model_id → ai_models` | 단가 ≥ 0, `valid_to > valid_from`, 현행 요금은 모델당 1건(부분 UNIQUE) |
| `monthly_budgets` | 사용자별 월별 예산/횟수 및 Hub 예약 | `budget_id` | `user_id → app_users` | `UNIQUE(user_id,budget_month)`, 확정+예약 지출·호출 수 한도 초과 금지 |
| `usage_records` | 모델·요금 정책별 사용 이력 | `usage_id` | `user_id → app_users`; `(budget_id,user_id) → monthly_budgets`; `model_id → ai_models`; `(pricing_id,model_id) → model_pricing` | 양수 토큰 총합, `UNIQUE(user_id,request_id)` |
| `request_logs` | 성공/거부 요청 로그 | `log_id` | `user_id → app_users`; `(usage_id,user_id) → usage_records` | 성공 시 `usage_id` 필수/거부 시 NULL, `UNIQUE(user_id,request_id)` |
| `budget_alerts` | 비용·호출 80% 경고 | `alert_id` | `budget_id → monthly_budgets` | `UNIQUE(budget_id,alert_type)`, 알림은 `COST_80` / `CALL_80` |
| `hub_api_requests` | 실제 외부 AI API 예약·수신·정산·예외 상태 | `hub_request_id` | `(budget_id,user_id) → monthly_budgets`, `model_id`, `(pricing_id,model_id)`, `(usage_id,user_id)` 합성 FK | `UNIQUE(user_id,request_id)`, 상태 CHECK, SUCCESS 시 usage_id 필수 |

**정규화 수준 및 예외**: 사용자·서비스·모델·요금 정책·사용 기록 등의 주요 엔터티는 중복 및 갱신 이상을 줄이도록 분리했다. 예를 들어 서비스명은 `ai_services`, 모델명과 소속 서비스는 `ai_models`, 기간별 단가는 `model_pricing`에 저장하며, 사용 기록에는 이들의 식별자를 FK로 참조한다. 이 구조는 주요 업무 데이터를 3NF에 맞춰 설계하려는 근거가 된다. 다만 `monthly_budgets.spent_amount`, `calls_used`는 `usage_records`에서 도출할 수 있는 누적값을 의도적으로 저장한 것이므로 완전히 정규화된 구조라고 주장하지 않는다. 이는 한도 검사를 원자적으로 수행하기 위한 캐시이며, 트랜잭션과 CHECK 제약조건으로 불일치를 억제한다. `usage_records.cost_usd`도 요금 변경 후 과거 계산 비용을 유지하기 위한 확정 금액이다.

### 5.3 트랜잭션·동시성 처리

| 작업 | 관련 질의 ID(명세서) | 격리 수준·잠금 | 목적 |
|---|---|---|---|
| 모의 사용량 등록 | `QRY-12`~`QRY-20` | PostgreSQL 기본 `READ COMMITTED`; 예산 행 조건부 UPDATE 시 행 잠금 | 지출액/호출 수 갱신 + 사용 기록/요청 로그 일괄 저장, 한도 초과 방지 |
| 강제 오류 롤백 | `QRY-14`~`QRY-17` | `with conn.transaction()` 중 예외 발생 시 ROLLBACK | 절반만 반영된 데이터 제거 |
| 중복 요청 재전송 | `QRY-12`, `QRY-20` 및 `(user_id,request_id)` UNIQUE | 중복 로그 조회 + UNIQUE 충돌 처리 | 같은 요청 중복 과금 방지 |
| 관리자 요금 변경 | `QRY-33`~`QRY-37` | `SELECT ... FOR UPDATE`로 모델·현행 요금 행 잠금 | 요금 변경 경쟁 시 이전 정책 종료와 신규 정책 생성 일괄 처리 |

> 최종 Hub 예약/정산은 추가 QRY-46~49를 참조합니다. 실제 QRY 번호는 함께 제출한 `토큰냥이_spec.xlsx`의 Query 시트에서 확인한다. DB 연결은 `autocommit=True`지만, 복합 수정은 명시적 `with conn.transaction()` 블록 안에서 수행한다.

### 5.4 인덱스

| 인덱스 | 테이블(컬럼) | 관련 질의 ID | 이유 |
|---|---|---|---|
| `ux_pricing_current` | `model_pricing(model_id)` WHERE `valid_to IS NULL` | `QRY-07`, `QRY-13`, `QRY-27`, `QRY-34` | 모델별 현행 요금 정책이 최대 한 건임을 UNIQUE로 보장 |
| `ix_usage_user_date` | `usage_records(user_id, used_at DESC)` | `QRY-08`, `QRY-22`, `QRY-23`, `QRY-44`, `QRY-45` | 사용자별 최신·기간 검색 및 인덱스 전후 성능 비교 대상 |
| `ix_usage_model_date` | `usage_records(model_id, used_at DESC)` | `QRY-26` (모델 집계 조회에 활용 가능) | 모델별 기록 조회 지원; 실제 인덱스 채택은 실행 계획에 따라 결정 |
| `ix_logs_user_date` | `request_logs(user_id, created_at DESC)` | 현재 `Query` 시트에 전용 목록 조회 질의 없음 | 사용자별 최근 요청 로그를 확장 조회할 경우를 대비한 인덱스 |

**성능 검증 방식**: 실제 사용 DB가 아닌 `ai_usage_monitor_perf`에서 `performance_01_seed.sql`로 60,000건 생성 → `performance_02_before_index.sql`에서 `ix_usage_user_date` 제거 후 `EXPLAIN (ANALYZE, BUFFERS)` → `performance_03_after_index.sql`에서 동일 인덱스를 재생성하고 같은 질의 실행. 실행 시간·스캔 방식은 환경별 값이 달라 실제 측정값을 기록한다. 처음에는 최근 1일 조건에서 반환 행이 모두 0건이었으며, 이후 두 질의의 기간 조건을 동일하게 당월 시작일 이후로 변경하여 실제 데이터가 반환되는 환경에서 재측정했다. 재측정에서는 50건이 반환되었다.

### 5.5 실행 환경과 초기화 절차

- 운영 환경: Windows, VS Code, Python 가상환경 (`.venv`), Flask, PostgreSQL, pgAdmin 4
- PostgreSQL 버전: **16.14** (학교 실습 서버). 이전 성능 측정용 로컬 PostgreSQL은 18.7이었다. 최종 `schema.sql`은 PostgreSQL 16 이상을 지원한다.
- 학교 배포 DB: 각 학생의 본인 DB (PostgreSQL 16.14), 성능 측정은 별도의 로컬 `ai_usage_monitor_perf` DB에서 수행
- DB 연결: `.env`에 `DATABASE_URL`, `SECRET_KEY` 지정. `.env`는 제출 소스/공개 저장소에서 제외.
- 새 빈 개인 DB 초기 생성: `sql/schema.sql`(최종 9개 테이블 포함) → `sql/seed.sql` 순서로 실행. 기존 데이터가 있는 학교 DB에서는 재초기화하지 않는다.
- 패키지 설치: `./.venv/Scripts/python.exe -m pip install -r requirements.txt` (Windows PowerShell에서는 ` .\.venv\Scripts\python.exe -m pip install -r requirements.txt`)
- 실행: ` .\.venv\Scripts\python.exe app.py` → 브라우저 `http://127.0.0.1:5000`
- 동시성/롤백 검증: ` .\.venv\Scripts\python.exe verify_db.py`
- 성능 검증: **별도** `ai_usage_monitor_perf` DB에서 `schema.sql` → `seed.sql` → `performance_01_seed.sql` → `performance_02_before_index.sql` → `performance_03_after_index.sql` → `performance_04_verify.sql`

## 6. 검증 현황 및 결과

아래 내용은 **개발자가 로컬에서 실행하여 정상 동작을 확인했다고 보고한 사항**을 기록한 것이다. 실행 시간, 행 수의 세부 출력값처럼 제공되지 않은 데이터는 추정하지 않는다. 관련 테스트 ID는 함께 제출하는 `토큰냥이_spec.xlsx`의 `Test` 시트와 대응한다.

| 검증 항목 | 관련 테스트/시나리오 | 실제 확인 내용 | 상태 |
|---|---|---|---|
| 회원가입·로그인 | `TEST-01`, `SC-01` | 가입 후 로그인해 대시보드 접근 성공 | 정상 동작 확인 |
| 모의 AI 사용량 등록 | `TEST-03`, `SC-01` | 웹에서 입력한 기록이 DB의 `usage_records`에 저장되는 동작 확인 | 정상 동작 확인 |
| 마지막 1회 동시 요청 | `TEST-05`, `SC-02` | `verify_db.py`에서 `SUCCESS` 1건, `DENIED` 1건, 최종 `calls_used=1` 검증 | PASS |
| 강제 오류 ROLLBACK | `TEST-06`, `SC-04` | 사용량·누적 비용·요청 로그가 전체 취소되는 것을 `verify_db.py`에서 검증 | PASS |
| 동일 UUID 재전송 | `TEST-07`, `SC-04` | 첫 요청 `SUCCESS`, 재요청 `REPLAY`, 추가 차감/추가 기록 없음 | PASS |
| 복합 검색 및 페이지 구분 | `TEST-10`, `SC-05` | 날짜·서비스·모델 검색 및 여러 페이지 동작 확인 | 정상 동작 확인 |
| 서비스별·월별 통계 | `SC-05` | 통계 화면 그래프 및 사용량 추가 후 갱신 확인 | 정상 동작 확인 |
| 관리자 기능 | `SC-03` | 서비스·모델·요금 정책 관리 기능 정상 작동 확인 | 정상 동작 확인 |
| 인덱스 전후 비교 | `REQ-12`, `SC-05` | 월간 조건 재측정: 적용 전 12.254 ms, 적용 후 2.034 ms. 양쪽 최종 반환 50건 | 실측 비교 완료(반복 측정 권장) |

**검증 실행 명령 및 직접 확인용 SQL**

```powershell
.\.venv\Scripts\python.exe verify_db.py
```

```sql
-- 현재 접속한 DB와 PostgreSQL 버전 확인
SELECT current_database() AS db_name;
SHOW server_version;

-- 애플리케이션의 사용기록 및 모의 API 요청 결과 확인
SELECT usage_id, user_id, model_id, input_tokens, output_tokens, cost_usd, used_at
FROM usage_records ORDER BY usage_id DESC LIMIT 10;

SELECT request_status, COUNT(*) AS request_count
FROM request_logs
GROUP BY request_status ORDER BY request_status;

-- 월간 한도와 누적 사용량의 일관성 확인
SELECT user_id, budget_month, budget_limit, spent_amount, call_limit, calls_used
FROM monthly_budgets ORDER BY budget_month DESC, user_id;
```

**인덱스 성능 분석 재측정 결과** (`ai_usage_monitor_perf`, PostgreSQL 18.7)

- **측정 쿼리**: `usage_records`에서 테스트 사용자(`perf_user_01@example.invalid`)의 당월 사용 기록을 찾고, `ai_models`와 `ai_services`를 JOIN한 뒤 최신순으로 50건 조회한다.
- **동일 기간 조건**: `r.used_at >= date_trunc('month', NOW())`를 적용 전·후 쿼리에 똑같이 사용했다.
- **비교 인덱스**: 사용자·날짜 복합 인덱스 `ix_usage_user_date(user_id, used_at DESC)`를 제거한 상태와 생성한 상태를 비교했다. 다른 인덱스는 여전히 존재한다.

| 항목 | 적용 전 (`QRY-44`) | 적용 후 (`QRY-45`) |
|---|---|---|
| Execution Time | **12.254 ms** | **2.034 ms** |
| Planning Time | 1.632 ms | 1.914 ms |
| 최종 반환 행 | **50건** | **50건** |
| 내부 후보 기록 수 | 2,000건(`Bitmap Heap Scan`) | 인덱스에서 51건을 읽어 50건 반환 |
| 사용 기록 접근 방식 | `Bitmap Heap Scan` + `Bitmap Index Scan using usage_records_user_id_request_id_key` | `Index Scan using ix_usage_user_date` |
| JOIN 계획 | `Hash Join` 2단계 | `Nested Loop`, `Memoize` 포함 |
| 정렬 | `Sort` (`top-N heapsort`) | `Incremental Sort` (일부 정렬 선행) |
| 최상단 Buffers | `shared hit=29 read=19` | `shared hit=151 read=5` |

**실행 시간 차이**: 이 1회 측정에서 실행 시간은 **10.220 ms 감소**, 약 **83.4% 단축**, 약 **6.02배 빠른 결과**였다. 특히 적용 전에는 2,000건의 후보를 JOIN한 후 상위 50건을 정렬했지만, 적용 후에는 `(user_id, used_at DESC)` 인덱스에 따라 필요한 부분을 먼저 탐색하여 훨씬 적은 후보로 `LIMIT 50` 결과를 얻었다.

**해석 시 주의 사항**: 위 수치는 **단일 실행쌍의 관측값**이다. 적용 전에는 공유 버퍼 `read=19`, 적용 후에는 `read=5`로 캐시/디스크 접근 상태가 달랐으므로, 차이를 전부 인덱스 효과로 단정할 수 없다. 추가로 각 상태에서 같은 조건의 쿼리를 3회 이상 반복 실행하고 중앙값을 비교하면 신뢰도가 높아진다. 또한 적용 전에도 `usage_records_user_id_request_id_key`라는 다른 인덱스를 사용했기 때문에 **완전한 무인덱스 대 유인덱스 실험이 아니라 해당 복합 인덱스 추가의 효과**를 비교한 것이다.

**첫 번째 실험(참고용)**: 처음의 최근 1일 조건(`NOW() - INTERVAL '1 day'`)에서는 반환 행이 모두 0건이었다. 당시 Execution Time은 적용 전 **0.167 ms**, 적용 후 **0.319 ms**로 나왔으나, 비교 대상 기록이 없어 성능 효과를 판단하기 어려웠다. 따라서 실제 기록이 조회되는 월간 조건으로 재측정한 결과를 위 표에 주된 실험 결과로 제시했다.

**재현 시 실행 순서**: `ai_usage_monitor_perf`에서 `performance_02_before_index.sql`을 실행하여 인덱스가 제거된 상태에서 측정하고, `performance_03_after_index.sql`을 실행하여 인덱스를 생성한 뒤 동일 쿼리를 측정한다. 단, 두 SQL의 기간 조건을 모두 **`date_trunc('month', NOW())`**로 변경해야 이번 결과와 비교할 수 있다. 매 실행에서 `EXPLAIN (ANALYZE, BUFFERS)` 출력과 PostgreSQL 버전, 데이터 건수를 함께 보관한다.

## 7. 역할 분담

| 팀원 | 담당 |
|---|---|
| **토큰냥이 (1인 개발)** | 요구사항 분석(REQ-01~REQ-16), Flask 및 업무 함수(FEAT-01~FEAT-11), PostgreSQL DB 설계, SQL/성능 분석, 동시성·롤백 테스트, UML/ERD 및 최종 발표 문서 작성 전 과정 |

## 8. 기타 메모

- 일반 사용자는 **모의 토큰 입력**과 **Open AI Service Hub 개발용 API 실호출**을 사용할 수 있다. 그 외 OpenAI/Gemini/Claude의 상용 API 직접 연동 및 실제 비용 청구는 구현하지 않았다.
- 원시 비밀번호 및 실제 외부 API 키는 저장하지 않는다. `app_users.password_hash`에는 Werkzeug 해시가 저장된다. 현재 스키마에는 별도 API 키 테이블이 없으므로 제안서의 'API 키 관리'는 확장 예정으로만 설명한다.
- 기본 월별 한도는 예제 스키마 기준 **5 USD / 100회**이며 웹에서 현재 사용량 이하로 낮출 수 없다.
- 최초 사용자 등록 시와 화면 접속 시 월별 예산 행이 필요하면 생성한다.
- 실제 요금이 아니라 테스트 단가로 계산되며, 변경 당시 요금의 `pricing_id`를 사용 기록에 남긴다.
- 최종 시연 관련: 교수님 안내는 엑셀 `Test` 시트의 **'실제 결과'와 '통과 여부'를 최종 시연 전에 채우라는 뜻**이다. 이미 검증한 항목은 지금 작성할 수 있고, 아직 검증하지 않은 항목만 실행 후 보완하면 된다. 이 문서의 6절에는 이미 확인한 결과를 반영했다.


## 9. 본 프로젝트의 실제 AI 연동과 DB 설계 확장 (2026-12-20)

### SC-06. 실제 AI 질문 → 예약 → API 호출 → 정산 (정상)

- **누가/언제**: 로그인 사용자가 `/hub-chat`에서 질문할 때.
- **어디서**: Flask `app.py`와 `hub_service.py`, 외부 Open AI Service Hub, PostgreSQL의 `monthly_budgets`, `hub_api_requests`, `usage_records`, `request_logs`.
- **무엇을/왜**: 사용자별 호출 횟수·가상 비용 한도를 지키면서 실제 응답의 토큰 사용량을 영속화한다.
- **어떻게**: (1) `SELECT ... FOR UPDATE`로 월 예산 행 잠금, 확정 사용량과 미정산 예약을 합산하여 한도 확인, `hub_reserved_calls` 증가 및 `hub_api_requests(PENDING)` 삽입 뒤 COMMIT. (2) DB 트랜잭션 밖에서 Hub API 호출. (3) 수신한 토큰·추정 비용을 `RECEIVED`로 저장. (4) 별도 트랜잭션에서 예약을 해제하고 확정 사용량·요금·로그를 `SUCCESS`로 반영.
- **실제 UI 근거**: AI 채팅의 '안녕' 입력, 입력 10 / 출력 22 / 합계 32 토큰, DB 기록 상태 SUCCESS가 화면에 확인되었다. 기록 비용은 당시 설정된 가상 모델 단가에 따라 산정된다.
- **예외**: 네트워크 호출 결과가 불확실하면 `UNKNOWN`을 기록하고 무조건 재호출하지 않는다. 예약 실패 시 호출을 시작하지 않는다. 외부 호출 완료 자체는 DB ROLLBACK으로 취소할 수 없다.

### SC-07. 실제 Hub 요청의 경쟁 및 예외 복구 (예외)

- **누가/언제**: 동일 예산으로 두 Hub 요청이 거의 동시에 도착하거나 API 응답이 누락될 때.
- **기대 동작**: 잔여 호출 1회에는 한 건만 예약하고 다른 건은 사전 거부한다. 동일 사용자·UUID는 `UNIQUE(user_id, request_id)`로 중복 차감하지 않는다. 사용량 수신 후 최종 정산에 실패했다면 `RECEIVED`를 유지하여 `reconcile_hub.py`로 재정산을 시도할 수 있도록 한다.
- **검증 방법**: `python verify_hub_safety.py`는 실제 PostgreSQL과 FakeClient(실제 외부 API를 호출하지 않는 모의 응답)를 사용해 관련 예외를 검증한다. **학교 서버에서 PASS 로그가 확보되지 않은 시나리오는 테스트 구현과 실제 검증 결과를 구분한다.**

### 9개 테이블과 최종 ERD

![본 프로젝트의 9개 테이블 ERD](images/erd9.png)

- 사용자: `app_users`; 모델 카탈로그: `ai_services`, `ai_models`, `model_pricing`.
- 예산 및 기록: `monthly_budgets`, `usage_records`, `request_logs`, `budget_alerts`.
- 실제 Hub 호출 상태 및 중복 방지: `hub_api_requests`.
- 실제 AI 연동을 위해 추가된 `hub_reserved_calls`, `hub_reserved_cost`는 확정 사용량과 진행 중 사용량을 함께 제한하는 데 사용한다.

### 재현 및 증거 경계

- 신규 빈 DB: `sql/schema.sql`(실제 AI 호출 예약·정산 구조 포함) → `sql/seed.sql` → `python src/setup_hub_model.py` (단, 실제 실행할 때는 `cd src` 상태에서 실행).
- 기존 설치형 프로젝트의 `sql/step6_hub_reservations.sql`은 별도로 보관한다. 최종 `schema.sql`에 확장이 통합되어 신규 DB에서 재적용할 필요는 없다.
- 로컬 Step4 `verify_db.py`의 PASS와 과거 인덱스 실험 수치가 확인되었고, 학교 서버의 개별 프로그램 재실행 로그가 전달되지 않은 테스트는 별도 확인 대상으로 명시한다.
- 수업 시연에서 CHECK 위반으로 `'INVALID'` 역할 삽입이 거부되었고, COMMIT 이전 연결 종료 시 테스트 변경값이 롤백되는 흐름을 확인하였다.
- 질문·답변 내용은 DB에 보관하지 않으며, 저장된 비용은 실제 청구액이 아닌 추정치이다.
