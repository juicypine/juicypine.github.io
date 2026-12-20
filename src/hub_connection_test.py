"""Open AI Service Hub 연결 테스트. 토큰냥이 프로젝트 루트의 .env를 읽습니다."""
import os
import sys

from dotenv import load_dotenv
from openai import OpenAI, OpenAIError

load_dotenv()
api_key = os.getenv("HUB_API_KEY")
if not api_key:
    sys.exit("[설정 오류] .env 파일에 HUB_API_KEY=발급받은_개발키 를 추가하세요.")

client = OpenAI(
    base_url="https://open.hasa.re.kr/v1",
    api_key=api_key,
    timeout=45.0,
    max_retries=0,
)
model = os.getenv("HUB_MODEL", "qwen3-coder")

try:
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": "안녕하세요. 연결 테스트입니다. 한 문장으로 답해주세요."}],
        max_tokens=128,
    )
except OpenAIError as exc:
    print(f"[연결 실패] {type(exc).__name__}")
    status = getattr(exc, "status_code", None)
    if status:
        print(f"HTTP 상태 코드: {status}")
    print("API 키, 모델 접근 권한, 호출 한도 또는 네트워크를 확인하세요.")
    sys.exit(1)

print("[연결 성공] Open AI Service Hub 응답을 받았습니다.")
print("사용 모델:", response.model)
print("AI 답변:", response.choices[0].message.content)
usage = response.usage
if usage is not None:
    print("입력 토큰:", usage.prompt_tokens)
    print("출력 토큰:", usage.completion_tokens)
    print("총 토큰:", usage.total_tokens)
else:
    print("토큰 사용량 정보가 응답에 포함되지 않았습니다.")
