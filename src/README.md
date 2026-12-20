# 토큰냥이 — 본 프로젝트 소스 코드

최종 제출 버전은 실제 Open AI Service Hub 연동 및 예약/정산 기능이 포함된 **9개 PostgreSQL 테이블**을 사용합니다.
전체 실행/DB 초기화/테스트 안내와 제출 문서는 저장소 최상위 [`../README.md`](../README.md)를 참고하세요.

- 신규 빈 DB: `../sql/schema.sql` → `../sql/seed.sql` (확장 SQL은 `schema.sql`에 이미 합쳐져 있습니다).
- 과거 8테이블 DB에서 업그레이드할 때 사용한 스크립트: `../sql/step6_hub_reservations.sql`.
- Python 설치: `python -m pip install -r requirements.txt`
- 설정: 로컬 `.env`에 `DATABASE_URL`, `SECRET_KEY`, `HUB_API_KEY` 등 저장 (Git 제외).
- 외부 API 없이 DB 검증: `python verify_db.py`, `python verify_hub_safety.py`.
- 실행: `gunicorn --workers 2 --bind 127.0.0.1:60227 app:app` (Linux), 또는 개발용 `python app.py`.

**비용은 가상 단가에 의한 추정치이며 실제 청구액이 아닙니다.**
