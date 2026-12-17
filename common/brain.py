"""두뇌 모듈.
- FakeBrain       : API 키 없이 UI 흐름만 테스트 (응답 음성 없음)
- GeminiLiveBrain : Gemini Live API + PC 마이크/스피커 (실제 대화)

인터페이스(둘 다 동일): start(), set_listening(bool), poll(dt)->이벤트 리스트,
is_playing, level(0~1, 출력 음량), close()
이벤트: ("speech_start",) ("speech_end",) ("speech_cancel",) ("audio_start", 지연초) ("turn_done",)
        ("text", "user", str, 기기이름 "PC"|"Echo") ("text", "core", str)
        ("tool", name, args) ("status"|"error", str)
"""
import asyncio, collections, json, os, queue, threading, time

from common import ha_names
from common.paths import DEVICE_SETTINGS_PATH, ENV_PATH, HA_CACHE_PATH, LOCATIONS_PATH, MODELS_DIR
from common.persona import Persona, save_persona_model
from common.hal import MOTOR_MODELS
from common.home_assistant import HomeAssistantMCP, load_config

LIVE_MODEL_CANDIDATES = (
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
)
LIVE_API_VERSION = "v1beta"
VOICE_START_BLOCKS = 3
MIN_SPEECH_BLOCKS = 8        # 이보다 짧은 소리(약 0.26초)는 잡음/잔향으로 보고 무시
PLAYBACK_MUTE_SECONDS = 1.2  # 스피커 출력 직후 마이크 무시 시간 (에코/잔향 방지)
POST_SPEECH_QUIET_SECONDS = 1.0  # 내 발화가 끝난 직후 마이크 무시 시간 (잔소리가 새 발화로 잡혀 THINK로 가는 것 방지)
HA_TOOL_TIMEOUT = 20  # Home Assistant 도구 호출 최대 대기(초)
SEARCH_TIMEOUT = 8   # 웹 검색 요청당 최대 대기(초)
SEARCH_RESULTS = 5   # 뉴스/웹 각각 가져올 결과 수
SEARCH_REGION = "kr-kr"  # 검색 지역(한국어 결과 우선)
_UNSET_AUDIO_DEVICE = object()
# 기본 위치: PC는 침실, 그 밖의 장치(Echo, 원격 어시스턴트)는 거실. 설정에서 기기별로 바꿀 수 있다.
DEFAULT_LOCATIONS = {"pc": "침실", "device": "거실"}
AREA_NAMES = {"거실": "living room (거실)", "침실": "bedroom (침실)"}
SOURCE_LABELS = {"pc": "PC", "device": "Echo"}     # 요청을 보낸 기기 (UI의 "나 (기기)" 표시용)
# Echo 는 소리를 낼 때마다 마이크를 끄고 스피커를 켜는데, 그동안 앞부분이 잘린다. 그만큼 무음을 먼저 보낸다.
DEVICE_LEAD_IN_SECONDS = 0.3
DEVICE_MAX_MESSAGE_BYTES = 4800     # Echo 펌웨어(WebSockets)는 15 KB 보다 큰 메시지를 받으면 연결을 끊는다
ECHO_ALERT_MAX_GAIN = 3.3       # 알림음 100% 의 증폭 배율 (원본 최대 진폭이 0.3 이라 잘리지 않는 한계)
ECHO_ALERT_DEFAULT = 50
DEVICE_PREFIX = "dev:"      # 연결된 장치(Echo, 원격 어시스턴트)의 소스 이름은 "dev:<기기 이름>"


def _make_chime(np, rate):
    """호출어 인식 효과음 '따당': 짧은 두 음(미 -> 시, 이전보다 한 옥타브 낮은 음)을 이어 붙인 16-bit 모노 PCM."""
    def note(freq, seconds, start, total):
        t = np.arange(int(total * rate)) / rate
        local = np.clip(t - start, 0, None)
        env = (t >= start) * np.minimum(1.0, local / 0.006) * np.exp(-local / (seconds / 3))
        return env * (np.sin(2 * np.pi * freq * t) + 0.2 * np.sin(4 * np.pi * freq * t))

    total = 0.38
    wave = note(329.6, 0.12, 0.0, total) + note(493.9, 0.26, 0.11, total)
    fade = int(0.03 * rate)
    wave[-fade:] *= np.linspace(1.0, 0.0, fade)       # 끝이 잘려 '딱' 소리가 나지 않게
    wave = wave / max(1e-9, np.max(np.abs(wave))) * 0.3
    return (wave * 32767).astype(np.int16).tobytes()


def _make_mute_chimes(np, rate):
    """마이크 음소거 효과음 (호출 효과음 '따당'과 구분되는 짧은 소리).

    반환: (음소거 켬 = 낮게 내려가는 두 음 '뚜-둑', 음소거 해제 = 높게 올라가는 세 음 '띠리링')
    """
    def tone(freq, length, start, total):
        t = np.arange(int(total * rate)) / rate
        local = np.clip(t - start, 0, None)
        env = (t >= start) * np.minimum(1.0, local / 0.004) * np.exp(-local / (length / 2.5))
        return env * np.sin(2 * np.pi * freq * t)

    def finish(wave):
        fade = int(0.02 * rate)
        wave[-fade:] *= np.linspace(1.0, 0.0, fade)
        wave = wave / max(1e-9, np.max(np.abs(wave))) * 0.3
        return (wave * 32767).astype(np.int16).tobytes()

    muted = finish(tone(523.3, 0.10, 0.0, 0.26) + tone(349.2, 0.14, 0.09, 0.26))
    unmuted = finish(tone(784.0, 0.07, 0.0, 0.30) + tone(1046.5, 0.07, 0.07, 0.30)
                     + tone(1318.5, 0.12, 0.14, 0.30))
    return muted, unmuted


def _make_sleep_chime(np, rate):
    """수면 진입 효과음 '도-롱-' (솔 -> 도, 부드럽게 내려가는 두 음). 호출/음소거 효과음과 구분된다."""
    total = 0.7
    t = np.arange(int(total * rate)) / rate
    wave = np.zeros_like(t)
    for freq, start, decay in ((784.0, 0.0, 0.09), (523.3, 0.18, 0.16)):
        local = np.clip(t - start, 0, None)
        env = (t >= start) * np.minimum(1.0, local / 0.02) * np.exp(-local / decay)
        wave += env * np.sin(2 * np.pi * freq * t)
    fade = int(0.05 * rate)
    wave[-fade:] *= np.linspace(1.0, 0.0, fade)
    wave = wave / max(1e-9, np.max(np.abs(wave))) * 0.25
    return (wave * 32767).astype(np.int16).tobytes()


def _is_final_turn_complete(server_content):
    if not server_content.turn_complete:
        return False
    status = getattr(server_content, "interaction_status", None)
    status = getattr(status, "value", status)
    return status not in ("IN_PROGRESS", "REQUIRES_ACTION")


class FakeBrain:
    def __init__(self, model, available_models=None):
        self.is_playing, self.level, self.mic_level = False, 0.0, 0.0
        self.events = queue.Queue()
        self.listening = False
        self.muted = False
        self.input_device, self.output_device = None, None
        self.model = model
        self.available_models = list(available_models or LIVE_MODEL_CANDIDATES)
        if model not in self.available_models:
            self.available_models.insert(0, model)

    def start(self): pass
    def close(self): pass
    def set_device_state(self, state, rgb=None, text=""): pass
    def set_audio_devices(
        self, input_device=_UNSET_AUDIO_DEVICE,
        output_device=_UNSET_AUDIO_DEVICE,
    ):
        if input_device is not _UNSET_AUDIO_DEVICE:
            self.input_device = input_device
        if output_device is not _UNSET_AUDIO_DEVICE:
            self.output_device = output_device

    def set_model(self, model):
        if model not in self.available_models:
            self.available_models.append(model)
        self.model = model

    def set_muted(self, on):
        """마이크 음소거 (가짜 모드에서는 상태만 저장)."""
        self.muted = bool(on)
        self.mic_level = 0.0

    @property
    def is_listening(self): return self.listening
    def uses_local_mic(self): return True
    def play_sleep_chime(self): pass
    def reconnect_home_assistant(self): return False
    def device_status(self): return "disabled", "", 0
    def reconnect_device(self): return False

    def set_listening(self, on):
        self.listening = on
        self.is_playing, self.level = False, 0.0

    def poll(self, _dt):
        out = []
        while True:
            try: out.append(self.events.get_nowait())
            except queue.Empty: return out


# 원격 어시스턴트(assistN)의 UI로 전달하는 이벤트 종류
FORWARDED_EVENTS = frozenset((
    "speech_start", "speech_end", "speech_cancel", "audio_start", "turn_done",
    "text", "tool", "tool_result", "ha_status", "error"))


class _TapQueue(queue.Queue):
    """이벤트 큐: 넣을 때마다 tap(item)도 호출한다 (원격 어시스턴트로 전달하기 위해)."""

    def __init__(self, tap):
        super().__init__()
        self._tap = tap

    def put(self, item, block=True, timeout=None):
        super().put(item, block, timeout)
        try:
            self._tap(item)
        except Exception:
            pass


