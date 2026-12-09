import argparse, math, random, time
from hal import MOTOR_BY_ID, MOTOR_ID_BY_ROLE
from brain import GeminiLiveBrain, make_brain
from home_assistant import clear_oauth_credentials, load_config, save_config
from persona import load_persona


THINK_TIMEOUT = 30.0      # THINK 중 아무 신호가 없을 때 포기하는 시간(초)
TOOL_IDLE_TIMEOUT = 6.0   # 도구 실행 후 추가 응답이 없으면 끝난 것으로 보는 시간(초)


class Core:
    def __init__(self, platform, brain, persona):
        self.p, self.brain = platform, brain
        self.persona = persona
        self.custom = None
        self.motor_overrides = {}
        self.motion_t = 0.0
        self._pending_speech_end = False
        self.last_activity = time.monotonic()
        self.tool_done = False
        self.goto("SLEEP")

    def goto(self, s):
        if s in ("SLEEP", "WAKE"):
            self._pending_speech_end = False
        self.state, self.t, self.blinked, self.turn_done = s, 0.0, False, False
        self.tool_done = False
        self.last_activity = time.monotonic()
        self.next_blink = random.uniform(3, 6)
        print("[state]", s)
        self.p.set_status(self._state_status(s))
        if s == "LISTEN": self.brain.set_listening(True)
        if s == "SLEEP": self.brain.set_listening(False)

    def _state_status(self, state):
        """상태가 바뀔 때마다 표시할 기본 문구 (이후 이벤트가 더 구체적인 문구로 덮어쓴다)."""
        return {
            "SLEEP": f"수면 중 · '{self.persona.wake_word}' 호출 대기",
            "WAKE": "호출어 인식됨: 이어서 말씀하세요",
            "LISTEN": "듣는 중 · 말씀하세요",
            "THINK": "Gemini 응답 대기 중",
            "SPEAK": "Gemini 음성 응답 재생 중",
        }[state]

    def eye(self, openness, color):
        self.p.set_eye(openness, color)
        for role in ("iris_size", "upper_eyelid", "lower_eyelid"):
            motor_id = MOTOR_ID_BY_ROLE[role]
            self.p.set_motor(motor_id, self.motor_overrides.get(motor_id, openness))
        for pin, c in zip(("EYE_R", "EYE_G", "EYE_B"), color):
            self.p.write_pin(pin, c / 255)

    def _animate_gaze(self):
        t = self.motion_t
        if self.state == "WAKE":
            ramp = min(1.0, self.t / 0.25)
            targets = (
                0.5 + 0.24 * ramp * math.sin(t * 4.0),
                0.5 + 0.1 * ramp * math.sin(t * 3.0),
                0.5 + 0.12 * ramp * math.sin(t * 3.5),
            )
        elif self.state == "LISTEN":
            targets = (
                0.5 + 0.42 * math.sin(t * 0.63) + 0.08 * math.sin(t * 1.7),
                0.5 + 0.22 * math.sin(t * 0.41 + 1.1),
                0.5 + 0.16 * math.sin(t * 0.52 - 0.4),
            )
        elif self.state == "THINK":
            targets = (
                0.5 + 0.5 * math.sin(t * 0.72),
                0.5 + 0.35 * math.sin(t * 0.48 + 0.7),
                0.5 + 0.22 * math.sin(t * 0.39),
            )
        elif self.state == "SPEAK":
            targets = (
                0.5 + 0.24 * math.sin(t * 0.92) + 0.07 * math.sin(t * 1.8),
                0.5 + 0.13 * math.sin(t * 0.67 + 0.8),
                0.5 + 0.12 * math.sin(t * 0.74),
            )
        else:
            targets = (0.5, 0.5, 0.5)

        gaze_roles = ("pupil_x", "pupil_y", "central_axis_rotation")
        gaze_targets = dict(zip(gaze_roles, targets))
        for role, target in gaze_targets.items():
            motor_id = MOTOR_ID_BY_ROLE[role]
            if motor_id not in self.motor_overrides:
                self.p.set_motor(motor_id, max(0.0, min(1.0, target)))
        for panel_role, pupil_role in (
                ("panel_x", "pupil_x"), ("panel_y", "pupil_y")):
            panel_id = MOTOR_ID_BY_ROLE[panel_role]
            pupil_id = MOTOR_ID_BY_ROLE[pupil_role]
            if panel_id not in self.motor_overrides:
                target = self.motor_overrides.get(
                    pupil_id, gaze_targets[pupil_role])
                self.p.set_motor(panel_id, max(0.0, min(1.0, target)))

        handle_gesture = 0.0
        if self.state == "SPEAK":
            speech_level = min(1.0, max(0.0, self.brain.level * 2.0))
            handle_gesture = 0.18 * speech_level * math.sin(t * 7.0)
        handle_targets = (0.5 + handle_gesture, 0.5 - handle_gesture)
        for role, target in zip(("lower_handle", "upper_handle"), handle_targets):
            motor_id = MOTOR_ID_BY_ROLE[role]
            if motor_id not in self.motor_overrides:
                self.p.set_motor(motor_id, target)

    def handle(self, ev):
        k = ev[0]
        if k in ("speech_start", "speech_end", "audio_start", "text",
                 "tool", "tool_result", "turn_done"):
            self.last_activity = time.monotonic()
        if k == "tool_result":
            self.tool_done = True
        elif k in ("speech_start", "speech_end"):
            self.tool_done = False
        if k == "wake_word" and self.state == "SLEEP":
            print("[wake word]", ev[1])
            self.goto("WAKE")
            self.p.set_status("호출어 인식됨: 이어서 말씀하세요")
        elif k == "speech_start" and self.state == "LISTEN":
            self.t = 0.0
            self.p.set_status("음성 입력 감지됨: Gemini로 전송 중")
        elif k == "speech_cancel" and self.state == "LISTEN":
            self.t = 0.0
            self.p.set_status(self._state_status("LISTEN"))
        elif k == "speech_end" and self.state == "LISTEN":
            self.goto("THINK")
            self.p.set_status("Gemini 응답 대기 중")
        elif k == "speech_end" and self.state == "WAKE":
            self._pending_speech_end = True
        elif k == "motor_position":
            motor_id, position = ev[1], ev[2]
            self.p.set_motor(motor_id, position)
            self.motor_overrides[motor_id] = position
            model = MOTOR_BY_ID[motor_id]
            self.p.set_status(f"수동 조절: {model.description} {position:.2f}")
        elif k == "audio_start":
            print(f"[latency] 마지막 발화 → 첫 응답음: {ev[1]:.2f}s")
            if self.state in ("LISTEN", "THINK"): self.goto("SPEAK")
            self.p.set_status("Gemini 음성 응답 재생 중")
        elif k == "turn_done":
            self.turn_done = True
        elif k == "text":
            print(f"  {'나' if ev[1] == 'user' else 'APEX'}: {ev[2]}")
        elif k == "tool":
            print("[tool]", ev[1], ev[2])
            if ev[1] == "set_eye_color":
                self.custom = self.persona.named_eye_colors.get(
                    str(ev[2].get("color", "")).lower(), self.custom)
            elif ev[1] == "set_motor_position":
                motor_id = ev[2].get("motor_id")
                position = ev[2].get("position")
                try:
                    if isinstance(motor_id, bool) or not isinstance(motor_id, int):
                        raise ValueError("motor_id must be an integer from 1 to 10")
                    if isinstance(position, bool) or not isinstance(position, (int, float)):
                        raise ValueError("position must be a number from 0.0 to 1.0")
                    position = float(position)
                    self.p.set_motor(motor_id, position)
                except (TypeError, ValueError, OverflowError) as e:
                    message = f"모터 명령 오류: {e}"
                    print("[error]", message)
                    self.p.set_status(message, error=True)
                else:
                    self.motor_overrides[motor_id] = position
                    model = MOTOR_BY_ID[motor_id]
                    self.p.set_status(
                        f"{model.description}: {position:.2f}")
        elif k in ("status", "error"):
            print(f"[{k}]", ev[1])
            self.p.set_status(ev[1], error=(k == "error"))
        elif k == "ha_status":
            print("[home assistant]", ev[1])
            self.p.set_ha_status(ev[1], error=ev[2])

    def update(self, dt, events):
        self.motion_t += dt
        self.t += dt
        if "wake" in events and self.state == "SLEEP":
            self.goto("WAKE")
        for ev in self.brain.poll(dt):
            self.handle(ev)
        s, t = self.state, self.t

        if s == "SLEEP":
            self.eye(0.0, self.persona.eye_colors["sleep"])
        elif s == "WAKE":
            self.eye(1.0, self.persona.eye_colors["wake"])
            if t > 0.45 and not self.blinked:
                self.p.blink(); self.blinked = True
            if t > 0.9:
                self.goto("LISTEN")
                if self._pending_speech_end:
                    self._pending_speech_end = False
                    self.goto("THINK")
        elif s == "LISTEN":
            self.eye(1.0, self.custom or self.persona.eye_colors["listen"])
            if t > self.persona.listen_timeout_seconds: self.goto("SLEEP")
        elif s == "THINK":
            self.eye(0.8 + 0.2 * math.sin(t * 8), self.persona.eye_colors["think"])
            idle = time.monotonic() - self.last_activity
            if self.turn_done and not self.brain.is_playing:
                # 음성 없이 턴이 끝남(예: 도구만 실행): SPEAK 없이 LISTEN으로
                self.goto("LISTEN")
            elif self.tool_done and idle > TOOL_IDLE_TIMEOUT:
                # 도구 실행 후 말이 없고 turn_done도 오지 않음: 완료로 처리
                self.goto("LISTEN")
            elif idle > THINK_TIMEOUT:
                self.goto("LISTEN")
                self.p.set_status("Gemini 응답 시간 초과: 다시 말씀해 주세요", error=True)
        elif s == "SPEAK":
            lv = min(1.0, self.brain.level * 2)
            self.eye(0.75 + 0.25 * lv, self.custom or self.persona.eye_colors["speak"])
            if (self.turn_done and not self.brain.is_playing) or t > 60:
                self.goto("LISTEN")

        if s == "LISTEN" and t > self.next_blink:
            self.p.blink(); self.next_blink = t + random.uniform(3, 6)

        self.p.write_pin("MIC_ON", 1 if s in ("LISTEN", "THINK") else 0)
        self.p.write_pin("AMP_EN", 1 if s == "SPEAK" else 0)
        self.p.write_pin("LCD_BL", 0.0 if s == "SLEEP" else 1.0)
        self._animate_gaze()


def run_hardware_mode():
    from sim import SimPlatform      # 하드웨어 단계: from pi_platform import PiPlatform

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
                plat.open_ha_config(load_config())
            elif isinstance(event, tuple) and event[0] == "ha_oauth_connect":
                try:
                    url = save_config(event[1])
                except (OSError, ValueError) as error:
                    plat.set_ha_status(f"설정 저장 실패: {error}", error=True)
                else:
                    if isinstance(brain, GeminiLiveBrain):
                        brain.set_home_assistant_config(url)
                        plat.set_ha_status(
                            "OAuth 연결 중..." if url else "MCP URL을 입력하세요",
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
                    plat.set_ha_status("OAuth 로그인 정보가 로컬에서 삭제되었습니다.")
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


def main():
    parser = argparse.ArgumentParser(description="APEX 실행 모드")
    parser.add_argument(
        "--mode", choices=("hardware", "assistant"), default="hardware",
        help="hardware: 기존 시뮬레이터, assistant: Windows 트레이 음성 비서",
    )
    parser.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.mode == "assistant":
        from assistant_mode import run_assistant_mode
        run_assistant_mode()
    else:
        run_hardware_mode()


if __name__ == "__main__":
    main()
