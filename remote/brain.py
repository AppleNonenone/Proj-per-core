"""원격 어시스턴트 두뇌 (RemoteBrain).

서버 PC의 APEX client에 Echo와 같은 방식(m5echo/device_server.py 프로토콜)으로 접속한다.
  - 호출어 감지(Vosk)는 이 PC에서 로컬로 한다. 호출되면 서버에 "button click" 을 보내 대화를 열고,
    그 뒤의 마이크 음성(16 kHz PCM)을 서버로 스트리밍한다. Gemini/Home Assistant는 서버가 처리한다.
  - 서버가 보낸 응답 음성(24 kHz PCM)은 이 PC의 스피커로 재생하고, 대화/상태 이벤트는 UI로 전달한다.
  - 서버 위치는 서버가 방송하는 UDP 비콘(포트 8767)으로 자동으로 찾는다. 찾지 못하면 APEX_SERVER_HOST.
AssistantApp 이 GeminiLiveBrain 에 쓰는 인터페이스와 같은 모양이라 UI를 그대로 쓸 수 있다.
"""
import asyncio
import collections
import hmac
import json
import os
import queue
import socket
import threading
import time
import uuid

from common.brain import _make_mute_chimes, read_env, write_env
from common.paths import MODELS_DIR

_UNSET = object()
IN_RATE, OUT_RATE, BLOCK = 16000, 24000, 512
BEACON_PORT = 8767
DEFAULT_PORT = 8766
PLAYBACK_MUTE_SECONDS = 1.2     # 스피커 출력 직후 호출어 감지를 쉬는 시간 (자기 소리 오인 방지)
SCAN_INTERVAL = 15.0            # 서버를 못 찾았을 때 서브넷 스캔을 다시 하는 최소 간격(초)
BEACON_WAIT = 3.0               # 서버 신호를 이 시간 기다려도 없으면 서브넷 스캔을 시작한다
PREBUFFER_BYTES = int(OUT_RATE * 2 * 0.12)   # 재생 시작 전에 모아 두는 양 (120 ms)


