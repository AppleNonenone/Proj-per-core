"""Hardware simulator mode: 3D window + control panel driven by the Core state machine."""
from common.brain import GeminiLiveBrain, make_brain
from common.home_assistant import (
    clear_oauth_credentials, load_config, load_token, save_config, save_token,
)
from common.persona import load_persona
from simulator.core import Core


def run_hardware_mode():
    from simulator.sim import SimPlatform      # 하드웨어 단계: from pi_platform import PiPlatform

    persona = load_persona()
    plat = SimPlatform(persona.eye_colors["sleep"])
    brain = make_brain(persona)
    ha_url = load_config()
    plat.set_ha_status(
        "저장된 URL - H 키로 OAuth 연결" if ha_url else "설정하려면 H 키")
    plat.set_live_models(brain.available_models, brain.model)
    brain.set_audio_devices(input_device=plat.input_device,
                            output_device=plat.output_device)
    brain.start()
    core = Core(plat, brain, persona)
    while True:
        ev = plat.poll_events()
        if "quit" in ev: break
        for event in ev:
            if isinstance(event, tuple) and event[0] == "open_ha_config":
                plat.open_ha_config(load_config(), bool(load_token()))
            elif isinstance(event, tuple) and event[0] == "ha_oauth_connect":
                try:
                    url = save_config(event[1])
                    if len(event) > 2 and event[2].strip():
                        save_token(event[2])
                except (OSError, ValueError) as error:
                    plat.set_ha_status(f"설정 저장 실패: {error}", error=True)
                else:
                    if isinstance(brain, GeminiLiveBrain):
                        brain.set_home_assistant_config(url)
                        plat.set_ha_status(
                            ("토큰으로 연결 중..." if load_token()
                             else "OAuth 연결 중...") if url
                            else "MCP URL을 입력하세요",
                            error=not bool(url),
                        )
                    else:
                        plat.set_ha_status(
                            "URL 저장됨 - Gemini Live 모드가 필요합니다",
                            error=bool(url),
                        )
            elif isinstance(event, tuple) and event[0] == "ha_oauth_disconnect":
                try:
                    save_config("")
                    clear_oauth_credentials()
                except OSError as error:
                    plat.set_ha_status(f"OAuth 연결 해제 실패: {error}", error=True)
                else:
                    if isinstance(brain, GeminiLiveBrain):
                        brain.set_home_assistant_config("")
                    plat.set_ha_status(
                        "OAuth 로그인 정보와 저장된 토큰이 로컬에서 삭제되었습니다.")
            elif isinstance(event, tuple) and event[0] == "audio_device":
                _, direction, device_index = event
                if direction == "input":
                    brain.set_audio_devices(input_device=device_index)
                else:
                    brain.set_audio_devices(output_device=device_index)
                plat.set_status(f"{direction} 장치를 변경했습니다.")
            elif isinstance(event, tuple) and event[0] == "motor_position":
                core.handle(event)
            elif isinstance(event, tuple) and event[0] == "live_model":
                brain.set_model(event[1])
                plat.set_status(f"Live 모델 변경 중: {event[1]}")
        plat.set_audio_levels(brain.mic_level, brain.level)
        core.update(plat.render(), ev)
    brain.close()
    plat.close()
