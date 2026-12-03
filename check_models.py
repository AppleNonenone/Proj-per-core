"""진단용: python check_models.py -> Live 모델 후보와 SDK 모델 목록을 확인한다."""
from brain import (
    LIVE_API_VERSION,
    LIVE_MODEL_CANDIDATES,
    discover_live_models,
    load_key,
    sdk_version,
)
from google import genai
from persona import load_persona

key = load_key()
persona = load_persona()
print("google-genai 버전:", sdk_version())
client = genai.Client(api_key=key, http_options={"api_version": LIVE_API_VERSION})
try:
    names = discover_live_models(client)
finally:
    client.close()
print("models.list()에서 발견한 Live 모델:", names or "(없음)")
print("persona.json 기본 모델:", persona.model)
print("Live 연결 진단 후보:", ", ".join(dict.fromkeys((*LIVE_MODEL_CANDIDATES, *names))))
if not names:
    print("참고: models.list()에 Live 모델이 나오지 않아도 Live 접속 가능 여부는 별도 연결 테스트가 필요합니다.")
