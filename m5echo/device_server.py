"""Wi-Fi audio endpoint for an M5Stack Atom EchoS3R (or any device speaking this protocol).

The device connects to this WebSocket server and acts as the microphone and
speaker of APEX. Wake-word detection and Gemini stay on the PC.

Protocol (version 1), one device at a time:
  device -> PC  text  {"type":"hello","token":"...","device":"echos3r","fw":1}   (first message)
  PC -> device  text  {"type":"hello_ok","protocol":1,"audio_in":{"rate":16000},"audio_out":{"rate":24000}}
  device -> PC  binary  16-bit little-endian mono PCM, 16 kHz   (microphone)
  PC -> device  binary  16-bit little-endian mono PCM, 24 kHz   (Gemini voice, real-time paced)
  device -> PC  text  {"type":"button","action":"click"|"hold"}
  PC -> device  text  {"type":"flush"}                           (drop queued playback)
  PC -> device  text  {"type":"state","state":"sleep|wake|listen|think|speak|error","color":[r,g,b],"text":"..."}
"""
import asyncio
import hmac
import json

IN_RATE, OUT_RATE, PROTOCOL = 16000, 24000, 1


class DeviceServer:
    def __init__(self, token, port, on_audio, on_button, on_connection,
                 on_error, host="0.0.0.0"):
        self.token = token.encode("utf-8")
        self.host, self.port = host, port
        self.on_audio, self.on_button = on_audio, on_button
        self.on_connection, self.on_error = on_connection, on_error
        self._ws = None
        self.device_name = ""

    @property
    def connected(self):
        return self._ws is not None

    async def run(self):
        from websockets.asyncio.server import serve

        try:
            async with serve(
                    self._handle, self.host, self.port, max_size=2 ** 16,
                    ping_interval=15, ping_timeout=10):
                await asyncio.Future()
        except OSError as error:
            self.on_error(
                f"M5 장치 서버를 열 수 없습니다 (포트 {self.port}): {error}")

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
        return str(hello.get("device", "device"))[:40]

    async def _handle(self, ws):
        from websockets.exceptions import ConnectionClosed

        name = await self._authenticate(ws)
        if name is None:
            self.on_error("M5 장치 인증 실패: 토큰이 일치하지 않습니다.")
            await ws.close(4401, "unauthorized")
            return
        previous, self._ws, self.device_name = self._ws, ws, name
        if previous is not None:
            await previous.close(4000, "replaced")
        try:
            await ws.send(json.dumps({
                "type": "hello_ok", "protocol": PROTOCOL,
                "audio_in": {"rate": IN_RATE}, "audio_out": {"rate": OUT_RATE},
            }))
            self.on_connection(True, name)
            async for message in ws:
                if isinstance(message, bytes):
                    self.on_audio(message)
                    continue
                try:
                    data = json.loads(message)
                except ValueError:
                    continue
                if isinstance(data, dict) and data.get("type") == "button":
                    self.on_button(str(data.get("action", "click")))
        except ConnectionClosed:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                self.on_connection(False, name)

    async def send_audio(self, data):
        await self._send(data)

    async def send_json(self, obj):
        await self._send(json.dumps(obj, ensure_ascii=False))

    async def _send(self, payload):
        from websockets.exceptions import ConnectionClosed

        ws = self._ws
        if ws is None:
            return
        try:
            await ws.send(payload)
        except ConnectionClosed:
            pass
