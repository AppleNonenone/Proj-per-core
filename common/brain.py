"""두뇌 모듈.
- FakeBrain       : API 키 없이 UI 흐름만 테스트 (응답 음성 없음)
- GeminiLiveBrain : Gemini Live API + PC 마이크/스피커 (실제 대화)

인터페이스(둘 다 동일): start(), set_listening(bool), poll(dt)->이벤트 리스트,
is_playing, level(0~1, 출력 음량), close()
이벤트: ("speech_start",) ("speech_end",) ("speech_cancel",) ("audio_start", 지연초) ("turn_done",)
        ("text", "user"|"core", str) ("tool", name, args) ("status"|"error", str)
"""
import asyncio, collections, os, queue, threading, time

from persona import Persona, save_persona_model
from hal import MOTOR_MODELS
from home_assistant import HomeAssistantMCP, load_config

LIVE_MODEL_CANDIDATES = (
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
)
LIVE_API_VERSION = "v1beta"
VOICE_START_BLOCKS = 3
MIN_SPEECH_BLOCKS = 8        # 이보다 짧은 소리(약 0.26초)는 잡음/잔향으로 보고 무시
PLAYBACK_MUTE_SECONDS = 0.6  # 스피커 출력 직후 마이크 무시 시간 (에코/잔향 방지)
HA_TOOL_TIMEOUT = 20  # Home Assistant 도구 호출 최대 대기(초)
_UNSET_AUDIO_DEVICE = object()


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
        self.input_device, self.output_device = None, None
        self.model = model
        self.available_models = list(available_models or LIVE_MODEL_CANDIDATES)
        if model not in self.available_models:
            self.available_models.insert(0, model)

    def start(self): pass
    def close(self): pass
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

    def set_listening(self, on):
        self.listening = on
        self.is_playing, self.level = False, 0.0

    def poll(self, _dt):
        out = []
        while True:
            try: out.append(self.events.get_nowait())
            except queue.Empty: return out

    def send_text(self, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("메시지를 입력해 주세요.")
        self.events.put(("error", "텍스트 대화는 Gemini Live 모드에서 사용할 수 있습니다."))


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
        self.events = queue.Queue()
        self.vad_thr = float(os.getenv("VAD_THRESHOLD", "250"))      # 마이크 감도
        self.half_duplex = os.getenv("HEADPHONES") != "1"            # 스피커 에코 방지
        self._listening = False
        self._play, self._lock = bytearray(), threading.Lock()
        self._loop, self._mic_q = None, None
        self._in_speech, self._last_voice, self._turn_audio = False, 0.0, False
        self._voice_streak = 0
        self._voiced_blocks = 0
        self._ignore_mic_until = 0.0
        self.level, self.mic_level = 0.0, 0.0
        self.input_device, self.output_device = None, None
        self._audio_started = False
        self._wake_detector = None
        self._pre_roll = collections.deque(maxlen=64)
        self._pre_roll_lock = threading.Lock()
        self._queue_overflow_reported = False
        self._model_change, self._shutdown = None, None
        self._stopping = threading.Event()
        self._thread = None
        self._ha_url = load_config()
        self._ha_change = None
        self._pending_text = queue.Queue()

    # ---------- 외부 인터페이스 ----------
    @property
    def is_playing(self):
        return len(self._play) > 0

    def set_listening(self, on):
        self._listening = on
        if not on:
            self._in_speech = False
            self._voice_streak = 0

    def send_text(self, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("메시지를 입력해 주세요.")
        self._pending_text.put(text.strip())
        loop = self._loop
        if loop is not None and self._mic_q is not None:
            loop.call_soon_threadsafe(self._flush_pending_text)

    def _flush_pending_text(self):
        while True:
            try:
                text = self._pending_text.get_nowait()
            except queue.Empty:
                return
            self._enqueue(("text", text))

    def poll(self, dt):
        out = []
        while True:
            try: out.append(self.events.get_nowait())
            except queue.Empty: return out

    def start(self):
        model_path = os.getenv("APEX_MODEL_PATH") or os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "models", "vosk-model-small-en-us-0.15")
        try:
            from wakeword import WakeWordDetector
            self._wake_detector = WakeWordDetector(
                model_path, self._on_wake_word,
                lambda message: self.events.put(("error", message)),
                wake_word=self.persona.wake_word)
            self.events.put(("status", f"로컬 {self.persona.wake_word} 웨이크워드 감지 준비됨"))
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
        if self._wake_detector is not None:
            self._wake_detector.close()
        self.client.close()

    # ---------- 오디오 콜백 (PortAudio 스레드) ----------
    def _rms(self, data):
        samples = self.np.frombuffer(data, dtype=self.np.int16).astype(self.np.float32)
        return float(self.np.sqrt(self.np.mean(samples ** 2))) if samples.size else 0.0

    def _on_mic(self, indata, frames, t, status):
        data = bytes(indata)
        now = time.monotonic()
        captured_at = now - frames / self.IN_RATE
        rms = self._rms(data)
        self.mic_level = min(1.0, rms / 8000)
        if self.half_duplex and (
                self.is_playing or now < self._ignore_mic_until):
            self._in_speech = False
            self._voice_streak = 0
            with self._pre_roll_lock:
                self._pre_roll.clear()
            return
        with self._pre_roll_lock:
            self._pre_roll.append((captured_at, data))
        if not self._listening:
            if self._wake_detector is not None:
                self._wake_detector.submit(data, captured_at)
            self._in_speech = False
            self._voice_streak = 0
            return
        if self._loop is None:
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
                        recent_audio = list(self._pre_roll)[-6:]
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
                    self._loop.call_soon_threadsafe(self._enqueue_audio_end)
        else:
            self._voice_streak = 0

    def _on_wake_word(self, phrase, wake_ended_at=None):
        loop = self._loop
        if loop is None or self._listening:
            return
        with self._pre_roll_lock:
            buffered_audio = list(self._pre_roll)
            self._pre_roll.clear()
        wake_ended_at = time.monotonic() if wake_ended_at is None else wake_ended_at
        followup_audio = []
        voiced_streak = 0
        has_followup_speech = False
        last_voice = wake_ended_at
        for captured_at, chunk in buffered_audio:
            sample_offset = max(
                0, int((wake_ended_at - captured_at) * self.IN_RATE))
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
        self._listening = True
        self._in_speech = has_followup_speech
        self._voiced_blocks = MIN_SPEECH_BLOCKS if has_followup_speech else 0
        self._voice_streak = 0
        if self._in_speech:
            self._last_voice = last_voice
            for chunk in followup_audio:
                loop.call_soon_threadsafe(self._enqueue, chunk)
        self.events.put(("wake_word", phrase))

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
        with self._lock:
            chunk = bytes(self._play[:n]); del self._play[:n]
        if chunk:
            self._ignore_mic_until = time.monotonic() + PLAYBACK_MUTE_SECONDS
        outdata[:len(chunk)] = chunk
        if len(chunk) < n:
            outdata[len(chunk):] = b"\x00" * (n - len(chunk))
        if chunk:
            a = self.np.frombuffer(chunk, dtype=self.np.int16).astype(self.np.float32)
            self.level = min(1.0, float(self.np.sqrt(self.np.mean(a ** 2))) / 8000)
        else:
            self.level = 0.0

    # ---------- Live API (asyncio 스레드) ----------
    async def _main(self):
        loop = asyncio.get_running_loop()
        self._mic_q = asyncio.Queue(maxsize=200)
        self._model_change = asyncio.Event()
        self._shutdown = asyncio.Event()
        self._ha_change = asyncio.Event()
        self._loop = loop
        self._flush_pending_text()
        while not self._stopping.is_set():
            ha_client = None
            try:
                self._ha_change.clear()
                if self._ha_url:
                    ha_client = HomeAssistantMCP(
                        self._ha_url,
                        lambda message: self.events.put(
                            ("ha_status", message, False)),
                    )
                    try:
                        await ha_client.connect()
                    except Exception as e:
                        await ha_client.close()
                        ha_client = None
                        self.events.put(("ha_status", f"MCP 연결 실패: {e}", True))
                    else:
                        self.events.put((
                            "ha_status",
                            f"연결됨 ({len(ha_client.gemini_tools)}개 도구)"
                            + (" · 기기/영역 목록 준비됨"
                               if ha_client.home_assistant_context
                               else f" · 초기 목록 오류: {ha_client.inventory_error}"),
                            bool(ha_client.inventory_error),
                        ))
                else:
                    self.events.put(("ha_status", "설정하려면 H 키", False))
                model = self.model
                config = live_session_config(
                    model, self.persona,
                    ha_client.gemini_tools if ha_client is not None else (),
                    ha_client.home_assistant_context if ha_client is not None else "")
                reconnect = False
                async with self.client.aio.live.connect(model=model, config=config) as session:
                    self.events.put(("status", f"Gemini Live 연결됨 ({model})"))
                    tasks = [
                        asyncio.create_task(self._send(session)),
                        asyncio.create_task(self._recv(session, ha_client)),
                        asyncio.create_task(self._model_change.wait()),
                        asyncio.create_task(self._shutdown.wait()),
                        asyncio.create_task(self._ha_change.wait()),
                    ]
                    try:
                        done, _ = await asyncio.wait(
                            tasks, return_when=asyncio.FIRST_COMPLETED)
                        if tasks[2] in done or tasks[4] in done:
                            reconnect = True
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
                hint = ""
                if "404" in repr(e):
                    hint = (" | 확인: Live API는 v1beta WebSocket 엔드포인트를 사용합니다. "
                            "모델 접근 권한과 persona.json의 agent.model 설정도 확인하세요.")
                self.events.put(("error", f"Live 연결 오류: {e!r} (3초 후 재연결){hint}"))
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass
            finally:
                if ha_client is not None:
                    await ha_client.close()

    async def _send(self, session):
        while True:
            chunk = await self._mic_q.get()
            if self._queue_overflow_reported and (
                    self._mic_q.qsize() < self._mic_q.maxsize // 2):
                self._queue_overflow_reported = False
            if chunk is None:
                await session.send_realtime_input(audio_stream_end=True)
                continue
            if isinstance(chunk, tuple) and chunk[0] == "text":
                await session.send_client_content(
                    turns=chunk[1], turn_complete=True)
                continue
            await session.send_realtime_input(
                audio=self.types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))

    async def _recv(self, session, ha_client=None):
        types = self.types
        while True:                       # receive()는 한 턴이 끝나면 종료되므로 반복
            async for r in session.receive():
                sc = r.server_content
                if sc:
                    if sc.interrupted:
                        with self._lock: self._play.clear()
                    if sc.model_turn:
                        for part in sc.model_turn.parts:
                            if part.inline_data and part.inline_data.data:
                                if not self._turn_audio:
                                    self._turn_audio = True
                                    lat = time.monotonic() - self._last_voice if self._last_voice else 0.0
                                    self.events.put(("audio_start", lat))
                                with self._lock: self._play += part.inline_data.data
                    if sc.input_transcription and sc.input_transcription.text:
                        self.events.put(("text", "user", sc.input_transcription.text))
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
                        if (ha_client is not None
                                and tool_name in ha_client.tool_aliases):
                            remote_name = ha_client.tool_aliases[tool_name]
                            display_name = remote_name
                            self.events.put(("tool", remote_name, arguments))
                            self.events.put((
                                "ha_status", f"Home Assistant 도구 실행: {remote_name}", False))
                            try:
                                response = await asyncio.wait_for(
                                    ha_client.call_tool(remote_name, arguments),
                                    timeout=HA_TOOL_TIMEOUT)
                                if "error" in response:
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
                        else:
                            self.events.put(("tool", tool_name, arguments))
                            response = {"result": "ok"}
                        self.events.put(("tool_result", display_name, response))
                        resp.append(types.FunctionResponse(
                            name=tool_name, id=fc.id, response=response))
                    await session.send_tool_response(function_responses=resp)


ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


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


def pick_model(names):
    """가능한 Live 모델 중 최신 권장 모델을 우선 선택한다."""
    normalized = {name.rsplit("/", 1)[-1].lower(): name.rsplit("/", 1)[-1]
                  for name in names if name}
    for candidate in LIVE_MODEL_CANDIDATES:
        if candidate in normalized:
            return normalized[candidate]
    for name in normalized.values():
        if "live" in name.lower() or "native-audio" in name.lower():
            return name
    return None


def live_session_config(
    model, persona: Persona, home_assistant_tools=(), home_assistant_context=""
):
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
    ]}]
    if home_assistant_tools:
        tools[0]["function_declarations"].extend(home_assistant_tools)
    system_instruction = (
        f"You are {persona.name}. {persona.personality_prompt} "
        f"The local wake word '{persona.wake_word}' activated this conversation. "
        "Treat the user's following speech as addressed to you. "
        "When asked to move the robot's eye or mechanical parts, use "
        "set_motor_position with the matching motor ID. "
        "When asked to control Home Assistant, use the matching Home Assistant "
        "MCP tool and report its result accurately. Keep spoken replies concise: "
        "one short sentence for simple requests and at most two for multi-item "
        "requests. Complete all requested Home Assistant calls before giving "
        "one combined summary; never repeat confirmations. Report tool failures "
        "once without claiming success. One brief quip is fine, but avoid tangents."
    )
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
    speech_config = {
        "voice_config": {"prebuilt_voice_config": {"voice_name": persona.voice}},
    }
    if model.startswith(("gemini-4-live", "gemini-3.8-live")):
        speech_config["language_code"] = persona.language_code
    return {
        "response_modalities": ["AUDIO"],
        "system_instruction": system_instruction,
        "tools": tools,
        "speech_config": speech_config,
        "input_audio_transcription": {
            "custom_vocabulary": [persona.wake_word],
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