class GeminiLiveBrain:
    IN_RATE, OUT_RATE, BLOCK = 16000, 24000, 512

    def __init__(self, api_key, model, persona: Persona, available_models=None):
        import numpy as np, sounddevice as sd          # 지연 import: FakeBrain은 불필요
        from google import genai
        from google.genai import types
        self.np, self.sd, self.types = np, sd, types
        self.client = genai.Client(
            api_key=api_key, http_options={"api_version": LIVE_API_VERSION})
        self.model = model
        self.persona = persona
        self.available_models = list(available_models or LIVE_MODEL_CANDIDATES)
        if model not in self.available_models:
            self.available_models.insert(0, model)
        self.events = _TapQueue(self._forward_event)
        self.vad_thr = float(os.getenv("VAD_THRESHOLD", "250"))      # 마이크 감도
        self.half_duplex = os.getenv("HEADPHONES") != "1"            # 스피커 에코 방지
        self._listening = False
        self.muted = False               # 이 PC 마이크만 (기기별 음소거는 _muted_devices)
        self._muted_devices = set()
        # 입력 소스("pc" 또는 "device"): 먼저 호출된 쪽이 그 대화의 마이크와 스피커를 가진다.
        self._listen_src = None          # 지금 듣고 있는 소스 (잠든 동안 None)
        self._out_src = "pc"             # 응답을 재생할 소스 (재생이 끝날 때까지 유지)
        self._pending_src = None         # 장치 버튼 클릭이 UI의 set_listening(True)로 이어질 때 쓰는 (시각, 소스, 언어)
        self._language = "en"            # 마지막으로 깨운 호출어의 언어 (세션의 이름/언어를 정한다)
        self._play, self._lock = bytearray(), threading.Lock()
        self._chime = bytearray()
        try:        # Echo 스피커로 보내는 소리 크기 (0.0~1.0, 기본 1.0)
            self._device_gain = min(1.0, max(0.0, float(
                read_env("APEX_DEVICE_VOLUME") or 1.0)))
        except ValueError:
            self._device_gain = 1.0
        self._settings = self._load_device_settings()     # 관리 권한, Echo 소리 크기
        self._admin_sent = {}            # 관리 권한 기기 이름 -> 마지막으로 보낸 상태
        self._admin_checked_at = 0.0
        try:        # Echo 마이크 입력 증폭 배율 (기본 1.0)
            self._device_mic_gain = min(16.0, max(0.1, float(
                read_env("APEX_DEVICE_MIC_GAIN") or 1.0)))
        except ValueError:
            self._device_mic_gain = 1.0
        self._chime_pcm = _make_chime(self.np, self.OUT_RATE)
        self._mute_chime_pcm, self._unmute_chime_pcm = _make_mute_chimes(
            self.np, self.OUT_RATE)
        self._sleep_chime_pcm = _make_sleep_chime(self.np, self.OUT_RATE)
        self._loop, self._mic_q = None, None
        self._in_speech, self._last_voice, self._turn_audio = False, 0.0, False
        self._voice_streak = 0
        self._voiced_blocks = 0
        self._ignore_until = collections.defaultdict(float)
        self._quiet_until = 0.0
        self.level, self.mic_level = 0.0, 0.0
        self.input_device, self.output_device = None, None
        self._audio_started = False
        self._wake_detectors = {}
        self._pre_roll = collections.defaultdict(lambda: collections.deque(maxlen=64))
        self._pre_roll_lock = threading.Lock()
        self._queue_overflow_reported = False
        self._model_change, self._shutdown = None, None
        self._stopping = threading.Event()
        self._thread = None
        self._ha_url = load_config()
        self._ha_change = None
        self._wake_evt = None
        self._ha = None                  # 앱 수명 동안 유지되는 HA MCP 클라이언트
        self._ha_tools, self._ha_context, self._ha_aliases = [], "", {}
        self._activity = 0.0
        # M5 장치(Wi-Fi 마이크/스피커) 연동
        self._device = None
        self._device_port = 0
        self._device_port = 0
        self._device_bufs = {}           # 기기 이름 -> 512샘플 블록으로 자르기 전의 입력 버퍼
        self._device_tail_until = 0.0
        self._device_sent_at = 0.0       # 장치 스피커로 마지막으로 음성을 보낸 시각
        self._device_flush = False
        self._device_state = None
        self._locations = self._load_locations()   # 기기 이름 -> 위치 (PC는 "PC")
        self._detector_factory = None
        self._spare_detector = None      # 미리 읽어 둔 호출어 인식기 (Echo 가 접속하면 넘겨 준다)

    # ---------- 외부 인터페이스 ----------
    @property
    def is_playing(self):
        # 장치로 보낸 음성은 장치 버퍼에서 잠시 더 재생되므로 꼬리 시간을 둔다.
        return len(self._play) > 0 or (
            self._device_connected and time.monotonic() < self._device_tail_until)

    @property
    def _device_connected(self):
        device = getattr(self, "_device", None)
        return device is not None and device.connected

    def _playing_on(self, source):
        """해당 소스의 스피커로 지금 응답이 재생 중인가 (반이중 에코 방지용)."""
        if source != self._out_src:
            return False
        if source != "pc":
            return len(self._play) > 0 or time.monotonic() < self._device_tail_until
        return len(self._play) > 0

    def _touch(self):
        """세션이 필요한 활동이 생겼음을 알린다 (유휴 종료 방지 + 지연 연결 트리거)."""
        self._activity = time.monotonic()
        loop, evt = self._loop, self._wake_evt
        if loop is not None and evt is not None:
            loop.call_soon_threadsafe(evt.set)

    def set_muted(self, on):
        """이 PC 마이크 음소거: 켜면 PC 마이크의 호출어 감지와 Gemini 전송을 멈춘다.
        Echo/원격 어시스턴트 같은 다른 기기는 set_device_muted 로 따로 정한다."""
        changed = bool(on) != self.muted
        self.muted = bool(on)
        self.mic_level = 0.0
        if changed:
            self._play_wake_chime(
                "pc", self._mute_chime_pcm if self.muted else self._unmute_chime_pcm)
        if self.muted:
            if (self._listen_src or "pc") == "pc":
                self._in_speech = False
                self._voice_streak = 0
            with self._pre_roll_lock:
                self._pre_roll["pc"].clear()

    # ---------- 기기별 음소거 ----------
    MUTED_STATE = {"type": "state", "state": "sleep", "color": [200, 30, 30],
                   "text": "muted"}

    def connected_devices(self):
        device = getattr(self, "_device", None)
        return list(device.device_names) if device is not None else []

    def muted_devices(self):
        return set(self._muted_devices)

    def is_listening_on(self, name):
        return self._listening and self._listen_src == DEVICE_PREFIX + name

    def is_device_muted(self, name):
        return name in self._muted_devices

    def set_device_muted(self, name, on):
        """기기(Echo, 원격 어시스턴트)의 마이크 음소거. 기기 화면도 빨갛게 바뀐다."""
        source = DEVICE_PREFIX + name
        if bool(on) != (name in self._muted_devices):
            self._play_wake_chime(
                source, self._mute_chime_pcm if on else self._unmute_chime_pcm)
        if on:
            self._muted_devices.add(name)
        else:
            self._muted_devices.discard(name)
        with self._pre_roll_lock:
            self._pre_roll.pop(source, None)
        self._device_bufs.pop(name, None)
        if on and self._listen_src == source:
            self._in_speech = False
            self._voice_streak = 0
        self.events.put(("device_mute", name, bool(on)))
        loop, device = self._loop, getattr(self, "_device", None)
        if loop is not None and device is not None and device.is_connected(name):
            message = self.MUTED_STATE if on else self._device_state
            if message:
                loop.call_soon_threadsafe(lambda: asyncio.ensure_future(
                    device.send_json(name, message)))

    def _source_muted(self, source):
        if source == "pc":
            return self.muted
        return source[len(DEVICE_PREFIX):] in self._muted_devices

    def set_listening(self, on):
        self._listening = on
        if on:
            self._touch()
            if self._listen_src is None:       # 호출어가 아닌 경로(SPACE, 장치 버튼)로 깨운 경우
                source, language = "pc", "en"      # 호출어 없이 깨우면 기본(APEX)
                pending, self._pending_src = self._pending_src, None
                if (pending is not None and time.monotonic() - pending[0] < 1.5
                        and self._device is not None
                        and self._device.is_connected(pending[1][len(DEVICE_PREFIX):])):
                    source, language = pending[1], pending[2]
                self._set_language(language)
                self._listen_src = self._out_src = source
                self._announce_source(source)
                if source != "pc":             # 장치 버튼으로 불러도 호출어처럼 효과음을 낸다
                    self._play_wake_chime(source)
        else:
            self._listen_src = None
            self._in_speech = False
            self._voice_streak = 0

    @property
    def is_listening(self):
        return self._listening

    def uses_local_mic(self):
        """지금 대화가 이 PC 마이크를 쓰는가 (장치와 대화 중이면 False)."""
        return (self._listen_src or "pc") == "pc"

    def play_sleep_chime(self):
        """대화 대기 시간이 끝나 잠들 때의 효과음. set_listening(False) 전에 불러야 대화하던 기기에서 난다."""
        self._play_wake_chime(self._listen_src or self._out_src, self._sleep_chime_pcm)

    def _source_label(self, source):
        if source.startswith(DEVICE_PREFIX):
            name = source[len(DEVICE_PREFIX):]
            device = self._device
            return name if device is not None and device.kind_of(name) == "assistant" else "Echo"
        return SOURCE_LABELS.get(source, source)

    def _active_device_name(self):
        """지금 대화 중인 장치의 이름 (PC가 대화 중이면 None)."""
        for source in (self._listen_src, self._out_src):
            if source and source.startswith(DEVICE_PREFIX):
                return source[len(DEVICE_PREFIX):]
        return None

    def _forward_event(self, event):
        """원격 어시스턴트와 대화 중이면 UI 이벤트를 그 어시스턴트에도 보낸다."""
        device, loop = getattr(self, "_device", None), getattr(self, "_loop", None)
        if device is None or loop is None or event[0] not in FORWARDED_EVENTS:
            return
        name = self._active_device_name()
        if name is None or device.kind_of(name) != "assistant":
            return
        message = {"type": "event", "event": list(event)}
        loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(device.send_json(name, message)))

    def _device_hello_extra(self):
        return {"model": self.model, "models": list(self.available_models)}

    def _device_on_command(self, name, command, value):
        """원격 어시스턴트 설정 화면의 명령 (모델 변경, Home Assistant 재접속)."""
        if command == "set_model" and isinstance(value, str):
            self.set_model(value)
        elif command == "reconnect_ha":
            self.reconnect_home_assistant()
        elif command == "admin" and self.is_admin(name) and isinstance(value, dict):
            self._run_admin_command(value)

    # ---------- 관리 권한 (A 모드에서 원격 어시스턴트에 부여) / Echo 소리 크기 ----------
    def _load_device_settings(self):
        try:
            with open(DEVICE_SETTINGS_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        admins = data.get("admins")
        settings = {"admins": [str(n) for n in admins] if isinstance(admins, list) else []}
        for key, default in (("voice", round(self._device_gain * 100)),
                             ("alert", ECHO_ALERT_DEFAULT)):
            try:
                settings[key] = min(100, max(0, int(data.get(key, default))))
            except (TypeError, ValueError):
                settings[key] = default
        return settings

    def _save_device_settings(self):
        try:
            with open(DEVICE_SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self._settings, f, ensure_ascii=False, indent=2)
        except OSError as e:
            self.events.put(("error", f"기기 설정 저장 실패: {e}"))

    def is_admin(self, name):
        return name in self._settings["admins"]

    def set_admin(self, name, on):
        admins = [n for n in self._settings["admins"] if n != name]
        self._settings["admins"] = admins + [name] if on else admins
        self._save_device_settings()

    def admin_entries(self):
        """[(이름, 권한 있음, 접속 중)]: 접속한 원격 어시스턴트와 권한을 준 적 있는 기기."""
        device = self._device
        online = [n for n in (device.device_names if device is not None else [])
                  if device.kind_of(n) == "assistant"]
        names = online + [n for n in self._settings["admins"] if n not in online]
        return [(n, self.is_admin(n), n in online) for n in names]

    def echo_volumes(self):
        return {"alert": self._settings["alert"], "voice": self._settings["voice"]}

    def set_echo_volume(self, kind, value):
        """kind 는 "alert"(알림음) 또는 "voice"(목소리), value 는 0~100."""
        if kind not in ("alert", "voice"):
            return
        try:
            value = min(100, max(0, int(value)))
        except (TypeError, ValueError):
            return
        if value == self._settings[kind]:
            return
        self._settings[kind] = value
        self._save_device_settings()
        if kind == "alert":         # 바꾼 크기를 바로 들어 볼 수 있게 효과음을 낸다
            device = self._device
            for name in (device.device_names if device is not None else []):
                source = DEVICE_PREFIX + name
                if (device.kind_of(name) != "assistant" and name not in self._muted_devices
                        and not self._playing_on(source)):
                    self._play_wake_chime(source)

    def admin_snapshot(self):
        """관리 권한이 있는 원격 어시스턴트의 설정 화면에 보낼 전체 기기 상태."""
        mutes = [["", "서버 PC 마이크", self.muted]] + [
            [n, n, n in self._muted_devices] for n in sorted(self.connected_devices())]
        return {"mutes": mutes, "locations": [list(e) for e in self.location_entries()],
                "volumes": self.echo_volumes()}

    def _run_admin_command(self, value):
        action = value.get("action")
        if action == "mute":
            name, on = str(value.get("target", "")), bool(value.get("on"))
            if not name:            # 서버 PC 마이크는 A 모드 화면도 함께 바뀌어야 한다
                self.events.put(("admin_mute_pc", on))
            elif name in self.connected_devices():
                self.set_device_muted(name, on)
        elif action == "location":
            name = str(value.get("name", ""))[:40]
            if name:
                self.set_location(name, str(value.get("place", "")))
        elif action == "volume":
            self.set_echo_volume(value.get("kind"), value.get("value"))
        elif action == "reconnect":
            self.reconnect_device()

    async def _sync_admins(self):
        """관리 권한 기기에 바뀐 상태를 보낸다. 권한이 회수되면 None 을 보낸다."""
        device = self._device
        for name in device.device_names:
            if device.kind_of(name) != "assistant":
                continue
            state = self.admin_snapshot() if self.is_admin(name) else None
            if state == self._admin_sent.get(name):
                continue
            self._admin_sent[name] = state
            await device.send_json(name, {"type": "admin", "state": state})

    # ---------- 기기 위치 ----------
    @staticmethod
    def _load_locations():
        try:
            with open(LOCATIONS_PATH, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        return {str(k)[:40]: str(v)[:40] for k, v in data.items()
                if isinstance(data, dict) and str(v).strip()}

    def get_location(self, name):
        """기기의 위치. 저장된 값이 없으면 기본값(PC: 침실, 그 밖: 거실)."""
        return self._locations.get(name) or DEFAULT_LOCATIONS["pc" if name == "PC" else "device"]

    def set_location(self, name, place):
        """기기 위치를 저장한다 (빈 값이면 기본값으로). 저장된 위치를 돌려주고, 실패하면 None."""
        place = " ".join(str(place).split())[:40]
        previous = dict(self._locations)
        if place and place != DEFAULT_LOCATIONS["pc" if name == "PC" else "device"]:
            self._locations[name] = place
        else:
            self._locations.pop(name, None)
        try:
            with open(LOCATIONS_PATH, "w", encoding="utf-8") as f:
                json.dump(self._locations, f, ensure_ascii=False, indent=2)
        except OSError as e:
            self._locations = previous
            self.events.put(("error", f"위치 저장 실패: {e}"))
            return None
        return self.get_location(name)

    def location_entries(self):
        """설정 화면용 목록: [(이름, 위치, 접속 중인가, 종류)] — PC, 접속한 기기, 예전에 저장한 기기 순."""
        device = self._device
        online = device.device_names if device is not None else []
        names = ["PC"] + online + [
            n for n in self._locations if n != "PC" and n not in online]
        entries = []
        for name in names:
            if name == "PC":
                kind = ""
            elif device is not None and device.is_connected(name):
                kind = "" if device.kind_of(name) == "assistant" else "Echo"
            else:
                kind = ""
            entries.append((name, self.get_location(name), name == "PC" or name in online, kind))
        return entries

    def _set_language(self, language):
        """이어지는 음성이 어느 호출어의 대화인지 입력 큐에 순서대로 표시한다."""
        loop = self._loop
        if loop is not None and self._mic_q is not None:
            loop.call_soon_threadsafe(self._enqueue, ("language", language))

    def _announce_source(self, source):
        """이번 발화를 보낸 기기를 모델에 알려 기본 제어 구역을 정하게 한다."""
        loop = self._loop
        if loop is None or self._mic_q is None:
            return
        name = "PC" if source == "pc" else source[len(DEVICE_PREFIX):]
        place = self.get_location(name)
        near = AREA_NAMES.get(place, place)
        others = [label for key, label in AREA_NAMES.items() if key != place]
        other = f"the {others[0]}" if place in AREA_NAMES and others else "other areas"
        note = (
            f"[context: this request comes from the {self._source_label(source)} "
            f"device located in the {near}. For Home Assistant control, default to "
            f"devices in the {near} only. Control {other} too only if the user "
            f"explicitly names it or asks for everywhere/all rooms.]")
        loop.call_soon_threadsafe(self._enqueue, ("context", note))

    def poll(self, dt):
        out = []
        while True:
            try: out.append(self.events.get_nowait())
            except queue.Empty: return out

    def start(self):
        model_path = os.getenv("APEX_MODEL_PATH") or os.path.join(
            MODELS_DIR, "vosk-model-small-en-us-0.15")
        korean_model_path = os.getenv("APEX_KO_MODEL_PATH") or os.path.join(
            MODELS_DIR, "vosk-model-small-ko-0.22")
        try:
            from common.wakeword import WakeWordDetector

            def make_detector(source):
                # 소스마다 인식기가 따로 있어야 두 마이크 음성이 한 인식기에서 섞이지 않는다.
                return WakeWordDetector(
                    model_path,
                    lambda *args, _s=source, **kwargs: self._on_wake_word(
                        *args, source=_s, **kwargs),
                    lambda message: self.events.put(("error", message)),
                    wake_word=self.persona.wake_word,
                    korean_model_path=korean_model_path,
                    korean_name=self.persona.korean_name)

            self._detector_factory = make_detector
            self._wake_detectors["pc"] = make_detector("pc")
            if read_env("APEX_DEVICE_TOKEN"):
                # Echo 는 서버에서 호출어를 감지한다: 접속 지연이 없게 인식기를 하나 미리 읽어 둔다.
                self._spare_detector = make_detector("spare")
            names = self.persona.wake_word
            if self._wake_detectors["pc"].korean_enabled:
                names += f" / {self.persona.korean_name}"
            self.events.put(("status", f"로컬 웨이크워드 감지 준비됨: {names}"))
        except (ImportError, FileNotFoundError, RuntimeError) as e:
            self.events.put(("error", f"로컬 웨이크워드 사용 불가: {e} (SPACE 키는 계속 사용할 수 있습니다)"))
        self._audio_started = True
        self._open_audio_streams()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self._thread.start()

    def set_audio_devices(
        self, input_device=_UNSET_AUDIO_DEVICE,
        output_device=_UNSET_AUDIO_DEVICE,
    ):
        changed = False
        if (input_device is not _UNSET_AUDIO_DEVICE
                and input_device != self.input_device):
            self.input_device = input_device
            changed = True
        if (output_device is not _UNSET_AUDIO_DEVICE
                and output_device != self.output_device):
            self.output_device = output_device
            changed = True
        if changed and self._audio_started:
            self._open_audio_streams()

    def set_model(self, model):
        if model not in self.available_models:
            self.events.put(("error", f"Live 모델 목록에 없는 모델입니다: {model}"))
            return
        if model == self.model:
            return
        self.model = model
        with self._lock:
            self._play.clear()
        try:
            save_persona_model(model)
        except (OSError, ValueError) as e:
            self.events.put(("error", f"persona.json 모델 저장 실패: {e}"))
        self.events.put(("status", f"Live 모델 변경 중: {model}"))
        if self._loop is not None and self._model_change is not None:
            self._loop.call_soon_threadsafe(self._model_change.set)

    def set_home_assistant_config(self, url):
        self._ha_url = url
        if self._loop is not None and self._ha_change is not None:
            self._loop.call_soon_threadsafe(self._ha_change.set)

    def reconnect_home_assistant(self):
        """저장된 주소로 Home Assistant에 다시 접속한다. 주소가 없으면 False."""
        if not self._ha_url:
            return False
        if self._loop is not None and self._ha_change is not None:
            self._loop.call_soon_threadsafe(self._ha_change.set)
        return True

    def device_status(self):
        """장치 연결 상태: (상태 코드, 연결된 기기 이름들, 포트).

        상태 코드: "disabled"(토큰 없음) | "error"(포트 열기 실패/서버 미시작)
                   | "waiting"(장치 대기 중) | "connected"
        """
        device = self._device
        if device is None:
            return ("disabled" if not read_env("APEX_DEVICE_TOKEN") else "error",
                    "", self._device_port)
        if device.connected:
            return "connected", ", ".join(device.device_names), device.port
        return ("waiting" if device.listening else "error"), "", device.port

    def reconnect_device(self):
        """장치 연결을 새로 맺는다: 서버가 죽었으면 다시 열고, 연결돼 있으면 모두 끊어 재접속시킨다."""
        if not read_env("APEX_DEVICE_TOKEN") or self._loop is None:
            return False
        self._loop.call_soon_threadsafe(self._reconnect_device_async)
        return True

    def _reconnect_device_async(self):
        device = self._device
        if device is None or not device.listening:
            for task in getattr(self, "_device_tasks", []):
                task.cancel()
            self._device = None
            self._start_device_server()
        else:
            asyncio.ensure_future(device.disconnect())

    def _open_audio_streams(self):
        self.close_audio_streams()
        input_stream = output_stream = None
        try:
            input_stream = self.sd.RawInputStream(
                device=self.input_device, samplerate=self.IN_RATE, channels=1, dtype="int16",
                blocksize=self.BLOCK, callback=self._on_mic)
            output_stream = self.sd.RawOutputStream(
                device=self.output_device, samplerate=self.OUT_RATE, channels=1, dtype="int16",
                blocksize=1024, callback=self._on_out)
            input_stream.start()
            output_stream.start()
            self._in, self._out = input_stream, output_stream
            self.events.put(("status", "마이크/스피커 스트림 준비됨"))
        except self.sd.PortAudioError as e:
            for stream in (input_stream, output_stream):
                if stream:
                    try:
                        stream.stop()
                    except self.sd.PortAudioError:
                        pass
                    stream.close()
            self._in = self._out = None
            self.events.put(("error", f"오디오 장치 열기 실패: {e}"))

    def close_audio_streams(self):
        for attr in ("_in", "_out"):
            stream = getattr(self, attr, None)
            if stream:
                try:
                    stream.stop()
                except self.sd.PortAudioError as e:
                    self.events.put(("error", f"오디오 스트림 정지 실패: {e}"))
                stream.close()
                setattr(self, attr, None)

    def close(self):
        self._stopping.set()
        if self._loop is not None and self._shutdown is not None:
            self._loop.call_soon_threadsafe(self._shutdown.set)
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._audio_started = False
        self.close_audio_streams()
        detectors = list(self._wake_detectors.values())
        if self._spare_detector is not None:
            detectors.append(self._spare_detector)
        for detector in detectors:
            detector.close()
        self.client.close()

    # ---------- 장치: Echo / 원격 어시스턴트 (asyncio 스레드) ----------
    def _start_device_server(self):
        token = read_env("APEX_DEVICE_TOKEN")
        if not token:
            return          # 토큰이 없으면 서버를 열지 않는다
        from m5echo.device_server import DeviceServer

        try:
            port = int(read_env("APEX_DEVICE_PORT") or 8766)
        except ValueError:
            port = 8766
        self._device_port = port
        self._device = DeviceServer(
            token, port, self._device_on_audio, self._device_on_button,
            self._device_on_connection,
            lambda message: self.events.put(("error", message)),
            on_command=self._device_on_command,
            hello_extra=self._device_hello_extra)
        self._device_tasks = [
            asyncio.ensure_future(self._device.run()),
            asyncio.ensure_future(self._device_pump()),
        ]
        self.events.put(("status", f"장치 대기 중 (포트 {port})"))

    def _device_on_audio(self, name, data):
        """장치 마이크 음성(16 kHz, 16-bit)을 PC 마이크와 같은 512샘플 블록으로 처리."""
        step = self.BLOCK * 2
        if self._device_mic_gain != 1.0 and len(data) >= 2:
            np = self.np
            samples = np.frombuffer(data[:len(data) & ~1], dtype=np.int16).astype(np.float32)
            data = np.clip(samples * self._device_mic_gain, -32768, 32767).astype(
                np.int16).tobytes()
        buffer = self._device_bufs.setdefault(name, bytearray())
        buffer += data
        while len(buffer) >= step:
            frame = bytes(buffer[:step])
            del buffer[:step]
            self._handle_mic(DEVICE_PREFIX + name, frame, self.BLOCK)

    def _device_on_button(self, name, action, wake=""):
        source = DEVICE_PREFIX + name
        muted = name in self._muted_devices
        language = "en"
        if action == "hold":
            if not muted and self._out_src == source and self._playing_on(source):
                # 길게 누르기: 이 장치로 재생 중인 응답 중단
                with self._lock:
                    self._play.clear()
                self._device_flush = True
            else:
                # 재생 중이 아니면 길게 누르기로 음소거 토글
                self.set_device_muted(name, not muted)
                return
        else:
            if muted:
                return                  # 음소거 중에는 호출을 받지 않는다 (해제: 길게 누르기)
            if self._listen_src not in (None, source) or (
                    self._out_src not in ("pc", source) and self.is_playing):
                self._notify_busy(name)         # 다른 기기가 대화 중이면 이 호출은 받지 않는다
                return
            # 이어지는 set_listening(True)는 이 장치 쪽. 원격 어시스턴트는 호출어도 보낸다.
            # 호출어 없이 누른 Echo 버튼은 춘식이(한국어)를 부른다.
            echo = self._device is None or self._device.kind_of(name) != "assistant"
            korean = wake == self.persona.korean_name if wake else echo
            language = "ko" if korean and self.persona.korean_name else "en"
            self._pending_src = (time.monotonic(), source, language)
        self.events.put(("button", action, wake, language))

    def _notify_busy(self, name):
        loop, device = self._loop, self._device
        if loop is None or device is None:
            return
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(
            device.send_json(name, {"type": "busy"})))

    def _make_device_detector(self, name):
        source = DEVICE_PREFIX + name
        callback = lambda *args, _s=source, **kwargs: self._on_wake_word(
            *args, source=_s, **kwargs)
        detector = self._spare_detector
        if detector is not None:
            self._spare_detector = None
            detector.set_on_wake(callback)
            return detector
        if self._detector_factory is not None:
            return self._detector_factory(source)
        return None

    def _device_on_connection(self, connected, name):
        source = DEVICE_PREFIX + name
        self._device_bufs.pop(name, None)
        self._admin_sent.pop(name, None)
        with self._pre_roll_lock:
            self._pre_roll.pop(source, None)
        if connected:
            assistant = self._device.kind_of(name) == "assistant"
            if not assistant and source not in self._wake_detectors:
                try:        # Echo 는 서버에서 호출어를 감지한다 (원격 어시스턴트는 자기 PC에서 감지)
                    detector = self._make_device_detector(name)
                except Exception as e:
                    detector = None
                    self.events.put(("error", f"{name} 호출어 감지 준비 실패: {e}"))
                if detector is not None:
                    self._wake_detectors[source] = detector
            self.events.put((
                "status",
                f"{'원격 어시스턴트' if assistant else 'M5 장치'} 연결됨: {name} "
                f"(현재 {len(self._device.device_names)}대 · 먼저 부른 기기가 대화를 가짐)"))
            state = self.MUTED_STATE if name in self._muted_devices else self._device_state
            if state:
                asyncio.ensure_future(self._device.send_json(name, state))
        else:
            if self._out_src == source:
                with self._lock:
                    self._play.clear()
                self._out_src = "pc"
            if self._listen_src == source:      # 대화 중 장치가 끊기면 PC 마이크로 이어간다
                self._listen_src = "pc"
            self.level = 0.0
            self.events.put(("status", f"장치 연결 끊김: {name}"))

    async def _device_pump(self):
        """Gemini 음성을 장치로 실시간 속도에 맞춰 보낸다 (장치 버퍼 오버플로 방지)."""
        due, last = 0.0, time.monotonic()
        burst_cap = 0.2 * self.OUT_RATE * 2        # 시작 시 최대 0.2초 분량을 한꺼번에
        while True:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            if self._device_connected and now - self._admin_checked_at > 0.5:
                self._admin_checked_at = now
                await self._sync_admins()
            due = min(due + (now - last) * self.OUT_RATE * 2, burst_cap)
            last = now
            source = self._out_src
            name = source[len(DEVICE_PREFIX):] if source.startswith(DEVICE_PREFIX) else None
            if name is None or not self._device_connected:
                due = 0.0
                if self._device_flush and self._device_connected:
                    self._device_flush = False
                    await self._device.broadcast_json({"type": "flush"})
                continue
            if self._device_flush:
                self._device_flush = False
                due = 0.0
                await self._device.send_json(name, {"type": "flush"})
            count = int(due) & ~1
            with self._lock:
                chunk = bytes(self._play[:count])
                del self._play[:count]
            if not chunk:
                self.level = 0.0
                continue
            due -= len(chunk)
            # 잠시 쉬었다 말하기 시작하면 Echo 스피커가 꺼져 있으므로 무음을 앞에 붙인다.
            lead = self._device_lead_in(name) if now - self._device_sent_at > 0.3 else b""
            self._device_sent_at = now
            self._device_tail_until = now + 0.4 + DEVICE_LEAD_IN_SECONDS
            self._ignore_until[source] = now + PLAYBACK_MUTE_SECONDS
            self.level = min(1.0, self._rms(chunk) / 8000)
            await self._send_device_pcm(name, lead + self._scale_for_device(name, chunk))

    def _device_lead_in(self, name):
        """Echo 용 앞 무음. 원격 어시스턴트(PC)는 스피커가 늘 켜져 있어 필요 없다."""
        if self._device.kind_of(name) == "assistant":
            return b""
        return bytes(int(DEVICE_LEAD_IN_SECONDS * self.OUT_RATE) * 2)

    async def _send_device_pcm(self, name, pcm):
        for start in range(0, len(pcm), DEVICE_MAX_MESSAGE_BYTES):
            await self._device.send_audio(name, pcm[start:start + DEVICE_MAX_MESSAGE_BYTES])

    def set_device_state(self, state, rgb=None, text=""):
        """UI 상태(sleep/wake/listen/think/speak/error)를 장치에 알린다 (화면이 있는 장치용)."""
        message = {"type": "state", "state": state, "text": text}
        if rgb is not None:
            message["color"] = [int(c) for c in rgb]
        if message == self._device_state:
            return
        self._device_state = message
        loop = self._loop
        if loop is not None and self._device_connected:
            async def send_state():
                for device_name in self._device.device_names:
                    if device_name not in self._muted_devices:    # 음소거 기기는 빨간 화면 유지
                        await self._device.send_json(device_name, message)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(send_state()))

    # ---------- 오디오 콜백 (PortAudio 스레드) ----------
    def _rms(self, data):
        samples = self.np.frombuffer(data, dtype=self.np.int16).astype(self.np.float32)
        return float(self.np.sqrt(self.np.mean(samples ** 2))) if samples.size else 0.0

    def _on_mic(self, indata, frames, t, status):
        self._handle_mic("pc", indata, frames)

    def _handle_mic(self, source, indata, frames):
        """PC 마이크("pc")와 장치 마이크("device")의 입력을 공통으로 처리한다."""
        if self._source_muted(source):  # 음소거된 소스(PC 마이크 / 특정 기기)는 처리·전송하지 않는다
            if source == (self._listen_src or "pc"):
                self.mic_level = 0.0
                self._in_speech = False
                self._voice_streak = 0
            return
        data = bytes(indata)
        now = time.monotonic()
        captured_at = now - frames / self.IN_RATE
        rms = self._rms(data)
        active = (self._listen_src or "pc") if self._listening else None
        if source == (active or "pc"):
            self.mic_level = min(1.0, rms / 8000)
        if active is not None and active != source:
            return      # 다른 소스와 대화 중이면 이 마이크는 무시한다 (Gemini 세션은 하나)
        if self.half_duplex and (
                self._playing_on(source) or now < self._ignore_until[source]):
            self._in_speech = False
            self._voice_streak = 0
            with self._pre_roll_lock:
                self._pre_roll[source].clear()
            return
        with self._pre_roll_lock:
            self._pre_roll[source].append((captured_at, data))
        if not self._listening:
            detector = self._wake_detectors.get(source)
            if detector is not None:
                detector.submit(data, captured_at)
            self._in_speech = False
            self._voice_streak = 0
            return
        if self._loop is None or now < self._quiet_until:
            self._in_speech = False
            self._voice_streak = 0
            return
        if rms > self.vad_thr:
            self._last_voice = now
            if self._in_speech:
                self._voiced_blocks += 1
                self._loop.call_soon_threadsafe(self._enqueue, data)
            else:
                self._voice_streak += 1
                if self._voice_streak >= VOICE_START_BLOCKS:
                    self._voice_streak = 0
                    self._in_speech = True
                    self._voiced_blocks = VOICE_START_BLOCKS
                    self.events.put(("speech_start",))
                    with self._pre_roll_lock:
                        recent_audio = list(self._pre_roll[source])[-6:]
                    for _, buffered_chunk in recent_audio:
                        self._loop.call_soon_threadsafe(
                            self._enqueue, buffered_chunk)
        elif self._in_speech:
            self._voice_streak = 0
            self._loop.call_soon_threadsafe(self._enqueue, data)
            if now - self._last_voice > 0.8:
                self._in_speech = False
                if self._voiced_blocks < MIN_SPEECH_BLOCKS:
                    # 너무 짧은 소리: 발화가 아니므로 응답을 기다리지 않는다.
                    self.events.put(("speech_cancel",))
                else:
                    self.events.put(("speech_end",))
                    self._quiet_until = now + POST_SPEECH_QUIET_SECONDS
                    self._loop.call_soon_threadsafe(self._enqueue_audio_end)
        else:
            self._voice_streak = 0

    def _on_wake_word(self, phrase, wake_ended_at=None, wake_started_at=None,
                      language="en", source="pc"):
        loop = self._loop
        if loop is None or self._listening:
            return
        with self._pre_roll_lock:
            buffered_audio = list(self._pre_roll[source])
            self._pre_roll[source].clear()
        wake_ended_at = time.monotonic() if wake_ended_at is None else wake_ended_at
        # 영어 호출어(APEX)는 Gemini 로 보내지 않고 잘라낸다. 한국어 이름(춘식)은
        # Gemini 가 듣고 한국어로 전환하도록 호출어 자체도 함께 보낸다.
        cut_at = wake_ended_at
        if language == "ko" and wake_started_at is not None:
            cut_at = wake_started_at
        followup_audio = []
        voiced_streak = 0
        has_followup_speech = False
        last_voice = cut_at
        for captured_at, chunk in buffered_audio:
            sample_offset = max(
                0, int((cut_at - captured_at) * self.IN_RATE))
            chunk = chunk[min(len(chunk), sample_offset * 2):]
            if not chunk:
                continue
            followup_audio.append(chunk)
            if self._rms(chunk) > self.vad_thr:
                voiced_streak += 1
                if voiced_streak >= VOICE_START_BLOCKS:
                    has_followup_speech = True
                last_voice = captured_at + sample_offset / self.IN_RATE + (
                    len(chunk) / (2 * self.IN_RATE))
            else:
                voiced_streak = 0
        self._listen_src = self._out_src = source
        self._listening = True
        self._quiet_until = 0.0
        self._play_wake_chime(source)
        self._set_language(language)
        self._announce_source(source)
        self._in_speech = has_followup_speech
        self._voiced_blocks = MIN_SPEECH_BLOCKS if has_followup_speech else 0
        self._voice_streak = 0
        if self._in_speech:
            self._last_voice = last_voice
            for chunk in followup_audio:
                loop.call_soon_threadsafe(self._enqueue, chunk)
        # UI 표시용: 인식된 문장이 아니라 설정된 호출어 이름을 보낸다.
        self.events.put(("wake_word", self.persona.korean_name if language == "ko"
                         else self.persona.wake_word))

    def _enqueue(self, data):
        try:
            self._mic_q.put_nowait(data)
        except asyncio.QueueFull:
            if not self._queue_overflow_reported:
                self._queue_overflow_reported = True
                self.events.put(("error", "Gemini 입력 오디오 큐가 가득 찼습니다."))

    def _enqueue_audio_end(self):
        try:
            self._mic_q.put_nowait(None)
        except asyncio.QueueFull:
            self.events.put(("error", "Gemini 오디오 턴 종료 신호를 큐에 넣지 못했습니다."))

    def _on_out(self, outdata, frames, t, status):
        n = frames * 2
        if self._out_src != "pc":           # 이 응답은 장치 스피커로 간다 (_device_pump)
            outdata[:n] = b"\x00" * n
            return
        with self._lock:
            chunk = bytes(self._play[:n]); del self._play[:n]
            chime = bytes(self._chime[:n]); del self._chime[:n]
        if chunk:
            self._ignore_until["pc"] = time.monotonic() + PLAYBACK_MUTE_SECONDS
        if chunk:
            a = self.np.frombuffer(chunk, dtype=self.np.int16).astype(self.np.float32)
            self.level = min(1.0, float(self.np.sqrt(self.np.mean(a ** 2))) / 8000)
        else:
            self.level = 0.0
        if chime:      # 호출 효과음은 응답 음성 위에 섞어서 재생한다
            np = self.np
            mixed = (np.frombuffer(chunk.ljust(n, b"\x00"), dtype=np.int16).astype(np.int32)
                     + np.frombuffer(chime.ljust(n, b"\x00"), dtype=np.int16).astype(np.int32))
            chunk = np.clip(mixed, -32768, 32767).astype(np.int16).tobytes()
        outdata[:len(chunk)] = chunk
        if len(chunk) < n:
            outdata[len(chunk):] = b"\x00" * (n - len(chunk))

    def _scale_for_device(self, name, pcm, alert=False):
        """장치로 보내는 16-bit PCM 의 크기 조절. Echo 는 설정 화면의 알림음/목소리 크기를,
        원격 어시스턴트는 APEX_DEVICE_VOLUME 을 쓴다."""
        if self._device.kind_of(name) == "assistant":
            gain = self._device_gain
        elif alert:
            gain = self._settings["alert"] / 100 * ECHO_ALERT_MAX_GAIN
        else:
            gain = self._settings["voice"] / 100
        if gain == 1.0 or not pcm:
            return pcm
        samples = self.np.frombuffer(pcm, dtype=self.np.int16).astype(self.np.float32) * gain
        return self.np.clip(samples, -32768, 32767).astype(self.np.int16).tobytes()

    def _play_wake_chime(self, source, pcm=None):
        """호출어를 인식하면 '따당' 소리를 해당 소스의 스피커로 낸다 (pcm 을 주면 그 소리를 낸다)."""
        pcm = pcm or self._chime_pcm
        seconds = len(pcm) / (2 * self.OUT_RATE)
        # 효과음이 마이크로 들어가 발화로 오인되지 않도록 재생 시간 동안만 마이크를 막는다.
        self._ignore_until[source] = time.monotonic() + seconds + 0.25
        if source != "pc":
            loop = self._loop
            name = source[len(DEVICE_PREFIX):]
            if loop is None or self._device is None or not self._device.is_connected(name):
                return
            lead = self._device_lead_in(name)
            self._ignore_until[source] += len(lead) / (2 * self.OUT_RATE)
            data = lead + self._scale_for_device(name, pcm, alert=True)
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._send_device_pcm(name, data)))
        else:
            with self._lock:
                self._chime += pcm

    # ---------- Live API (asyncio 스레드) ----------
    async def _main(self):
        try:
            await self._main_loop()
        finally:
            if self._ha is not None:
                try:
                    await self._ha.close()
                except Exception:
                    pass
                self._ha = None

    async def _main_loop(self):
        loop = asyncio.get_running_loop()
        self._mic_q = asyncio.Queue(maxsize=200)
        self._model_change = asyncio.Event()
        self._shutdown = asyncio.Event()
        self._ha_change = asyncio.Event()
        self._wake_evt = asyncio.Event()
        self._loop = loop
        self._start_device_server()
        retry_delay = 3
        self._load_ha_cache()
        self._ha_change.set()            # 시작 시 한 번 HA 를 불러온다
        while not self._stopping.is_set():
            try:
                # HA 는 시작 시 / 설정 변경 시 / 도구 호출 오류 시에만 다시 불러온다 (Gemini 와 무관).
                if self._ha_change.is_set():
                    self._ha_change.clear()
                    await self._ha_connect()
                # 지연 연결: 호출어 등 실제 필요가 생길 때만 Live 세션을 연다.
                if not (self._listening or not self._mic_q.empty()):
                    self.events.put(("status", "대기 중 (호출어를 기다리는 중 · Live 세션 닫힘)"))
                    self._wake_evt.clear()
                    waiters = [asyncio.create_task(self._wake_evt.wait()),
                               asyncio.create_task(self._ha_change.wait()),
                               asyncio.create_task(self._shutdown.wait())]
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                    for w in waiters:
                        w.cancel()
                    if self._shutdown.is_set():
                        return
                    continue
                model, language = self.model, self._language
                config = live_session_config(
                    model, self.persona,
                    self._ha_tools, self._ha_context, language)
                reconnect = False
                async with self.client.aio.live.connect(model=model, config=config) as session:
                    self.events.put(("status", f"Gemini Live 연결됨 ({model})"))
                    retry_delay = 3
                    self._activity = time.monotonic()
                    tasks = [
                        asyncio.create_task(self._send(session, language)),
                        asyncio.create_task(self._recv(session)),
                        asyncio.create_task(self._model_change.wait()),
                        asyncio.create_task(self._shutdown.wait()),
                        asyncio.create_task(self._ha_change.wait()),
                        asyncio.create_task(self._idle_watch()),
                    ]
                    try:
                        done, _ = await asyncio.wait(
                            tasks, return_when=asyncio.FIRST_COMPLETED)
                        if tasks[2] in done or tasks[4] in done:
                            reconnect = True        # 모델 변경 / HA 목록 갱신 → 세션 재설정
                        elif tasks[3] not in done:
                            for task in done:
                                task.result()
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                if self._shutdown.is_set():
                    return
                if reconnect:
                    self._model_change.clear()
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if "1008" in repr(e) and "inactivity" in repr(e).lower():
                    # 입력이 없어 서버가 닫은 정상 상황: 오류/재연결 없이 필요할 때 다시 연다.
                    self.events.put(("status", "유휴로 Live 세션 종료 (필요할 때 다시 연결)"))
                    continue
                hint = ""
                if "404" in repr(e):
                    hint = (" | 확인: Live API는 v1beta WebSocket 엔드포인트를 사용합니다. "
                            "모델 접근 권한과 persona.json의 agent.model 설정도 확인하세요.")
                self.events.put(("error", f"Live 연결 오류: {e!r} ({retry_delay}초 후 재연결){hint}"))
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=retry_delay)
                except asyncio.TimeoutError:
                    pass
                retry_delay = min(retry_delay * 2, 60)   # 지수 백오프로 API 호출 낭비 방지

    def _load_ha_cache(self):
        try:
            with open(HA_CACHE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("url") == self._ha_url:
                self._ha_tools = data.get("tools", [])
                self._ha_context = data.get("context", "")
                self._ha_aliases = data.get("aliases", {})
        except (OSError, ValueError):
            pass

    def _save_ha_cache(self):
        try:
            tmp = HA_CACHE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"url": self._ha_url, "tools": self._ha_tools,
                           "context": self._ha_context,
                           "aliases": self._ha_aliases}, f, ensure_ascii=False)
            os.replace(tmp, HA_CACHE_PATH)
        except OSError:
            pass

    async def _ha_connect(self):
        """HA MCP 에 (다시) 접속해 도구/기기 목록을 갱신하고 캐시에 저장한다.
        실패해도 이전(캐시) 목록은 유지한다. Gemini 세션과는 독립적이다."""
        old, self._ha = self._ha, None
        if old is not None:
            try:
                await old.close()
            except Exception:
                pass
        if not self._ha_url:
            self.events.put(("ha_status", "설정하려면 H 키", False))
            return False
        client = HomeAssistantMCP(
            self._ha_url,
            lambda message: self.events.put(("ha_status", message, False)))
        try:
            await client.connect()
        except Exception as e:
            await client.close()
            self.events.put(("ha_status", f"MCP 연결 실패: {e}", True))
            return False
        self._ha = client
        self._ha_tools = client.gemini_tools
        self._ha_aliases = client.tool_aliases
        if client.home_assistant_context:
            self._ha_context = client.home_assistant_context   # 실패 시 이전 목록 유지
        self._save_ha_cache()
        self.events.put((
            "ha_status",
            f"연결됨 ({len(client.gemini_tools)}개 도구)"
            + (" · 기기/영역 목록 준비됨" if client.home_assistant_context
               else f" · 초기 목록 오류: {client.inventory_error}"),
            bool(client.inventory_error)))
        return True

    IDLE_CLOSE_SECONDS = 25

    async def _idle_watch(self):
        """대화/입력/재생이 없으면 Live 세션을 스스로 닫는다 (서버 1008 유휴 종료 전에)."""
        while True:
            await asyncio.sleep(5)
            busy = (self._listening or self._turn_audio or len(self._play) > 0
                    or not self._mic_q.empty())
            if busy:
                self._activity = time.monotonic()
            elif time.monotonic() - self._activity > self.IDLE_CLOSE_SECONDS:
                return

    async def _send(self, session, language):
        while True:
            chunk = await self._mic_q.get()
            if self._queue_overflow_reported and (
                    self._mic_q.qsize() < self._mic_q.maxsize // 2):
                self._queue_overflow_reported = False
            if chunk is None:
                await session.send_realtime_input(audio_stream_end=True)
                continue
            if isinstance(chunk, tuple) and chunk[0] == "language":
                self._language = chunk[1]
                if chunk[1] == language:
                    continue
                # 다른 호출어: 이전 이름/언어/대화가 섞이지 않게 새 세션을 연다.
                # 뒤에 쌓인 음성은 큐에 남아 새 세션으로 간다.
                self._turn_audio = False
                return
            if isinstance(chunk, tuple) and chunk[0] == "context":
                try:
                    await session.send_client_content(
                        turns=self.types.Content(
                            role="user",
                            parts=[self.types.Part(text=chunk[1])]),
                        turn_complete=False)
                except Exception as e:
                    self.events.put(("error", f"기기 컨텍스트 전송 실패: {e!r}"))
                continue
            await session.send_realtime_input(
                audio=self.types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))

    async def _web_search(self, query):
        """뉴스/웹 검색: ddgs(DuckDuckGo, API 키 불필요). 제목·요약 상위 결과를
        Live 모델에 돌려주면 모델이 핵심만 골라 음성으로 답한다."""
        query = (query or "").strip()
        if not query:
            return {"error": "empty query"}
        try:
            from ddgs import DDGS
        except ImportError:
            self.events.put(("status", "웹 검색: pip install ddgs 필요"))
            return {"error": "검색 라이브러리(ddgs)가 설치되지 않음"}

        def run():
            d = DDGS(timeout=SEARCH_TIMEOUT)
            out, errors = {}, []
            for label, fn in (("news", d.news), ("web", d.text)):
                try:
                    items = fn(query, region=SEARCH_REGION, max_results=SEARCH_RESULTS)
                except Exception as e:      # 한쪽이 막혀도 다른 쪽 결과는 쓴다
                    errors.append(e)
                    continue
                out[label] = [
                    {"title": i.get("title", ""), "summary": i.get("body", ""),
                     **({"date": i["date"]} if i.get("date") else {}),
                     **({"source": i["source"]} if i.get("source") else {})}
                    for i in items]
            return out, errors

        try:
            results, errors = await asyncio.wait_for(
                asyncio.to_thread(run), timeout=SEARCH_TIMEOUT * 2)
        except asyncio.TimeoutError:
            self.events.put(("status", "웹 검색 시간 초과"))
            return {"error": "검색 시간 초과"}
        if not any(results.values()):
            if errors:
                detail = str(errors[0])[:120]
                self.events.put(("status", f"웹 검색 실패: {detail[:80]}"))
                return {"error": f"검색 실패: {detail}"}
            return {"error": "검색 결과 없음"}
        return results

    async def _recv(self, session):
        types = self.types
        while True:                       # receive()는 한 턴이 끝나면 종료되므로 반복
            async for r in session.receive():
                self._activity = time.monotonic()
                sc = r.server_content
                if sc:
                    if sc.interrupted:
                        with self._lock: self._play.clear()
                        self._device_flush = True
                    if sc.model_turn:
                        for part in sc.model_turn.parts:
                            if part.inline_data and part.inline_data.data:
                                if not self._turn_audio:
                                    self._turn_audio = True
                                    lat = time.monotonic() - self._last_voice if self._last_voice else 0.0
                                    self.events.put(("audio_start", lat))
                                with self._lock: self._play += part.inline_data.data
                    if sc.input_transcription and sc.input_transcription.text:
                        self.events.put((
                            "text", "user", sc.input_transcription.text,
                            self._source_label(self._out_src)))
                    if sc.output_transcription and sc.output_transcription.text:
                        self.events.put(("text", "core", sc.output_transcription.text))
                    if _is_final_turn_complete(sc):
                        self._turn_audio = False
                        self.events.put(("turn_done",))
                if r.tool_call:
                    resp = []
                    for fc in r.tool_call.function_calls:
                        arguments = dict(fc.args or {})
                        tool_name = fc.name
                        display_name = tool_name
                        if tool_name in self._ha_aliases:
                            remote_name = self._ha_aliases[tool_name]
                            display_name = remote_name
                            arguments = ha_names.resolve_arguments(
                                arguments, self._ha_context)
                            self.events.put(("tool", remote_name, arguments))
                            self.events.put((
                                "ha_status", f"Home Assistant 도구 실행: {remote_name}", False))
                            try:
                                try:
                                    if self._ha is None:
                                        raise ConnectionError("HA 미연결")
                                    response = await asyncio.wait_for(
                                        self._ha.call_tool(remote_name, arguments),
                                        timeout=HA_TOOL_TIMEOUT)
                                except asyncio.TimeoutError:
                                    raise
                                except Exception:
                                    # 연결이 끊긴 경우에만: 한 번 다시 불러오고 재시도
                                    if not await self._ha_connect():
                                        raise
                                    response = await asyncio.wait_for(
                                        self._ha.call_tool(remote_name, arguments),
                                        timeout=HA_TOOL_TIMEOUT)
                                if "error" in response:
                                    response.update(ha_names.failure_hint(
                                        arguments, self._ha_context))
                                    self.events.put((
                                        "ha_status",
                                        f"Home Assistant 도구 오류: {remote_name}",
                                        True,
                                    ))
                            except Exception as e:
                                detail = ("시간 초과" if isinstance(
                                    e, asyncio.TimeoutError) else str(e))
                                response = {"error": detail}
                                self.events.put((
                                    "ha_status", f"MCP 도구 실행 실패: {detail}", True))
                        elif tool_name == "web_search":
                            self.events.put(("tool", tool_name, arguments))
                            response = await self._web_search(arguments.get("query", ""))
                        else:
                            self.events.put(("tool", tool_name, arguments))
                            response = {"result": "ok"}
                        self.events.put(("tool_result", display_name, response))
                        resp.append(types.FunctionResponse(
                            name=tool_name, id=fc.id, response=response))
                    await session.send_tool_response(function_responses=resp)




