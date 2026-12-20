# AI Usage Monitor — 4단계: 인덱스 성능 검증

이 패키지는 3단계 웹 프로그램을 그대로 포함하고 **성능 검증용 SQL 4개만 추가**한 버전입니다. 기존 실행 중인 웹 프로그램 파일을 덮어쓸 필요는 없습니다.

## 중요: 기존 데이터 보호

**기존 `ai_usage_monitor`가 아닌 새로운 DB `ai_usage_monitor_perf`를 생성**하세요. 모든 성능 스크립트는 현재 DB 이름을 확인하여 다른 DB에서 실행하지 못하도록 보호합니다. 성능 비교 과정에서 `ix_usage_user_date` 인덱스를 제거하고 다시 생성하므로 실제 프로젝트 DB에서는 실행하면 안 됩니다.

## pgAdmin 작업 순서

1. pgAdmin에서 `Databases` 우클릭 → `Create` → `Database` → 이름: `ai_usage_monitor_perf`.
2. `ai_usage_monitor_perf`를 우클릭 → `Query Tool` 실행. **Query Tool 탭의 DB 이름을 반드시 확인하세요.**
3. `sql/schema.sql` 실행 → `sql/seed.sql` 실행 (모두 새 DB에서만).
4. `sql/performance_01_seed.sql` 실행 → 테스트 사용 기록 **60,000건**, 요청 로그 60,000건 생성. 스크립트는 하나의 트랜잭션으로 저장합니다.
5. `sql/performance_02_before_index.sql` 실행 → `EXPLAIN (ANALYZE, BUFFERS)` 결과를 복사하거나 캡처하세요.
6. `sql/performance_03_after_index.sql` 실행 → 동일 조건의 결과를 복사하거나 캡처하세요.
7. `sql/performance_04_verify.sql` 실행 → 60,000건과 예산 누적값이 맞는지 확인하세요.

## 결과에서 볼 항목

- 두 실행 계획의 `Execution Time`(ms)
- `Seq Scan`, `Bitmap Heap Scan`, `Index Scan` 등 사용한 접근 방법
- `Sort` 발생 여부
- `Buffers: shared hit/read` 변화
- 데이터 행 수(60,000건), PostgreSQL 버전, 테스트 PC 환경

성능 시간은 실행 환경과 캐시에 따라 달라집니다. `EXPLAIN ANALYZE`는 실제로 질의를 수행합니다. 실습에서는 SELECT 질의만 분석합니다. 실행 시간을 여러 번 측정하고 실행 계획까지 비교하세요.

인덱스가 항상 빠른 것은 아닙니다. 조회 비율과 데이터 양에 따라 PostgreSQL이 다른 계획을 선택할 수 있습니다.

## 안전한 비밀정보 관리

기존 `.env` 파일은 유지하고 공유하지 마세요. 성능 검증은 pgAdmin Query Tool에서 별도 데이터베이스로 진행하므로 Python 연결 설정을 바꿀 필요가 없습니다.

## 주의

테스트 사용자 이메일은 `example.invalid`로 설정하여 실사용 이메일과 구분했습니다. 실습용 테스트 DB에만 적용하세요. 스크립트 재실행은 중복 생성 방지를 위해 차단됩니다.