class RemoteBrain:
    def __init__(self, persona):
        import numpy as np
        import sounddevice as sd

        self.np, self.sd = np, sd
        self._mute_chime_pcm, self._unmute_chime_pcm = _make_mute_chimes(np, OUT_RATE)
        self.persona = persona
        self.name = (read_env("APEX_ASSIST_NAME") or "assist1")[:40]
        self.display_name = self.name
        self.token = read_env("APEX_DEVICE_TOKEN") or ""
        self.model = persona.model
        self.available_models = [persona.model]
        self.events = queue.Queue()
        self.level, self.mic_level = 0.0, 0.0
        self.input_device, self.output_device = None, None
        # 설정 화면의 연결 패널 문구 (AssistantApp 이 Echo 대신 이 문구를 쓴다)
        self.device_panel = {
            "title": f"서버 연결 ({self.name})", "button": "서버 재연결",
            "connected": "연결됨", "waiting": "서버 찾는 중",
            "error": "연결 실패", "reconnect": "서버를 다시 찾아 접속합니다.",
            "disabled": "사용 안 함 (APEX_DEVICE_TOKEN 없음)",
        }

        self._listening = False
        self.muted = False
        self._play, self._lock = bytearray(), threading.Lock()
        self._started = False           # 재생 버퍼가 차서 재생 중인지
        self._last_audio = 0.0
        self._tail_until = 0.0
        self._ignore_until = 0.0
        self._pre_roll = collections.deque(maxlen=64)
        self._pre_roll_lock = threading.Lock()
        self._detector = None
        self._in = self._out = None
        self._audio_started = False

        self._loop = None
        self._out_q = None
        self._ws = None
        self._retry = None
        self._shutdown = None
        self._thread = None
        self._stopping = threading.Event()
        self._connected = False
        self._server_host = read_env("APEX_SERVER_HOST") or ""
        try:
            self._server_port = int(read_env("APEX_DEVICE_PORT") or DEFAULT_PORT)
        except ValueError:
            self._server_port = DEFAULT_PORT
        self._last_error = ""
        self.admin_state = None                 # 서버가 관리 권한을 주면 전체 기기 상태가 담긴다
        self._client_id = uuid.uuid4().hex      # 같은 실행의 재접속인지 서버가 알아보는 표시
        self._fail_count = 0                    # 연속 접속 실패 횟수 (많으면 서버 IP가 바뀐 것으로 보고 다시 검색)
        self._last_scan = 0.0
        self._scanning = False

    # ---------- AssistantApp 인터페이스 ----------
    @property
    def is_playing(self):
        return len(self._play) > 0 or time.monotonic() < self._tail_until

    def poll(self, _dt):
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                return out

    def start(self):
        self._start_wake_detector()
        self._audio_started = True
        self._open_audio_streams()
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self._main()), daemon=True)
        self._thread.start()

    def close(self):
        self._stopping.set()
        if self._loop is not None and self._shutdown is not None:
            self._loop.call_soon_threadsafe(self._shutdown.set)
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._audio_started = False
        self.close_audio_streams()
        if self._detector is not None:
            self._detector.close()

    def set_muted(self, on):
        """마이크 음소거: 켜면 호출어 감지와 서버 전송을 모두 멈춘다."""
        changed = bool(on) != self.muted
        self.muted = bool(on)
        self.mic_level = 0.0
        if changed:           # 음소거 효과음 (호출 효과음과 다른 소리)
            with self._lock:
                self._play += (
                    self._mute_chime_pcm if self.muted else self._unmute_chime_pcm)
            self._last_audio = time.monotonic()
        if self.muted:
            with self._pre_roll_lock:
                self._pre_roll.clear()

    @property
    def is_listening(self):
        return self._listening

    def uses_local_mic(self):
        return True

    def play_sleep_chime(self):
        pass        # 수면 효과음은 서버가 이 기기 스피커로 보낸다 (여기서도 내면 두 번 들린다)

    def set_listening(self, on):
        was, self._listening = self._listening, on
        if on and not was:          # 호출어가 아닌 경로로 깨운 경우: 서버에 대화 시작을 알린다
            self._send_json({"type": "button", "action": "click"})
        if not on:
            with self._pre_roll_lock:
                self._pre_roll.clear()

    def set_device_state(self, state, rgb=None, text=""):
        pass        # 서버 화면이 아니라 이 PC의 UI가 상태를 보여 준다

    def set_audio_devices(self, input_device=_UNSET, output_device=_UNSET):
        changed = False
        if input_device is not _UNSET and input_device != self.input_device:
            self.input_device, changed = input_device, True
        if output_device is not _UNSET and output_device != self.output_device:
            self.output_device, changed = output_device, True
        if changed and self._audio_started:
            self._open_audio_streams()

    def set_model(self, model):
        if model == self.model:
            return
        self.model = model
        self._send_json({"type": "cmd", "name": "set_model", "value": model})
        self.events.put(("status", f"Live 모델 변경 요청: {model}"))

    def reconnect_home_assistant(self):
        if not self._connected:
            return False
        self._send_json({"type": "cmd", "name": "reconnect_ha"})
        return True

    def set_name(self, name):
        """이 기기의 서버 표시 이름을 바꾼다: .env 에 저장하고 새 이름으로 다시 접속한다. (성공 여부, 메시지)"""
        name = " ".join(str(name).split())[:40]
        if not name:
            return False, "이름을 입력해 주세요."
        if name == self.name and name == self.display_name:
            return True, "이미 이 이름을 쓰고 있습니다."
        try:
            write_env("APEX_ASSIST_NAME", name)
        except OSError as e:
            return False, f".env 저장 실패: {e}"
        self.name = self.display_name = name
        self.device_panel["title"] = f"서버 연결 ({name})"
        self._client_id = uuid.uuid4().hex      # 새 이름으로 새로 등록되게 한다 (서버가 옛 이름을 id 로 기억하므로)
        self.reconnect_device()
        return True, f"이름을 '{name}'(으)로 바꿨습니다. 서버에 다시 접속합니다."

    def device_status(self):
        if not self.token:
            return "disabled", "", 0
        if self._connected:
            return "connected", self._server_host, self._server_port
        if self._scanning or not self._server_host:
            return "waiting", "서버 검색 중", self._server_port
        return ("error" if self._last_error else "waiting"), self._server_host, self._server_port

    def reconnect_device(self):
        """서버 연결을 끊고 바로 다시 찾아 접속한다."""
        if not self.token or self._loop is None:
            return False
        self._loop.call_soon_threadsafe(self._reconnect_now)
        return True

    # ---------- 관리 기능 (A 모드에서 권한을 받은 경우) ----------
    def admin_command(self, action, **values):
        if self.admin_state is not None:
            self._send_json({"type": "cmd", "name": "admin",
                             "value": {"action": action, **values}})

    def set_admin_mute(self, target, on):
        if self.admin_state is not None:
            for row in self.admin_state["mutes"]:
                if row[0] == target:
                    row[2] = bool(on)
            self.admin_command("mute", target=target, on=bool(on))

    def location_entries(self):
        state = self.admin_state
        return [tuple(e) for e in state["locations"]] if state is not None else []

    def set_location(self, name, place):
        if self.admin_state is None:
            return None
        for row in self.admin_state["locations"]:
            if row[0] == name:
                if place == row[1]:
                    return None         # 바뀐 것이 없으면 보내지 않는다
                row[1] = place
        self.admin_command("location", name=name, place=place)
        return place

    def echo_volumes(self):
        state = self.admin_state
        return dict(state["volumes"]) if state is not None else None

    def set_echo_volume(self, kind, value):
        if self.admin_state is not None:
            self.admin_state["volumes"][kind] = int(value)
            self.admin_command("volume", kind=kind, value=int(value))

    # ---------- 호출어 / 오디오 ----------
    def _start_wake_detector(self):
        model_path = os.getenv("APEX_MODEL_PATH") or os.path.join(
            MODELS_DIR, "vosk-model-small-en-us-0.15")
        korean_path = os.getenv("APEX_KO_MODEL_PATH") or os.path.join(
            MODELS_DIR, "vosk-model-small-ko-0.22")
        try:
            from common.wakeword import WakeWordDetector

            self._detector = WakeWordDetector(
                model_path, self._on_wake_word,
                lambda message: self.events.put(("error", message)),
                wake_word=self.persona.wake_word, korean_model_path=korean_path,
                korean_name=self.persona.korean_name)
            self.events.put(("status", f"로컬 웨이크워드 감지 준비됨: {self.persona.wake_word}"))
        except (ImportError, FileNotFoundError, RuntimeError, ValueError) as e:
            self.events.put(("error", f"로컬 웨이크워드 사용 불가: {e}"))

    def _open_audio_streams(self):
        self.close_audio_streams()
        sd = self.sd
        input_stream = output_stream = None
        try:
            input_stream = sd.RawInputStream(
                device=self.input_device, samplerate=IN_RATE, channels=1, dtype="int16",
                blocksize=BLOCK, callback=self._on_mic)
            output_stream = sd.RawOutputStream(
                device=self.output_device, samplerate=OUT_RATE, channels=1, dtype="int16",
                blocksize=1024, callback=self._on_out)
            input_stream.start()
            output_stream.start()
            self._in, self._out = input_stream, output_stream
            self.events.put(("status", "마이크/스피커 스트림 준비됨"))
        except sd.PortAudioError as e:
            for stream in (input_stream, output_stream):
                if stream:
                    try:
                        stream.stop()
                    except sd.PortAudioError:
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
                except self.sd.PortAudioError:
                    pass
                stream.close()
                setattr(self, attr, None)

    def _rms(self, data):
        np = self.np
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
        return float(np.sqrt(np.mean(samples ** 2))) if samples.size else 0.0

    def _on_mic(self, indata, frames, t, status):
        if self.muted:
            self.mic_level = 0.0
            return
        data = bytes(indata)
        now = time.monotonic()
        self.mic_level = min(1.0, self._rms(data) / 8000)
        if self._listening:
            if self._connected and not self.is_playing:
                self._send_binary(data)         # 서버가 VAD 와 Gemini 전송을 맡는다
            return
        with self._pre_roll_lock:
            self._pre_roll.append((now - frames / IN_RATE, data))
        if self._detector is not None and not self.is_playing and now >= self._ignore_until:
            self._detector.submit(data, now - frames / IN_RATE)

    def _on_wake_word(self, phrase, wake_ended_at=None, wake_started_at=None, language="en"):
        if self._listening:
            return
        if not self._connected:
            self.events.put(("error", "서버에 연결되어 있지 않아 호출을 처리할 수 없습니다."))
            return
        with self._pre_roll_lock:
            buffered = list(self._pre_roll)
            self._pre_roll.clear()
        cut_at = time.monotonic() if wake_ended_at is None else wake_ended_at
        if language == "ko" and wake_started_at is not None:
            cut_at = wake_started_at        # 한국어 이름은 Gemini 가 듣고 언어를 바꾸도록 함께 보낸다
        self._listening = True
        word = self.persona.korean_name if language == "ko" else self.persona.wake_word
        self._send_json({"type": "button", "action": "click", "wake": word})
        for captured_at, chunk in buffered:     # 호출어 바로 뒤에 이어 말한 부분
            offset = max(0, int((cut_at - captured_at) * IN_RATE))
            chunk = chunk[min(len(chunk), offset * 2):]
            if chunk:
                self._send_binary(chunk)
        self.events.put(("wake_word", word))

    def _on_out(self, outdata, frames, t, status):
        n = frames * 2
        with self._lock:
            if not self._started and (
                    len(self._play) >= PREBUFFER_BYTES
                    or (self._play and time.monotonic() - self._last_audio > 0.15)):
                self._started = True
            chunk = b""
            if self._started:
                chunk = bytes(self._play[:n])
                del self._play[:n]
                if not self._play and len(chunk) < n:
                    self._started = False
        if chunk:
            now = time.monotonic()
            self._tail_until = now + 0.3
            self._ignore_until = now + PLAYBACK_MUTE_SECONDS
            self.level = min(1.0, self._rms(chunk) / 8000)
        else:
            self.level = 0.0
        outdata[:len(chunk)] = chunk
        if len(chunk) < n:
            outdata[len(chunk):] = b"\x00" * (n - len(chunk))

    # ---------- 서버 연결 (asyncio 스레드) ----------
    def _send_json(self, obj):
        self._enqueue(json.dumps(obj, ensure_ascii=False))

    def _send_binary(self, data):
        self._enqueue(data)

    def _enqueue(self, item):
        loop = self._loop
        if loop is None or not self._connected:
            return
        loop.call_soon_threadsafe(self._put_out, item)

    def _put_out(self, item):
        try:
            self._out_q.put_nowait(item)
        except asyncio.QueueFull:
            pass        # 네트워크가 막히면 오래된 마이크 음성은 버린다

    def _reconnect_now(self):
        self._retry.set()
        if self._ws is not None:
            asyncio.ensure_future(self._ws.close())

    async def _main(self):
        self._loop = asyncio.get_running_loop()
        self._out_q = asyncio.Queue(maxsize=400)
        self._retry, self._shutdown = asyncio.Event(), asyncio.Event()
        if not self.token:
            self.events.put(("error", "APEX_DEVICE_TOKEN 이 없어 서버에 접속할 수 없습니다 (.env 확인)."))
            await self._shutdown.wait()
            return
        beacon = asyncio.ensure_future(self._beacon_listener())
        try:
            waiting_since = time.monotonic()
            while not self._stopping.is_set():
                if not self._server_host or self._fail_count >= 3:
                    # 서버 신호(비콘)가 없거나 알던 주소로 계속 접속이 안 되면 LAN 을 직접 훑어 찾는다.
                    if (time.monotonic() - waiting_since >= BEACON_WAIT
                            and time.monotonic() - self._last_scan >= SCAN_INTERVAL):
                        await self._scan_for_server()
                    if not self._server_host:
                        await asyncio.sleep(0.5)
                        continue
                try:
                    await self._session(self._server_host, self._server_port)
                    self._fail_count = 0
                except Exception as e:      # 접속 실패/끊김: 잠시 뒤 다시 시도
                    self._fail_count += 1
                    self._set_error(f"{type(e).__name__}: {e}"[:120])
                if self._connected:
                    self._connected = False
                    self.admin_state = None
                    self._fail_count = 0
                    waiting_since = time.monotonic()
                    self._listening = False
                    with self._lock:
                        self._play.clear()
                    self.events.put(("status", "서버 연결 끊김 - 다시 찾는 중"))
                self._retry.clear()
                try:
                    await asyncio.wait_for(self._retry.wait(), 2)
                except asyncio.TimeoutError:
                    pass
        finally:
            beacon.cancel()

    def _set_error(self, message):
        if message and message != self._last_error:
            self.events.put(("status", f"서버 접속 실패: {message}"))
        self._last_error = message

    async def _session(self, host, port):
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        async with connect(
                f"ws://{host}:{port}", max_size=2 ** 20, open_timeout=5,
                ping_interval=15, ping_timeout=10) as ws:
            await ws.send(json.dumps({
                "type": "hello", "token": self.token, "device": self.name,
                "kind": "assistant", "id": self._client_id, "fw": 1}))
            self._ws = ws
            while not self._out_q.empty():
                self._out_q.get_nowait()
            sender = asyncio.ensure_future(self._sender(ws))
            try:
                async for message in ws:
                    self._on_message(message, host)
            except ConnectionClosed:
                pass        # 닫힌 이유는 아래에서 close_code 로 판단한다
            finally:
                sender.cancel()
                self._ws = None
        code = ws.close_code
        if code == 4002:
            self._set_error("서버가 다른 원격 기기와 연결 중입니다")
        elif code == 4401:
            self._set_error("토큰이 서버와 일치하지 않습니다")

    async def _sender(self, ws):
        while True:
            await ws.send(await self._out_q.get())

    def _on_message(self, message, host):
        if isinstance(message, bytes):
            with self._lock:
                self._play += message[:len(message) & ~1]
            self._last_audio = time.monotonic()
            return
        try:
            data = json.loads(message)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "hello_ok":
            self._connected = True
            self._fail_count = 0
            self._set_error("")
            if data.get("name") and str(data["name"]) != self.display_name:
                self.display_name = str(data["name"])       # 서버가 겹치는 이름을 바꿔 줄 수 있다
                self.device_panel["title"] = f"서버 연결 ({self.display_name})"
            models = data.get("models")
            if isinstance(models, list) and models:
                self.available_models = [str(m) for m in models]
            if data.get("model"):
                self.model = str(data["model"])
            self.events.put(("status", f"서버 연결됨: {host} (호출어를 불러 보세요)"))
        elif kind == "event" and isinstance(data.get("event"), list) and data["event"]:
            self.events.put(tuple(data["event"]))
        elif kind == "admin":
            state = data.get("state")
            self.admin_state = state if isinstance(state, dict) else None
        elif kind == "flush":
            with self._lock:
                self._play.clear()
        elif kind == "busy":        # 다른 기기가 대화 중이라 이 호출은 받아 주지 않는다
            self._listening = False
            self.events.put(("error", "다른 기기가 서버와 대화 중입니다. 잠시 후 다시 불러 주세요."))

    # ---------- 서버 자동 탐색 ----------
    async def _beacon_listener(self):
        """서버가 방송하는 'apex1:<port>:<hmac>' 신호를 듣고 서버의 현재 IP를 알아낸다."""
        outer = self

        class Protocol(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                outer._on_beacon(data, addr[0])

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # 같은 PC의 다른 원격 창과 공유
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setblocking(False)
            sock.bind(("0.0.0.0", BEACON_PORT))
            await self._loop.create_datagram_endpoint(Protocol, sock=sock)
        except OSError:
            # 신호를 못 받아도 서브넷 스캔으로 서버를 찾는다
            self.events.put(("status", f"서버 신호 수신 불가 (UDP {BEACON_PORT}): 직접 검색으로 대체"))
            return
        await asyncio.Future()

    def _on_beacon(self, data, host):
        try:
            text = data.decode("ascii")
            body, tag = text.rsplit(":", 1)
            prefix, port = body.split(":")
            port = int(port)
        except (UnicodeDecodeError, ValueError):
            return
        if prefix != "apex1":
            return
        expected = hmac.new(
            self.token.encode(), body.encode(), "sha256").hexdigest()[:32]
        if not hmac.compare_digest(tag, expected):
            return          # 토큰을 모르는 쪽이 보낸 신호는 무시
        if (host, port) != (self._server_host, self._server_port):
            self._server_host, self._server_port = host, port
            self.events.put(("status", f"서버 발견: {host}:{port}"))
            if not self._connected:
                self._retry.set()

    # ---------- 서브넷 스캔 (비콘이 막혀 있어도 서버를 찾는 대체 수단) ----------
    @staticmethod
    def _local_ipv4s():
        ips = set()
        try:
            ips.update(info[4][0] for info in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET))
        except OSError:
            pass
        try:        # 기본 경로의 IP (패킷은 보내지 않는다)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                ips.add(probe.getsockname()[0])
        except OSError:
            pass

        def usable(ip):
            first, second = int(ip.split(".")[0]), int(ip.split(".")[1])
            return not (ip.startswith(("127.", "169.254.")) or (first == 100 and 64 <= second <= 127))
        return sorted(ip for ip in ips if usable(ip))

    async def _scan_for_server(self):
        """내 PC가 속한 /24 대역에서 서버 포트가 열린 PC를 찾아 접속 대상으로 삼는다."""
        self._last_scan = time.monotonic()
        port = self._server_port
        prefixes = sorted({ip.rsplit(".", 1)[0] for ip in self._local_ipv4s()})
        if not prefixes:
            return
        self._scanning = True
        self.events.put(("status", f"서버 검색 중 ({', '.join(p + '.x' for p in prefixes)})"))
        limit = asyncio.Semaphore(256)
        found = []

        async def probe(ip):
            async with limit:
                try:
                    _reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(ip, port), 1.5)
                except (OSError, asyncio.TimeoutError):
                    return
                writer.close()
                found.append(ip)

        try:
            await asyncio.gather(*(
                probe(f"{prefix}.{n}") for prefix in prefixes for n in range(1, 255)))
        finally:
            self._scanning = False
        if found:
            # 이미 알던 주소가 살아 있으면 그대로 두고, 아니면 처음 응답한 PC를 쓴다
            self._server_host = self._server_host if self._server_host in found else sorted(found)[0]
            self._fail_count = 0
            self.events.put(("status", f"서버 발견: {self._server_host}:{port}"))
        else:
            self.events.put(("status", f"서버를 찾지 못했습니다. 서버 APEX 실행/방화벽(포트 {port})을 확인하세요."))
