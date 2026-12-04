"""pygame simulator: eye animation, GPIO traces, and live audio controls."""
import collections, math

import pygame
import sounddevice as sd

from hal import MOTOR_BY_ID, MOTOR_MODELS, Platform, PIN_MAP

W, H = 1240, 760
PINS = list(PIN_MAP)
PANEL_X, PANEL_RIGHT = 560, 1200


class SimPlatform(Platform):
    def __init__(self, sleep_color=(40, 50, 90)):
        pygame.init()
        self.screen = pygame.display.set_mode((W, H))
        pygame.display.set_caption("Core Simulator  [SPACE]=호출  [ESC]=종료")
        self.font = pygame.font.SysFont("malgungothic,consolas", 14)
        self.small_font = pygame.font.SysFont("malgungothic,consolas", 12)
        self.clock = pygame.time.Clock()
        self.cur = {p: 0.0 for p in PINS}
        self.hist = {p: collections.deque(maxlen=600) for p in PINS}
        self.motor_positions = {motor.motor_id: 0.0 for motor in MOTOR_MODELS}
        self.open_now, self.open_tgt = 0.0, 0.0
        self.col_now = [float(channel) for channel in sleep_color]
        self.col_tgt = tuple(sleep_color)
        self.blink_t = None
        self.mic_level, self.speaker_level = 0.0, 0.0
        self.status_message, self.status_error = "오디오 장치를 불러오는 중", False
        self.input_devices, self.output_devices = [], []
        self.input_position, self.output_position = 0, 0
        self.live_models, self.model_position = [], 0
        self.device_error = None
        self._load_audio_devices()

    def _load_audio_devices(self):
        try:
            devices = sd.query_devices()
            defaults = sd.default.device
            self.input_devices = self._compatible_devices(devices, "input")
            self.output_devices = self._compatible_devices(devices, "output")
            self.input_position = self._default_position(self.input_devices, defaults[0])
            self.output_position = self._default_position(self.output_devices, defaults[1])
        except sd.PortAudioError as e:
            self.device_error = str(e)
        if not self.input_devices or not self.output_devices:
            self.device_error = self.device_error or "사용 가능한 마이크 또는 스피커가 없습니다."
        if self.device_error:
            self.set_status(f"오디오 장치 오류: {self.device_error}", error=True)
        else:
            self.set_status("마이크와 스피커를 선택할 수 있습니다.")

    @staticmethod
    def _compatible_devices(devices, direction):
        compatible = []
        for index, device in enumerate(devices):
            channels = device["max_input_channels" if direction == "input" else "max_output_channels"]
            if channels < 1:
                continue
            try:
                check = sd.check_input_settings if direction == "input" else sd.check_output_settings
                check(device=index, channels=1,
                      samplerate=16000 if direction == "input" else 24000,
                      dtype="int16")
            except sd.PortAudioError:
                continue
            host = sd.query_hostapis(device["hostapi"])["name"]
            compatible.append({
                "index": index,
                "name": device["name"],
                "host": host,
                "rate": int(device["default_samplerate"]),
            })
        return compatible

    @staticmethod
    def _default_position(devices, default_index):
        for position, device in enumerate(devices):
            if device["index"] == default_index:
                return position
        return 0

    @property
    def input_device(self):
        if not self.input_devices:
            return None
        return self.input_devices[self.input_position]["index"]

    @property
    def output_device(self):
        if not self.output_devices:
            return None
        return self.output_devices[self.output_position]["index"]

    def set_audio_levels(self, mic, speaker):
        self.mic_level = max(0.0, min(1.0, mic))
        self.speaker_level = max(0.0, min(1.0, speaker))

    def set_live_models(self, models, selected):
        self.live_models = list(dict.fromkeys(models))
        if selected and selected not in self.live_models:
            self.live_models.insert(0, selected)
        if selected in self.live_models:
            self.model_position = self.live_models.index(selected)

    def set_status(self, message, error=False):
        self.status_message, self.status_error = message, error

    def _cycle_device(self, direction, delta):
        devices = self.input_devices if direction == "input" else self.output_devices
        if not devices:
            return None
        attr = "input_position" if direction == "input" else "output_position"
        position = (getattr(self, attr) + delta) % len(devices)
        setattr(self, attr, position)
        return direction, devices[position]["index"]

    def _cycle_model(self, delta):
        if not self.live_models:
            return None
        self.model_position = (self.model_position + delta) % len(self.live_models)
        return "live_model", self.live_models[self.model_position]

    def write_pin(self, name, value):
        self.cur[name] = float(value)

    def set_motor(self, motor_id, position):
        if motor_id not in MOTOR_BY_ID:
            raise ValueError(f"Unknown motor ID: {motor_id}")
        if not math.isfinite(position) or not 0.0 <= position <= 1.0:
            raise ValueError("Motor position must be between 0.0 and 1.0")
        self.motor_positions[motor_id] = float(position)

    def set_eye(self, openness, color):
        self.open_tgt, self.col_tgt = openness, color

    def blink(self):
        self.blink_t = 0.0

    def poll_events(self):
        ev = []
        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                ev.append("quit")
            elif e.type == pygame.KEYDOWN:
                if e.key == pygame.K_SPACE: ev.append("wake")
                elif e.key == pygame.K_ESCAPE: ev.append("quit")
            elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                if 54 <= e.pos[1] <= 88:
                    if PANEL_RIGHT - 82 <= e.pos[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_device("input", -1)
                        if change: ev.append(("audio_device", *change))
                    elif PANEL_RIGHT - 42 <= e.pos[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_device("input", 1)
                        if change: ev.append(("audio_device", *change))
                elif 96 <= e.pos[1] <= 130:
                    if PANEL_RIGHT - 82 <= e.pos[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_device("output", -1)
                        if change: ev.append(("audio_device", *change))
                    elif PANEL_RIGHT - 42 <= e.pos[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_device("output", 1)
                        if change: ev.append(("audio_device", *change))
                elif 138 <= e.pos[1] <= 172:
                    if PANEL_RIGHT - 82 <= e.pos[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_model(-1)
                        if change: ev.append(change)
                    elif PANEL_RIGHT - 42 <= e.pos[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_model(1)
                        if change: ev.append(change)
        return ev

    def _fit_text(self, text, max_width):
        while text and self.font.size(text)[0] > max_width:
            text = text[:-4] + "..." if len(text) > 4 else text[:-1]
        return text

    def _draw_selector(self, title, items, position, y):
        s = self.screen
        s.blit(self.font.render(title, True, (205, 210, 225)), (PANEL_X, y + 7))
        left = pygame.Rect(PANEL_RIGHT - 82, y, 34, 32)
        right = pygame.Rect(PANEL_RIGHT - 42, y, 34, 32)
        for rect, label in ((left, "<"), (right, ">")):
            pygame.draw.rect(s, (54, 60, 76), rect, border_radius=5)
            s.blit(self.font.render(label, True, (235, 240, 250)),
                   (rect.x + 12, rect.y + 7))
        if items:
            item = items[position]
            if isinstance(item, dict):
                label = f"{item['name']} ({item['host']}, {item['rate']} Hz)"
                color = (160, 220, 180)
            else:
                label, color = str(item), (190, 185, 255)
        else:
            label, color = "사용 가능한 장치 없음", (255, 110, 110)
        label = self._fit_text(label, PANEL_RIGHT - PANEL_X - 220)
        s.blit(self.font.render(label, True, color), (PANEL_X + 100, y + 7))

    def _draw_meter(self, label, value, y, color):
        s = self.screen
        s.blit(self.small_font.render(label, True, (195, 205, 220)), (PANEL_X, y))
        x, width, height = PANEL_X + 125, PANEL_RIGHT - PANEL_X - 165, 13
        pygame.draw.rect(s, (42, 46, 56), (x, y + 1, width, height), border_radius=5)
        fill = int(width * value)
        if fill:
            pygame.draw.rect(s, color, (x, y + 1, fill, height), border_radius=5)
        s.blit(self.small_font.render(f"{value * 100:3.0f}%", True, (220, 225, 235)),
               (x + width + 8, y - 2))

    def render(self):
        dt = self.clock.tick(60) / 1000
        k = min(1.0, dt * 10)
        self.open_now += (self.open_tgt - self.open_now) * k
        for i in range(3):
            self.col_now[i] += (self.col_tgt[i] - self.col_now[i]) * k
        eff = self.open_now
        if self.blink_t is not None:
            self.blink_t += dt
            if self.blink_t >= 0.2: self.blink_t = None
            else: eff *= 1 - math.sin(math.pi * self.blink_t / 0.2)
        eff = max(eff, 0.03)
        col = tuple(int(c) for c in self.col_now)

        s = self.screen
        s.fill((18, 18, 22))
        cx, cy, radius = 265, 380, 190
        pygame.draw.circle(s, (34, 34, 40), (cx, cy), radius)
        pygame.draw.circle(s, (90, 90, 100), (cx, cy), radius, 6)
        glow = pygame.Surface((W, H), pygame.SRCALPHA)
        r = 105
        for i in range(6, 0, -1):
            alpha = int(34 * eff * (1 - i / 7))
            rect = pygame.Rect(0, 0, 2 * r + i * 26, 2 * r * eff + i * 26)
            rect.center = (cx, cy)
            pygame.draw.ellipse(glow, (*col, alpha), rect)
        s.blit(glow, (0, 0))
        iris = pygame.Rect(0, 0, 2 * r, 2 * r * eff); iris.center = (cx, cy)
        pygame.draw.ellipse(s, col, iris)
        pupil = pygame.Rect(0, 0, 76, 76 * eff); pupil.center = (cx, cy)
        pygame.draw.ellipse(s, (8, 8, 10), pupil)

        s.blit(self.font.render("CORE / LIVE AUDIO", True, (220, 225, 240)), (PANEL_X, 18))
        self._draw_selector("MIC", self.input_devices, self.input_position, 54)
        self._draw_selector("SPEAKER", self.output_devices, self.output_position, 96)
        self._draw_selector("LIVE MODEL", self.live_models, self.model_position, 138)
        status_color = (255, 125, 110) if self.status_error else (150, 175, 205)
        status = self._fit_text(self.status_message, PANEL_RIGHT - PANEL_X)
        s.blit(self.small_font.render(status, True, status_color), (PANEL_X, 179))
        self._draw_meter("MIC SIGNAL", self.mic_level, 203, (70, 190, 245))
        self._draw_meter("SPEAKER SIGNAL", self.speaker_level, 228, (100, 225, 140))

        s.blit(self.font.render("Virtual GPIO", True, (200, 200, 210)), (PANEL_X, 265))
        x0, x1 = PANEL_X, PANEL_RIGHT
        for idx, pin in enumerate(PINS):
            self.hist[pin].append(self.cur[pin])
            y0 = 298 + idx * 72
            label = f"{pin} ({PIN_MAP[pin]})  {self.cur[pin]:.2f}"
            s.blit(self.font.render(label, True, (170, 200, 170)), (x0, y0))
            pygame.draw.line(s, (60, 60, 70), (x0, y0 + 62), (x1, y0 + 62))
            history = self.hist[pin]
            points = [
                (x1 - (len(history) - 1 - i) * (x1 - x0) / 600,
                 y0 + 62 - value * 34)
                for i, value in enumerate(history)
            ]
            if len(points) > 1:
                pygame.draw.lines(s, (90, 220, 130), False, points, 2)
        pygame.display.flip()
        return dt
