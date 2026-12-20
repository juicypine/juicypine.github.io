> 이 문서는 **5단계 구현 설명**입니다. **6단계에서는 `README_STEP6_HUB_SAFETY.md`를 먼저 확인**하세요. Hub 선예약/중복 방지로 동작이 변경되었습니다.

# 토큰냥이 5단계 — Open AI Service Hub 실사용량 연동

기존 4단계 AI Usage Monitor 프로젝트에 **실제 AI 질문/응답과 토큰 자동 기록**을 추가했습니다.

## 1. 기존 프로젝트에 적용 (Windows / VS Code)

1. **기존 프로젝트 폴더를 백업**하고 Flask를 `Ctrl+C`로 종료합니다.
2. 압축파일의 `ai_usage_monitor_starter` 내부 파일을 기존 프로젝트 폴더로 복사하여 **코드 파일만 덮어씁니다.**
   - **기존 `.env`는 교체하지 마세요.** ZIP에는 비밀값이 들어간 `.env`가 없습니다.
   - PostgreSQL DB도 그대로 사용하며 `schema.sql`, `seed.sql`을 재실행하지 않습니다.
3. 터미널에서 `python -m pip install -r requirements.txt` 실행
4. 기존 `.env`를 열어 다음을 추가 또는 유지:

```dotenv
HUB_API_KEY=발급받은_본인_개발키
HUB_MODEL=qwen3-coder
HUB_INPUT_PER_1M=0
HUB_OUTPUT_PER_1M=0
```

개발키는 **깃허브·제출자료·대화창에 붙여넣지 마세요.** `.gitignore`에 `.env` 제외 설정이 있습니다.

5. `python setup_hub_model.py` 실행 (서비스/모델/초기 가상요금 등록, 중복 실행 안전)
6. `python app.py` 실행 후 기존 계정으로 로그인
7. 상단 **실제 AI 채팅** 클릭 → 질문 입력 → AI 답변/토큰/기록상태 확인
8. **대시보드**와 **사용 기록 검색**, **통계 그래프**에서 `Open AI Service Hub` 기록 확인

## 2. 핵심 구조

- 새 파일 `hub_service.py` — Hub API 호출, 호출 전 한도 점검, `record_usage()`로 자동 DB 기록
- 새 파일 `setup_hub_model.py` — 8개 테이블 중 기존 3개(`ai_services`, `ai_models`, `model_pricing`)에 Hub 모델 정보 등록
- `app.py` — `/hub-chat` (로그인 필수, CSRF 보호, 실패 메시지)
- `templates/hub_chat.html` — 실제 AI 채팅 인터페이스
- 기존 `usage_service.py`, 기존 예산·트랜잭션·통계·검색은 수정하지 않음

### 토큰/비용

- **입력 토큰**: API 응답의 `usage.prompt_tokens`
- **출력 토큰**: API 응답의 `usage.completion_tokens`
- **추정 비용**: `model_pricing`에 설정한 가상 단가 기반. 무료 개발키는 기본 0 USD.
- 관리자 화면에서 Hub 모델의 단가를 변경해 추정 비용 시뮬레이션 가능.
- API 응답에 usage가 없으면 임의 토큰값을 만들지 않으며 `MISSING_USAGE` 표시.
- 원본 질문과 AI 답변은 현재 저장하지 않음. 화면은 단일 턴 질문/응답 테스트임.

### 중요: 한도/외부 API 정합성

외부 API 호출은 데이터베이스 트랜잭션으로 롤백할 수 없습니다. 호출 전 잔여 횟수와 예산을 검사하지만,
서로 다른 창에서 동시에 호출하거나 **응답 비용이 잔여 예산을 초과**하는 경우 외부 API는 성공했어도
`record_usage()`가 `DENIED`를 반환할 수 있습니다. 이 경우 화면에 경고가 표시되며, 실제 API 사용량과
DB 기록이 일치하지 않을 수 있습니다. 공개/상용 운영에서는 `PENDING` 예약 및 사후 정산, 실패 재처리 등
별도의 상태 관리가 필요합니다. 현재 구현은 **로컬 수업·포트폴리오 데모**에 적합합니다.

## 3. DB 검증 SQL (pgAdmin → ai_usage_monitor)

```sql
SELECT r.usage_id, r.used_at, s.service_name, m.model_name,
       r.input_tokens, r.output_tokens, r.cost_usd, l.request_status
FROM usage_records r
JOIN ai_models m ON m.model_id = r.model_id
JOIN ai_services s ON s.service_id = m.service_id
JOIN request_logs l ON l.user_id = r.user_id AND l.request_id = r.request_id
WHERE s.service_name = 'Open AI Service Hub'
ORDER BY r.usage_id DESC LIMIT 10;
```

기존 기능 회귀 테스트: `python verify_db.py`, `python -m unittest discover -s tests -v`.

## 4. 확인할 수 있는 오류

- `Hub 모델이 DB에 없습니다` → `python setup_hub_model.py` 실행 / HUB_MODEL 일치 여부 확인
- `401` → 개발키 확인, `403` → 권한, `404` → 모델명, `429` → 호출 한도
- 등록은 됐으나 기존 기록에 새 서비스가 보이지 않음 → 현재 DB `DATABASE_URL` 확인
- 호출 횟수 한도 초과 → 대시보드에서 한도 조정
- 이전 설치의 `.env`는 유지하고 `.env.example`만 참고

**비고:** 이 패키지는 실제 키가 없으므로 외부 서버를 대신 호출하여 테스트하지 않았습니다. 기존 DB에 데이터는 그대로 유지됩니다.
