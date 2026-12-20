# 토큰냥이 — AI Usage Monitor

생성형 AI의 **실제 입력·출력 토큰 수와 추정 비용**을 PostgreSQL에 기록하고, 사용자별 월 예산·호출 횟수·검색·통계·모델 가격 이력을 관리하는 Flask 웹 애플리케이션입니다. 동시 API 요청에서는 PostgreSQL의 **행 잠금, 예약 및 트랜잭션**으로 한도 초과와 중복 정산을 방지합니다.

> **수업용 프로젝트:** 비용은 설정된 가상 단가로 산정한 추정액이며 실제 서비스 청구액이 아닙니다. 외부 API의 질문과 답변 원문은 DB에 저장하지 않습니다.

## 1. 실행 환경

| 항목 | 내용 |
|---|---|
| DBMS | PostgreSQL **16.14** (학교 실습 서버) / 재현용 SQL은 PostgreSQL 16+ |
| 언어 | **Python 3** (`python3 --version`으로 자신의 실행 버전 확인), HTML/CSS, JavaScript(Chart.js) |
| 서버/라이브러리 | Flask 3.x 지원, psycopg 3.x, python-dotenv, OpenAI Python SDK, Gunicorn 21+ |
| 구동 | 학교 Linux 서버 + SSH 터널, 개발 PC에서는 Flask 내장 서버도 가능 |
| 포트 | 학교 서버 내부 DB `127.0.0.1:5433`, Gunicorn 웹 `127.0.0.1:60227` |

최종 DB 엔터티는 **9개**입니다: `app_users`, `ai_services`, `ai_models`, `model_pricing`, `monthly_budgets`, `usage_records`, `request_logs`, `budget_alerts`, `hub_api_requests`.

## 2. 프로젝트 구성

```text
.
├── README.md
├── .gitignore
├── .env.example               # 형식만 포함, 비밀값 없음
├── docs/
│   ├── 토큰냥이_user-scenario.md
│   ├── 토큰냥이_erd.pdf
│   ├── 토큰냥이_spec.xlsx     # Test 시트의 실제 결과/검증 상태 기록
│   ├── 토큰냥이_report.tex   # 교수님 제공 템플릿 기반 XeLaTeX 원본
│   ├── 토큰냥이_report.pdf
│   └── images/                 # LaTeX 그림 원본, 개인정보 비식별 처리
├── sql/
│   ├── schema.sql             # 신규 빈 DB용 최종 9테이블 + 제약/인덱스
│   ├── seed.sql               # 가상 서비스·모델·가격
│   ├── step6_hub_reservations.sql # 이전 버전 DB용 마이그레이션 참고 파일
│   └── performance_*.sql     # 독립 성능 실험
├── src/
│   ├── app.py / db.py / usage_service.py / hub_service.py
│   ├── reporting.py / admin_service.py / reconcile_hub.py
│   ├── verify_db.py / verify_hub_safety.py
│   ├── setup_hub_model.py / requirements.txt
│   ├── templates/ / static/ / tests/
│   └── 기타 개발 문서
└── slides/
    └── 토큰냥이_발표자료.pdf
```

## 3. 처음부터 실행하기 — 스키마 → 시드 → 설정 → 실행

**중요:** 다음 SQL은 **본인의 새 빈 DB에서만** 실행하세요. 이미 데이터가 존재하는 학교 DB에는 다시 적용하지 않습니다.

### 3-1. 빈 DB에 스키마와 가상 초기 데이터 생성

Linux에서 프로젝트 최상위 폴더에 있는 상태로 아래 명령을 입력합니다. `<DB_USER>`와 `<DB_NAME>`은 자신의 계정/DB로 바꿉니다.

```bash
psql -h 127.0.0.1 -p 5433 -U <DB_USER> -d <DB_NAME> -v ON_ERROR_STOP=1 -f sql/schema.sql
psql -h 127.0.0.1 -p 5433 -U <DB_USER> -d <DB_NAME> -v ON_ERROR_STOP=1 -f sql/seed.sql
```

현재 저장소의 `sql/schema.sql`은 **기본 8개 테이블과 실제 AI 호출 예약·정산 구조를 통합**했으므로 최종 9개 테이블이 만들어집니다. `step6_hub_reservations.sql`은 과거 버전에서 업데이트할 때 쓰던 이력 파일이며 **새 DB에는 별도로 실행할 필요가 없습니다.**

생성 결과 조회:

```bash
psql -h 127.0.0.1 -p 5433 -U <DB_USER> -d <DB_NAME> -c '\dt'
```