def _ask_key():
    """키가 없으면 입력창을 띄움 (tkinter는 Python에 기본 포함, 실패하면 콘솔 입력)."""
    try:
        import tkinter as tk
        from tkinter import simpledialog
        root = tk.Tk(); root.withdraw()
        root.attributes("-topmost", True)
        k = simpledialog.askstring("Gemini API 키", "Gemini API 키를 붙여넣으세요.\n(비워두면 가짜 모드로 실행)",
                                   show="*", parent=root)
        root.destroy()
    except Exception:
        k = input("Gemini API 키 붙여넣기 (엔터 = 가짜 모드): ")
    return (k or "").strip() or None


def write_env(name, value):
    """.env 의 NAME=값 줄을 바꾸거나(없으면 추가) 저장한다. 다른 줄은 그대로 둔다."""
    lines = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as f:
            lines = f.read().splitlines()
    entry = f"{name}={value}"
    for i, line in enumerate(lines):
        if line.strip().startswith(name + "="):
            lines[i] = entry
            break
    else:
        lines.append(entry)
    with open(ENV_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def read_env(name):
    """환경변수 > .env 파일 순으로 값을 읽음"""
    v = os.getenv(name)
    if v:
        return v
    if os.path.exists(ENV_PATH):
        for line in open(ENV_PATH, encoding="utf-8"):
            if line.strip().startswith(name + "="):
                k = line.split("=", 1)[1].strip().strip("\"'")
                if k:
                    return k
    return None


def load_key():
    """우선순위: 환경변수 > .env 파일 > 입력창(입력하면 .env에 저장)"""
    import sys
    key = read_env("GEMINI_API_KEY")
    if key:
        return key
    if "--fake" in sys.argv:
        return None
    key = _ask_key()
    if key:
        with open(ENV_PATH, "a", encoding="utf-8") as f:
            f.write(f"GEMINI_API_KEY={key}\n")
        print("[brain] 키를 .env에 저장했어요. 다시 입력하려면 .env 파일을 지우세요.")
    return key


def sdk_version():
    try:
        from importlib.metadata import version
        return version("google-genai")
    except Exception:
        return "?"


def discover_live_models(client):
    """models.list() 응답에 포함된 Live 모델 이름을 반환한다."""
    names = []
    for m in client.models.list():
        name = getattr(m, "name", None)
        if not name:
            continue
        name = name.rsplit("/", 1)[-1]
        lowered = name.lower()
        if (("live" in lowered or "native-audio" in lowered)
                and "translate" not in lowered and "transcribe" not in lowered):
            names.append(name)
    return names


def korean_call_forms(name):
    """한국어 이름을 부르는 형태들 (춘식 -> 춘식, 춘식아, 춘식이 / 춘식이 -> 춘식이, 춘식아, 춘식이야)."""
    forms = [name]
    last = name[-1:]
    if "가" <= last <= "힣":
        if (ord(last) - 0xAC00) % 28:           # 받침 있음
            forms += [name + "아", name + "이"]
        else:
            forms += [name + "야"]
        if name.endswith("이") and len(name) > 1:
            forms.append(name[:-1] + "아")
    return list(dict.fromkeys(forms))


def live_session_config(
    model, persona: Persona, home_assistant_tools=(), home_assistant_context="",
    language="en",
):
    """language 는 깨운 호출어의 언어. 이름과 언어가 섞이지 않게 해당 쪽 지시만 넣는다."""
    korean = language == "ko" and bool(persona.korean_name)
    name, wake_word, personality = persona.name, persona.wake_word, persona.personality_prompt
    if korean:
        name, wake_word = persona.korean_display_name, persona.korean_name
        personality = personality.replace("Speak english. ", "").replace(persona.name, name)
    color_names = ", ".join(persona.named_eye_colors)
    motor_assignments = "; ".join(
        f"{motor.motor_id}: {motor.description}" for motor in MOTOR_MODELS)
    tools = [{"function_declarations": [
        {"name": "set_eye_color", "description": "Change the robot's eye color.",
         "parameters": {"type": "object", "properties": {"color": {
             "type": "string", "enum": list(persona.named_eye_colors),
             "description": f"One of: {color_names}"}},
             "required": ["color"]}},
        {"name": "set_motor_position",
         "description": (
             "Move one robot motor. IDs and assignments: "
             f"{motor_assignments}. Position is normalized from 0.0 to 1.0; "
             "motor 1 controls iris size; motors 2 and 3 use 0.5 as the pupil "
             "X/Y center; motors 4 and 5 use 0.5 as the eye-surround panel "
             "X/Y center; motor 6 uses 0.5 as neutral central-axis rotation; "
             "motors 7 and 8 use 0.5 as neutral lower/upper handle position; "
             "and motors 9 and 10 use 0=closed and 1=open."
         ),
         "parameters": {"type": "object", "properties": {
             "motor_id": {"type": "integer", "minimum": 1, "maximum": 10,
                          "description": "Motor channel ID from 1 to 10."},
             "position": {"type": "number", "minimum": 0.0, "maximum": 1.0,
                          "description": "Normalized target position from 0.0 to 1.0."},
         }, "required": ["motor_id", "position"]}},
        {"name": "web_search",
         "description": (
             "Search the web for news, current events, or any up-to-date fact "
             "(sports, prices, recent releases, general questions). Returns news "
             "and web results (titles and snippets); pick the relevant ones and "
             "summarize them aloud. Also use it for weather forecasts that are not "
             "about today (tomorrow, this week, weekend, other dates or cities). "
             "Not for today's weather (use Home Assistant), home "
             "control, or chit-chat."),
         "parameters": {"type": "object", "properties": {
             "query": {"type": "string",
                       "description": "What to look up, as a natural-language query."},
         }, "required": ["query"]}},
    ]}]
    if home_assistant_tools:
        tools[0]["function_declarations"].extend(home_assistant_tools)
    system_instruction = (
        f"You are {name}. {personality} "
        f"The local wake word '{wake_word}' activated this conversation. "
        "Treat the user's following speech as addressed to you. "
        "When asked to move the robot's eye or mechanical parts, use "
        "set_motor_position with the matching motor ID. "
        "For news, current events or any other lookup of facts you cannot know, "
        "call web_search and answer from its results in one or two spoken "
        "sentences, mentioning how recent the news is when dates are given; "
        "if it returns an error, say you couldn't look it up. "
        "Never use Home Assistant tools to search or look things up: Home "
        "Assistant is only for controlling and reading the home's devices, and "
        "for today's/current weather (use its weather information). Weather for "
        "any other day (tomorrow, this week, weekend, a date) or other place "
        "must go straight to web_search without trying Home Assistant first. "
        "Everything else that needs searching goes through web_search. "
        "When asked to control Home Assistant, use the matching Home Assistant "
        "MCP tool and report its result accurately. Keep spoken replies concise: "
        "one short sentence for simple requests and at most two for multi-item "
        "requests. Complete all requested Home Assistant calls before giving "
        "one combined summary; never repeat confirmations. Report tool failures "
        "once without claiming success. One brief quip is fine, but avoid tangents. "
        "Device location rule: each turn begins with a [context: ...] note naming "
        "the device the request came from and the room/area that device is in "
        "(for example the PC in the bedroom (침실), or an assistant or the Echo in "
        "the living room (거실)). By default only control Home Assistant devices in "
        "that area. Only also control another area when the user explicitly names "
        "it or says all/everywhere (e.g. 'bedroom lights too', '침실 불도 꺼줘', "
        "'집 전체'). For a vague request like 'turn off the lights', act only on "
        "the current area's lights."
    )
    if korean:
        system_instruction += (
            f"\nName and language rule (overrides anything above): your only name "
            f"is '{name}'. Always call yourself '{name}' and never use any other "
            "name for yourself. Speak natural spoken Korean (존댓말) by default, "
            "including jokes and tone, rather than translating word for word. "
            "Accent directions above apply only if you are asked to speak English. "
            "Use another language only when the user explicitly asks for it.")
    else:
        system_instruction += (
            f"\nName and language rule (overrides anything above): your only name "
            f"is {name}. Always call yourself {name} and never use any other name "
            "for yourself. Speak English by default, even if the user speaks "
            "another language. Use another language only when the user explicitly "
            "asks for it.")
    if home_assistant_context:
        system_instruction += (
            "\nHome Assistant startup inventory (snapshot):\n"
            f"{home_assistant_context}\n"
            "Use the listed names, areas, and entity IDs to match requests. "
            "The snapshot only includes entities exposed to the configured "
            "assistant and may be stale; use tool results for current state. "
            "If an item is not present or a tool fails, do not claim that the "
            "requested action succeeded."
        )
        system_instruction += ha_names.instruction(home_assistant_context)
    speech_config = {
        "voice_config": {"prebuilt_voice_config": {"voice_name": persona.voice}},
    }
    if model.startswith(("gemini-4-live", "gemini-3.8-live")):
        speech_config["language_code"] = "ko-KR" if korean else persona.language_code
    return {
        "response_modalities": ["AUDIO"],
        "system_instruction": system_instruction,
        "tools": tools,
        "speech_config": speech_config,
        "input_audio_transcription": {
            "custom_vocabulary": [wake_word],
        },
        "output_audio_transcription": {},
    }


def make_brain(persona: Persona):
    import sys
    key = None if "--fake" in sys.argv else load_key()
    if not key:
        print("[brain] FakeBrain 사용 (키 없음 또는 --fake)")
        return FakeBrain(persona.model)
    print(f"[brain] google-genai 버전: {sdk_version()}")
    model = os.getenv("GEMINI_LIVE_MODEL") or persona.model
    try:
        from google import genai
        client = genai.Client(
            api_key=key, http_options={"api_version": LIVE_API_VERSION})
        try:
            names = discover_live_models(client)
        finally:
            client.close()
        print("[brain] models.list()에서 발견한 Live 모델:", names or "(없음)")
    except Exception as e:
        print(f"[brain] 모델 목록 조회 실패(키 오류/네트워크?): {e!r}")
        names = []
    available_models = list(dict.fromkeys((*LIVE_MODEL_CANDIDATES, *names)))
    if model not in available_models:
        available_models.insert(0, model)
    print(f"[brain] GeminiLiveBrain 사용 (모델: {model})")
    return GeminiLiveBrain(key, model, persona, available_models)
