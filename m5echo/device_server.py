"""Wi-Fi audio endpoint for an M5Stack Atom EchoS3R (or any device speaking this protocol).

The device connects to this WebSocket server and acts as the microphone and
speaker of APEX. Wake-word detection and Gemini stay on the PC.

Protocol (version 1), one device at a time:
  device -> PC  text  {"type":"hello","token":"...","device":"echos3r","fw":1}   (first message)
                      PC 원격 어시스턴트는 "kind":"assistant" 를 더해 보낸다 (device 가 표시 이름: assist1 ...)
  PC -> device  text  {"type":"hello_ok","protocol":1,"audio_in":{"rate":16000},"audio_out":{"rate":24000}}
                      (+ 어시스턴트용 "model","models")
  PC -> device  text  {"type":"event","event":[...]}             (어시스턴트 UI용 대화/상태 이벤트)
  device -> PC  text  {"type":"cmd","name":"set_model"|"reconnect_ha","value":"..."}
  한 번에 한 기기만 접속한다: 다른 이름의 기기가 이미 연결돼 있으면 새 접속은 close 4002 "busy" 로 거절,
  같은 이름이면 이전 연결을 대체한다.
  device -> PC  binary  16-bit little-endian mono PCM, 16 kHz   (microphone)
  PC -> device  binary  16-bit little-endian mono PCM, 24 kHz   (Gemini voice, real-time paced)
  device -> PC  text  {"type":"button","action":"click"|"hold"}
  PC -> device  text  {"type":"flush"}                           (drop queued playback)
  PC -> device  text  {"type":"state","state":"sleep|wake|listen|think|speak|error","color":[r,g,b],"text":"..."}
"""
import asyncio
import hmac
import json

import socket

IN_RATE, OUT_RATE, PROTOCOL = 16000, 24000, 1
BEACON_PORT = 8767          # 장치가 듣는 UDP 포트: PC 위치를 알려 IP가 바뀌어도 자동으로 찾게 한다
BEACON_INTERVAL = 2.0


def _local_ipv4s():
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET)
            if not info[4][0].startswith("127.")})
    except OSError:
        return []


class DeviceServer:
    def __init__(self, token, port, on_audio, on_button, on_connection,
                 on_error, host="0.0.0.0", on_command=None, hello_extra=None):
        self.token = token.encode("utf-8")
        self.host, self.port = host, port
        self.on_audio, self.on_button = on_audio, on_button
        self.on_connection, self.on_error = on_connection, on_error
        self.on_command, self.hello_extra = on_command, hello_extra
        self._ws = None
        self.device_name = ""
        self.device_kind = ""       # "assistant"(PC 원격 어시스턴트) 또는 ""(Echo 등 일반 장치)
        self.listening = False      # 포트가 실제로 열려 있는지

    @property
    def connected(self):
        return self._ws is not None

    async def disconnect(self):
        """현재 연결을 끊는다. 장치 펌웨어가 몇 초 안에 다시 접속한다."""
        ws = self._ws
        if ws is not None:
            await ws.close(4001, "reconnect")

    async def run(self):
        from websockets.asyncio.server import serve

        try:
            async with serve(
                    self._handle, self.host, self.port, max_size=2 ** 16,
                    ping_interval=15, ping_timeout=10):
                self.listening = True
                beacon = asyncio.ensure_future(self._beacon_loop())
                try:
                    await asyncio.Future()
                finally:
                    beacon.cancel()
        except OSError as error:
            self.on_error(
                f"M5 장치 서버를 열 수 없습니다 (포트 {self.port}): {error}")
        finally:
            self.listening = False

    def _beacon_message(self):
        # 토큰을 직접 싣지 않고 HMAC 태그만 실어, 토큰을 모르는 쪽이 가짜 신호를 만들 수 없게 한다.
        body = f"apex1:{self.port}"
        tag = hmac.new(self.token, body.encode(), "sha256").hexdigest()[:32]
        return f"{body}:{tag}".encode()

    async def _beacon_loop(self):
        """각 네트워크 인터페이스로 서버 위치 신호를 방송한다 (이미 다른 기기가 붙어 있어도 새 기기가 '사용 중'을 알 수 있게)."""
        message = self._beacon_message()
        while True:
            for ip in _local_ipv4s():
                targets = {"255.255.255.255", ip.rsplit(".", 1)[0] + ".255"}
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sock.bind((ip, 0))
                        for target in targets:
                            sock.sendto(message, (target, BEACON_PORT))
                except OSError:
                    pass
            await asyncio.sleep(BEACON_INTERVAL)

    async def _authenticate(self, ws):
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        except Exception:
            return None
        if not isinstance(hello, dict) or hello.get("type") != "hello":
            return None
        supplied = str(hello.get("token", "")).encode("utf-8")
        if not hmac.compare_digest(supplied, self.token):
            return None
        kind = "assistant" if hello.get("kind") == "assistant" else ""
        return str(hello.get("device", "device"))[:40], kind

    async def _handle(self, ws):
        from websockets.exceptions import ConnectionClosed

        auth = await self._authenticate(ws)
        if auth is None:
            self.on_error("M5 장치 인증 실패: 토큰이 일치하지 않습니다.")
            await ws.close(4401, "unauthorized")
            return
        name, kind = auth
        if self._ws is not None and name != self.device_name:
            await ws.close(4002, "busy")        # 한 번에 한 기기만: 연결 중인 기기를 쫓아내지 않는다
            return
        previous, self._ws = self._ws, ws
        self.device_name, self.device_kind = name, kind
        if previous is not None:
            await previous.close(4000, "replaced")
        try:
            hello_ok = {
                "type": "hello_ok", "protocol": PROTOCOL,
                "audio_in": {"rate": IN_RATE}, "audio_out": {"rate": OUT_RATE},
            }
            if kind == "assistant" and self.hello_extra is not None:
                hello_ok.update(self.hello_extra())
            await ws.send(json.dumps(hello_ok, ensure_ascii=False))
            self.on_connection(True, name)
            async for message in ws:
                if isinstance(message, bytes):
                    self.on_audio(message)
                    continue
                try:
                    data = json.loads(message)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if data.get("type") == "button":
                    self.on_button(str(data.get("action", "click")))
                elif (data.get("type") == "cmd" and kind == "assistant"
                        and self.on_command is not None):
                    self.on_command(str(data.get("name", "")), data.get("value"))
        except ConnectionClosed:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                self.device_kind = ""
                self.on_connection(False, name)

    async def send_audio(self, data):
        await self._send(data)

    async def send_json(self, obj):
        await self._send(json.dumps(obj, ensure_ascii=False, default=str))

    async def _send(self, payload):
        from websockets.exceptions import ConnectionClosed

        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(payload)
        except ConnectionClosed:
            pass