### 3-2. Python 설치/환경변수 준비

```bash
cd src
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp ../.env.example .env
```

`src/.env`에 **자신의 DB 주소·DB 암호·SECRET_KEY·Hub 개발키**를 채웁니다. 형식은 `../.env.example`을 따릅니다. 실제 키/비밀번호가 들어 있는 `.env`는 Git으로 올리지 않습니다.

`SECRET_KEY` 생성 예시(터미널에 출력된 값을 **로컬 .env에만** 복사):

```bash
python -c 'import secrets; print(secrets.token_hex(32))'
```

외부 AI API 호출 없이 모의 기록과 DB 검증만 수행할 경우 개발키가 없어도 관련 기능은 시험할 수 있습니다. 실제 `/hub-chat`은 유효한 `HUB_API_KEY`가 필요합니다.

### 3-3. 실제 Hub 모델을 초기 등록하고 웹서버 실행

`src` 폴더에서 다음을 실행합니다.

```bash
python setup_hub_model.py
python verify_db.py
python verify_hub_safety.py

gunicorn --workers 2 --bind 127.0.0.1:60227 --access-logfile - --error-logfile - app:app
```

개발 PC라면 `python app.py`로 실행할 수도 있습니다(이 경우 일반적으로 5000번 포트). 서버 Gunicorn은 계속 실행 중이어야 합니다. 같은 포트에 기존 Gunicorn이 실행 중이면 중복으로 띄우지 않습니다.

### 3-4. Windows 브라우저에서 학교 서버에 접속

학교 서버의 Gunicorn이 실행 중일 때 Windows PowerShell을 별도로 열어 터널을 연결합니다. **서버 계정과 SSH 접속 주소/포트는 학교가 부여한 개인 값으로 변경하세요.**

```powershell
ssh -N -L 60227:127.0.0.1:60227 -p 22222 <SSH_USER>@<SCHOOL_SERVER_HOST>
```

브라우저에서 `http://127.0.0.1:60227/login`으로 접속합니다. 터널을 실행한 PowerShell 창은 종료하지 않습니다.

## 4. 시연한 네 가지 상황 재현

### ① 정상 실행과 데이터베이스 결과 검증

1. 웹사이트에서 회원가입·로그인 후 **실제 AI 채팅**으로 이동하여 `안녕`을 입력합니다.
2. 응답의 입력 토큰·출력 토큰·`SUCCESS` 상태를 확인합니다.
3. 다른 터미널에서 아래 SQL을 실행해 실제 기록과 비교합니다.

```sql
SELECT usage_id, user_id, input_tokens, output_tokens, cost_usd, used_at
FROM usage_records ORDER BY usage_id DESC LIMIT 5;
```

실제 시연 화면에서는 입력 10/출력 22/합계 32 토큰, `SUCCESS`가 표시됐습니다. **실제 비용은 가상 가격에 따라 달라집니다.**

### ② 동시 트랜잭션·인위적 오류 ROLLBACK·중복 요청

`src`에서 아래 명령 하나로 마지막 1회 경쟁, 강제 오류 롤백, 동일 UUID 중복 처리의 3가지 검증을 실행합니다. 이 스크립트는 **별도 테스트 사용자를 만들고 기록을 남기므로 본인 테스트 DB에서만 실행**하세요.

```bash
python verify_db.py
```

로컬 선행 테스트에서는 **동시 요청 2건 중 SUCCESS 1건 / DENIED 1건, 최종 calls_used=1**, 강제 오류 원상 복구, 재요청 REPLAY의 PASS가 확인되었습니다. 학교 서버의 실제 PASS 로그는 실행해서 확인해야 합니다.

실제 Hub 예약/예외 흐름은 외부 API를 호출하지 않고 FakeClient를 사용하는 별도 테스트로 검증할 수 있습니다.

```bash
python verify_hub_safety.py
```

### ③ 잘못된 입력: CHECK 제약조건

학교 DB의 `psql`에서 실행합니다. `INVALID` 역할을 허용하지 않으므로 INSERT가 실패해야 합니다.

```sql
BEGIN;
INSERT INTO app_users(email, password_hash, user_role)
VALUES ('invalid-demo@example.invalid', 'test', 'INVALID');
ROLLBACK;
SELECT COUNT(*) FROM app_users WHERE email = 'invalid-demo@example.invalid';
```

예상 및 실제 시연: `app_users_user_role_check` 위반 오류 발생, 변경 미반영(0건). **실패한 트랜잭션은 ROLLBACK으로 종료**합니다.

