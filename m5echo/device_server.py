"""Wi-Fi audio endpoint for an M5Stack Atom EchoS3R (or any device speaking this protocol).

The device connects to this WebSocket server and acts as the microphone and
speaker of APEX. Wake-word detection and Gemini stay on the PC.

Protocol (version 1), several devices at once (Echo, remote assistants):
  device -> PC  text  {"type":"hello","token":"...","device":"echos3r","fw":1}   (first message)
                      PC 원격 어시스턴트는 "kind":"assistant" 와 실행마다 고정인 "id" 를 더해 보낸다
                      (device 가 표시 이름: assist1 ...). 같은 이름이 이미 다른 id 로 쓰이면 서버가
                      "assist1-2" 처럼 이름을 새로 붙인다.
  PC -> device  text  {"type":"hello_ok","protocol":1,"audio_in":{"rate":16000},"audio_out":{"rate":24000}}
                      (+ 어시스턴트용 "name"(확정된 이름), "model", "models")
  PC -> device  text  {"type":"event","event":[...]}             (어시스턴트 UI용 대화/상태 이벤트)
  PC -> device  text  {"type":"busy"}                            (다른 기기가 대화 중이라 호출을 받지 못함)
  device -> PC  text  {"type":"cmd","name":"set_model"|"reconnect_ha"|"admin","value":...}
  PC -> device  text  {"type":"admin","state":{...}|null}        (관리 권한을 받은 어시스턴트에게만)
  여러 기기가 동시에 연결돼 있을 수 있다. 대화(Gemini 세션)는 하나라서, 먼저 호출한 기기가
  끝날 때까지 마이크와 스피커를 가진다. 같은 이름/id 로 다시 접속하면 이전 연결을 대체한다.
  device -> PC  binary  16-bit little-endian mono PCM, 16 kHz   (microphone)
  PC -> device  binary  16-bit little-endian mono PCM, 24 kHz   (Gemini voice, real-time paced)
  device -> PC  text  {"type":"button","action":"click"|"hold"}
                      (원격 어시스턴트가 호출어로 깨우면 "wake":"<호출어>" 를 함께 보낸다)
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
    """콜백: on_audio(name, pcm) on_button(name, action, wake) on_connection(connected, name)
    on_command(name, command, value). 연결된 기기는 이름(name)으로 구분한다."""

    def __init__(self, token, port, on_audio, on_button, on_connection,
                 on_error, host="0.0.0.0", on_command=None, hello_extra=None):
        self.token = token.encode("utf-8")
        self.host, self.port = host, port
        self.on_audio, self.on_button = on_audio, on_button
        self.on_connection, self.on_error = on_connection, on_error
        self.on_command, self.hello_extra = on_command, hello_extra
        self._clients = {}          # 이름 -> websocket
        self._kinds = {}            # 이름 -> "assistant"(PC 원격 어시스턴트) 또는 ""(Echo 등)
        self._ids = {}              # 어시스턴트 id -> 확정된 이름
        self.listening = False      # 포트가 실제로 열려 있는지

    @property
    def connected(self):
        return bool(self._clients)

    @property
    def device_names(self):
        return list(self._clients)

    def is_connected(self, name):
        return name in self._clients

    def kind_of(self, name):
        return self._kinds.get(name, "")

    async def disconnect(self, name=None):
        """연결을 끊는다 (이름이 없으면 전부). 기기가 몇 초 안에 다시 접속한다."""
        targets = list(self._clients.values()) if name is None else [
            ws for n, ws in self._clients.items() if n == name]
        for ws in targets:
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
        name = str(hello.get("device", "device"))[:40]
        client_id = str(hello.get("id", ""))[:64] if kind else ""
        return name, kind, client_id

    def _assign_name(self, name, kind, client_id):
        """같은 id 의 재접속은 이름을 유지하고, 다른 id 가 쓰는 이름이면 'name-2' 처럼 새로 붙인다."""
        if client_id and client_id in self._ids:
            return self._ids[client_id]
        if kind and name in self._clients and self._kinds.get(name) == "assistant":
            number = 2
            while f"{name}-{number}" in self._clients:
                number += 1
            return f"{name}-{number}"
        return name

    async def _handle(self, ws):
        from websockets.exceptions import ConnectionClosed

        auth = await self._authenticate(ws)
        if auth is None:
            self.on_error("M5 장치 인증 실패: 토큰이 일치하지 않습니다.")
            await ws.close(4401, "unauthorized")
            return
        name, kind, client_id = auth
        name = self._assign_name(name, kind, client_id)
        previous = self._clients.get(name)
        self._clients[name], self._kinds[name] = ws, kind
        if client_id:
            self._ids[client_id] = name
        if previous is not None:
            await previous.close(4000, "replaced")
        try:
            hello_ok = {
                "type": "hello_ok", "protocol": PROTOCOL,
                "audio_in": {"rate": IN_RATE}, "audio_out": {"rate": OUT_RATE},
            }
            if kind == "assistant":
                hello_ok["name"] = name
                if self.hello_extra is not None:
                    hello_ok.update(self.hello_extra())
            await ws.send(json.dumps(hello_ok, ensure_ascii=False))
            self.on_connection(True, name)
            async for message in ws:
                if isinstance(message, bytes):
                    self.on_audio(name, message)
                    continue
                try:
                    data = json.loads(message)
                except ValueError:
                    continue
                if not isinstance(data, dict):
                    continue
                if data.get("type") == "button":
                    self.on_button(name, str(data.get("action", "click")),
                                   str(data.get("wake") or "")[:40])
                elif (data.get("type") == "cmd" and kind == "assistant"
                        and self.on_command is not None):
                    self.on_command(name, str(data.get("name", "")), data.get("value"))
        except ConnectionClosed:
            pass
        finally:
            if self._clients.get(name) is ws:
                del self._clients[name]
                self._kinds.pop(name, None)
                for key in [k for k, v in self._ids.items() if v == name]:
                    del self._ids[key]
                self.on_connection(False, name)

    async def send_audio(self, name, data):
        await self._send(name, data)

    async def send_json(self, name, obj):
        await self._send(name, json.dumps(obj, ensure_ascii=False, default=str))

    async def broadcast_json(self, obj):
        payload = json.dumps(obj, ensure_ascii=False, default=str)
        for name in list(self._clients):
            await self._send(name, payload)

    async def _send(self, name, payload):
        from websockets.exceptions import ConnectionClosed

        ws = self._clients.get(name)
        if ws is None:
            return
        try:
            await ws.send(payload)
        except ConnectionClosed:
            pass
