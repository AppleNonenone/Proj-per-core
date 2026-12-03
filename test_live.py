"""Live 연결 진단: python test_live.py
후보 모델을 실제로 연결해 보고, 첫 성공 모델을 persona.json에 저장한다."""
import asyncio
from google import genai
from brain import (
    LIVE_API_VERSION,
    LIVE_MODEL_CANDIDATES,
    discover_live_models,
    live_session_config,
    load_key,
    sdk_version,
)
from persona import load_persona, save_persona_model


async def try_model(client, model, persona):
    config = live_session_config(model, persona)
    async with client.aio.live.connect(model=model, config=config) as session:
        await session.send_realtime_input(text="Hello! Please greet me in one sentence.")
        async def first():
            async for r in session.receive():
                sc = r.server_content
                if sc and sc.model_turn:
                    return True
            return False
        return await asyncio.wait_for(first(), timeout=15)


async def main():
    key = load_key()
    persona = load_persona()
    client = genai.Client(api_key=key, http_options={"api_version": LIVE_API_VERSION})
    print("google-genai 버전:", sdk_version())
    try:
        found = discover_live_models(client)
    except Exception as e:
        found = []
        print("모델 목록 조회 실패:", repr(e)[:200])
    print("models.list()에서 확인된 Live 후보:", found or "(없음)")
    models = list(dict.fromkeys((*LIVE_MODEL_CANDIDATES, *found)))
    try:
        for m in models:
            try:
                ok = await try_model(client, m, persona)
                print(f"  {'OK  ' if ok else 'FAIL'} {m}")
                if ok:
                    save_persona_model(m)
                    print(f"\n=> 작동하는 모델을 찾아 persona.json에 저장했어요: {m}\n   이제 python main.py를 실행하세요.")
                    return
            except Exception as e:
                print(f"  FAIL {m}: {repr(e)[:160]}")
        print("\n모든 후보가 실패했어요. 위 출력(특히 '조회된 모델'과 FAIL 사유)을 알려주세요.")
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