### ④ 실행 도중 종료 / 미확정 변경의 자동 ROLLBACK

**테스트용 별도 테이블**만 사용합니다. 첫 psql 접속에서 아래 명령을 실행합니다.

```sql
CREATE TABLE IF NOT EXISTS demo_rollback (id INT PRIMARY KEY, cnt INT NOT NULL);
INSERT INTO demo_rollback VALUES (1, 0)
ON CONFLICT (id) DO UPDATE SET cnt = 0;
BEGIN;
UPDATE demo_rollback SET cnt = 1 WHERE id = 1;
SELECT * FROM demo_rollback; -- 같은 트랜잭션에서는 1
```

**COMMIT 없이** `\q`로 psql 연결을 종료한 뒤 새로 접속하여 조회합니다.

```sql
SELECT * FROM demo_rollback; -- 0이 유지되어야 함
DROP TABLE demo_rollback;   -- 검증 후 테스트 테이블 정리
```

이 검증은 **DB의 미확정 변경 자동 롤백**을 보여주는 것으로, 이미 외부 AI API가 처리한 행위 자체를 되돌리는 것을 의미하지 않습니다.

## 5. SQL/테스트·설계 보고서

- **9개 테이블 및 ERD:** `docs/토큰냥이_erd.pdf`, `docs/images/erd9.png`.
- **요구사항→기능→함수→질의→테스트:** `docs/토큰냥이_spec.xlsx`.
- **사용자 시나리오:** `docs/토큰냥이_user-scenario.md` (정상과 예외 모두 포함).
- **최종 XeLaTeX 보고서:** `docs/토큰냥이_report.tex`, `docs/토큰냥이_report.pdf`.
- **발표자료:** `slides/토큰냥이_발표자료.pdf`.

LaTeX 재컴파일(TeX Live에 XeLaTeX/ko.TeX 설치된 환경, 또는 Overleaf 컴파일러 XeLaTeX 선택):

```bash
cd docs
xelatex -interaction=nonstopmode 토큰냥이_report.tex
xelatex -interaction=nonstopmode 토큰냥이_report.tex
```

보고서의 모든 `\includegraphics` 그림은 `docs/images/`에 포함됩니다.

## 6. 시연 동영상·저장소 URL

- **GitHub 저장소:** **https://github.com/juicypine/juicypine.github.io**
- **시연 영상:** [https://youtube.com/shorts/BzHqJIG7EIY](https://youtube.com/shorts/BzHqJIG7EIY)

GitHub 저장소에 동영상 원본을 올리지 않고 위 링크로 연결합니다.

## 7. 증거 구분과 알려진 한계

- 기존 **로컬 PostgreSQL 18.7**에서 `verify_db.py` 3개 항목 PASS 및 60,000행 인덱스 실험(1회 12.254ms→2.034ms)을 확인했습니다. 이 값은 학교 **PostgreSQL 16.14** 환경의 실측이 아닙니다.
- `verify_hub_safety.py`의 **학교 서버 PASS 출력**, 일부 권한/한도 예외 테스트의 **실제 결과 로그**는 소스 구현과 구분하여 `spec.xlsx`에서 **미확인**으로 표기했습니다. **실제로 실행한 결과에 따라 Test 시트의 '실제 결과/통과 여부'를 최종 갱신**하세요.
- Hub 요금은 사용자가 설정하는 가상 값이고 실제 제공처 청구액이 아닙니다. 외부 API 호출 자체는 PostgreSQL ROLLBACK으로 취소할 수 없습니다.
- DB 접속 정보와 API 키는 `.env`에만 저장하고 Git 커밋에 포함하지 마세요. 모델의 실제 입력/응답 본문은 저장하지 않습니다.


## 8. 향후 개선 계획 (미구현)

여러 AI 서비스를 이용하는 사용자가 모델별 잔여 토큰을 비교할 수 있도록, 향후 사용자·모델·기간별 한도를 등록하고 사용량 및 예약량을 뺀 잔여량 기준으로 **사용 가능한 AI 모델을 추천**하는 기능을 추가할 계획입니다. 한도는 제공자 API가 지원하는 경우 동기화하고, 지원하지 않는 경우 사용자 입력값으로 관리하며 출처를 구분합니다. 모델별 토큰 단위·컨텍스트 제한·가격·작업 적합성도 고려합니다. 구체적 DB 확장, 추천 알고리즘, 동시성 검증 계획은 `docs/토큰냥이_report.tex` 결론 장에 정리했습니다. 현재 제공 버전에 이 기능이 구현된 것은 아닙니다.
