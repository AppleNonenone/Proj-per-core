"""pygame simulator: STEP-based core model, GPIO traces, and live audio controls."""
import collections, math
from pathlib import Path

import pygame
from pygame._sdl2.video import Renderer, Texture, Window
import sounddevice as sd

from hal import MOTOR_BY_ID, MOTOR_ID_BY_ROLE, MOTOR_MODELS, Platform, PIN_MAP
from cad_renderer import CadModel

W, H = 1240, 760
PINS = list(PIN_MAP)
PANEL_X, PANEL_RIGHT = 560, 1200
MOTOR_SLIDER_X = PANEL_X + 320
MOTOR_SLIDER_WIDTH = PANEL_RIGHT - PANEL_X - 390
MOTOR_SLIDER_Y = 590
MOTOR_ROW_HEIGHT = 16


class SimPlatform(Platform):
    def __init__(self, sleep_color=(40, 50, 90)):
        pygame.init()
        display_info = pygame.display.Info()
        pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, 24)
        pygame.display.set_mode((PANEL_X, H), pygame.OPENGL | pygame.DOUBLEBUF)
        pygame.display.set_caption(
            "APEX 3D Model  [drag]=회전  [wheel]=확대/축소")
        self.model_window = Window.from_display_module()
        window_x = max(0, (display_info.current_w - W) // 2)
        window_y = max(0, (display_info.current_h - H) // 2)
        self.model_window.position = (window_x, window_y)
        self.panel_window = Window(
            "APEX Control Panel",
            size=(W - PANEL_X, H),
            position=(window_x + PANEL_X, window_y),
        )
        self.panel_renderer = Renderer(
            self.panel_window, accelerated=-1, vsync=False)
        self.screen = pygame.Surface((W, H), pygame.SRCALPHA, 32)
        self.panel_view = self.screen.subsurface(
            (PANEL_X, 0, W - PANEL_X, H))
        self.model_overlay = pygame.Surface(
            (PANEL_X, H), pygame.SRCALPHA, 32)
        self.panel_texture = None
        self.cad_model = CadModel(
            Path(__file__).parent / "assets" / "personality_core_mk_iii.glb")
        self.dragging_model = False
        self.dragging_window = None
        self.dragging_motor = None
        self.last_mouse_position = None
        self.font = pygame.font.SysFont("malgungothic,consolas", 14)
        self.small_font = pygame.font.SysFont("malgungothic,consolas", 12)
        self.clock = pygame.time.Clock()
        self.cur = {p: 0.0 for p in PINS}
        self.hist = {p: collections.deque(maxlen=600) for p in PINS}
        self.motor_positions = {
            motor.motor_id: motor.default_position for motor in MOTOR_MODELS
        }
        self.open_now = 0.0
        self.col_now = [float(channel) for channel in sleep_color]
        self.col_tgt = tuple(sleep_color)
        self.blink_t = None
        self.mic_level, self.speaker_level = 0.0, 0.0
        self.status_message, self.status_error = "오디오 장치를 불러오는 중", False
        self.input_devices, self.output_devices = [], []
        self.input_position, self.output_position = 0, 0
        self.live_models, self.model_position = [], 0
        self.device_error = None
        self.ha_status = "설정하려면 H 키"
        self.ha_error = False
        self.ha_config_open = False
        self.ha_fields = [""]
        self._load_audio_devices()

    def close(self):
        self.panel_texture = None
        self.panel_renderer = None
        self.panel_window.destroy()
        pygame.quit()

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

    def set_ha_status(self, message, error=False):
        self.ha_status, self.ha_error = message, error

    def open_ha_config(self, url):
        self.ha_fields = [url]
        self.ha_config_open = True
        pygame.key.start_text_input()

    def close_ha_config(self):
        self.ha_config_open = False
        pygame.key.stop_text_input()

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

    def _motor_slider_at(self, position):
        x, y = position
        if not (MOTOR_SLIDER_X - 6 <= x <= MOTOR_SLIDER_X + MOTOR_SLIDER_WIDTH + 6):
            return None
        row = (y - MOTOR_SLIDER_Y) // MOTOR_ROW_HEIGHT
        if row < 0 or row >= len(MOTOR_MODELS):
            return None
        return MOTOR_MODELS[row].motor_id

    def _move_motor_slider(self, x):
        position = max(
            0.0, min(1.0, (x - MOTOR_SLIDER_X) / MOTOR_SLIDER_WIDTH))
        motor_id = self.dragging_motor
        self.set_motor(motor_id, position)
        return ("motor_position", motor_id, position)

    def set_eye(self, openness, color):
        self.col_tgt = color
        for role in ("iris_size", "upper_eyelid", "lower_eyelid"):
            self.motor_positions[MOTOR_ID_BY_ROLE[role]] = openness

    def blink(self):
        self.blink_t = 0.0

    def poll_events(self):
        ev = []
        for e in pygame.event.get():
            window_id = getattr(e, "window", None)
            position = getattr(e, "pos", None)
            if window_id == self.panel_window.id and position is not None:
                position = (position[0] + PANEL_X, position[1])
            if e.type in (pygame.QUIT, pygame.WINDOWCLOSE):
                ev.append("quit")
            elif self.ha_config_open and e.type == pygame.TEXTINPUT:
                value = e.text.replace("\r", "").replace("\n", "")
                field = self.ha_fields[0]
                if len(field) + len(value) <= 2048:
                    self.ha_fields[0] += value
            elif self.ha_config_open and e.type == pygame.KEYDOWN:
                if e.key == pygame.K_ESCAPE:
                    self.close_ha_config()
                elif e.key == pygame.K_BACKSPACE:
                    self.ha_fields[0] = self.ha_fields[0][:-1]
                elif e.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                    self.close_ha_config()
                    ev.append(("ha_oauth_connect", self.ha_fields[0]))
            elif (e.type == pygame.MOUSEBUTTONDOWN and e.button == 1
                  and position is not None and position[1] < 42):
                if window_id == self.panel_window.id:
                    self.dragging_window = "panel"
                elif window_id == self.model_window.id:
                    self.dragging_window = "model"
            elif self.ha_config_open and e.type == pygame.MOUSEBUTTONDOWN:
                if e.button == 1 and 620 <= position[0] <= 890 and 390 <= position[1] <= 436:
                    self.close_ha_config()
                    ev.append(("ha_oauth_connect", self.ha_fields[0]))
                elif e.button == 1 and 910 <= position[0] <= 1180 and 390 <= position[1] <= 436:
                    self.close_ha_config()
                    ev.append(("ha_oauth_disconnect",))
            elif e.type == pygame.KEYDOWN:
                if e.key == pygame.K_SPACE: ev.append("wake")
                elif e.key == pygame.K_ESCAPE: ev.append("quit")
                elif e.key == pygame.K_h:
                    ev.append(("open_ha_config",))
            elif e.type == pygame.MOUSEBUTTONUP and e.button == 1:
                self.dragging_model = False
                self.dragging_window = None
                self.dragging_motor = None
                self.last_mouse_position = None
            elif e.type == pygame.MOUSEMOTION:
                if self.dragging_window is not None:
                    window = (self.panel_window if self.dragging_window == "panel"
                              else self.model_window)
                    x, y = window.position
                    dx, dy = e.rel
                    window.position = (x + dx, y + dy)
                elif self.dragging_motor is not None:
                    ev.append(self._move_motor_slider(position[0]))
                elif self.dragging_model:
                    if self.last_mouse_position is not None:
                        dx = position[0] - self.last_mouse_position[0]
                        dy = position[1] - self.last_mouse_position[1]
                        self.cad_model.orbit(dx, dy)
                    self.last_mouse_position = position
            elif e.type == pygame.MOUSEWHEEL:
                if window_id != self.panel_window.id:
                    self.cad_model.zoom(e.y)
            elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1:
                if position[0] < PANEL_X:
                    self.dragging_model = True
                    self.last_mouse_position = position
                elif 54 <= position[1] <= 88:
                    if PANEL_RIGHT - 82 <= position[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_device("input", -1)
                        if change: ev.append(("audio_device", *change))
                    elif PANEL_RIGHT - 42 <= position[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_device("input", 1)
                        if change: ev.append(("audio_device", *change))
                elif 96 <= position[1] <= 130:
                    if PANEL_RIGHT - 82 <= position[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_device("output", -1)
                        if change: ev.append(("audio_device", *change))
                    elif PANEL_RIGHT - 42 <= position[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_device("output", 1)
                        if change: ev.append(("audio_device", *change))
                elif 138 <= position[1] <= 172:
                    if PANEL_RIGHT - 82 <= position[0] <= PANEL_RIGHT - 48:
                        change = self._cycle_model(-1)
                        if change: ev.append(change)
                    elif PANEL_RIGHT - 42 <= position[0] <= PANEL_RIGHT - 8:
                        change = self._cycle_model(1)
                        if change: ev.append(change)
                else:
                    motor_id = self._motor_slider_at(position)
                    if motor_id is not None:
                        self.dragging_motor = motor_id
                        ev.append(self._move_motor_slider(position[0]))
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

    def _motor_position(self, role):
        return self.motor_positions[MOTOR_ID_BY_ROLE[role]]

    def render(self):
        dt = self.clock.tick(60) / 1000
        k = min(1.0, dt * 10)
        eye_open = min(
            self._motor_position("upper_eyelid"),
            self._motor_position("lower_eyelid"))
        self.open_now += (eye_open - self.open_now) * k
        for i in range(3):
            self.col_now[i] += (self.col_tgt[i] - self.col_now[i]) * k
        render_positions = self.motor_positions
        if self.blink_t is not None:
            self.blink_t += dt
            if self.blink_t >= 0.2: self.blink_t = None
            else:
                blink_open = max(
                    0.03, self.open_now *
                    (1 - math.sin(math.pi * self.blink_t / 0.2)))
                render_positions = self.motor_positions.copy()
                for role in ("upper_eyelid", "lower_eyelid"):
                    motor_id = MOTOR_ID_BY_ROLE[role]
                    render_positions[motor_id] = min(
                        render_positions[motor_id], blink_open)

        s = self.screen
        s.fill((0, 0, 0, 0))
        pygame.draw.rect(s, (18, 18, 22, 255), (PANEL_X, 0, W - PANEL_X, H))
        self.model_overlay.fill((0, 0, 0, 0))
        pygame.draw.rect(
            self.model_overlay, (18, 18, 22, 190), (0, 0, PANEL_X, 42))
        self.model_overlay.blit(self.small_font.render(
            "PERSONALITY CORE MK III  |  Top bar: move  Drag: rotate  Wheel: zoom",
            True, (210, 218, 235)), (14, 14))
        s.blit(self.font.render("CORE / LIVE AUDIO", True, (220, 225, 240)), (PANEL_X, 18))
        self._draw_selector("MIC", self.input_devices, self.input_position, 54)
        self._draw_selector("SPEAKER", self.output_devices, self.output_position, 96)
        self._draw_selector("LIVE MODEL", self.live_models, self.model_position, 138)
        status_color = (255, 125, 110) if self.status_error else (150, 175, 205)
        status = self._fit_text(self.status_message, PANEL_RIGHT - PANEL_X)
        s.blit(self.small_font.render(status, True, status_color), (PANEL_X, 179))
        self._draw_meter("MIC SIGNAL", self.mic_level, 203, (70, 190, 245))
        self._draw_meter("SPEAKER SIGNAL", self.speaker_level, 228, (100, 225, 140))
        ha_color = (255, 125, 110) if self.ha_error else (150, 210, 175)
        s.blit(self.small_font.render(
            self._fit_text(f"HOME ASSISTANT MCP: {self.ha_status}", PANEL_RIGHT - PANEL_X),
            True, ha_color), (PANEL_X, 248))

        s.blit(self.font.render("Virtual GPIO", True, (200, 200, 210)), (PANEL_X, 265))
        x0, x1 = PANEL_X, PANEL_RIGHT
        for idx, pin in enumerate(PINS):
            self.hist[pin].append(self.cur[pin])
            y0 = 296 + idx * 44
            label = f"{pin} ({PIN_MAP[pin]})  {self.cur[pin]:.2f}"
            s.blit(self.small_font.render(label, True, (170, 200, 170)), (x0, y0))
            pygame.draw.line(s, (60, 60, 70), (x0, y0 + 34), (x1, y0 + 34))
            history = self.hist[pin]
            points = [
                (x1 - (len(history) - 1 - i) * (x1 - x0) / 600,
                 y0 + 34 - value * 20)
                for i, value in enumerate(history)
            ]
            if len(points) > 1:
                pygame.draw.lines(s, (90, 220, 130), False, points, 2)

        s.blit(
            self.font.render("Motor targets (drag to adjust)", True, (200, 200, 210)),
            (PANEL_X, 565))
        bar_x, bar_width = MOTOR_SLIDER_X, MOTOR_SLIDER_WIDTH
        for idx, motor in enumerate(MOTOR_MODELS):
            y = MOTOR_SLIDER_Y + idx * MOTOR_ROW_HEIGHT
            position = self.motor_positions[motor.motor_id]
            label = f"{motor.motor_id:02d}  {motor.description}"
            s.blit(self.small_font.render(label, True, (190, 195, 210)), (PANEL_X, y))
            bar_rect = pygame.Rect(bar_x, y + 3, bar_width, 9)
            pygame.draw.rect(s, (42, 46, 56), bar_rect, border_radius=4)
            fill_width = int(bar_width * position)
            if fill_width:
                pygame.draw.rect(
                    s, (100, 175, 230),
                    (bar_x, y + 3, fill_width, 9), border_radius=4)
            pygame.draw.circle(
                s, (225, 232, 242),
                (bar_x + round(bar_width * position), y + 7), 5)
            value = self.small_font.render(f"{position:.2f}", True, (220, 225, 235))
            s.blit(value, (PANEL_RIGHT - 38, y))
        iris_color = tuple(channel / 255.0 for channel in self.col_now)
        if self.ha_config_open:
            self._draw_ha_config()
        self.cad_model.render(
            render_positions, self.model_overlay, (PANEL_X, H),
            iris_color=iris_color)
        pygame.display.flip()
        if self.panel_texture is None:
            self.panel_texture = Texture.from_surface(
                self.panel_renderer, self.panel_view)
        else:
            self.panel_texture.update(self.panel_view)
        self.panel_renderer.clear()
        self.panel_texture.draw()
        self.panel_renderer.present()
        return dt

    def _draw_ha_config(self):
        s = self.screen
        overlay = pygame.Surface((W, H), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 205))
        s.blit(overlay, (0, 0))
        panel = pygame.Rect(580, 190, 640, 380)
        pygame.draw.rect(s, (28, 31, 40), panel, border_radius=12)
        pygame.draw.rect(s, (90, 105, 130), panel, width=2, border_radius=12)
        s.blit(self.font.render("Home Assistant OAuth 연결", True, (235, 240, 250)),
               (620, 220))
        s.blit(self.small_font.render(
            "먼저 HA /config/www에 OAuth 메타데이터 파일을 설치하세요 (README 참고).",
            True, (185, 195, 210)), (620, 252))
        s.blit(self.small_font.render(
            "Device Control URL 사용. 서버 주소는 /api/mcp/assist로 보정됩니다.",
            True, (185, 195, 210)), (620, 270))
        s.blit(self.small_font.render("MCP 서버 URL", True, (195, 205, 220)),
               (620, 294))
        field = pygame.Rect(620, 314, 560, 46)
        pygame.draw.rect(s, (17, 19, 25), field, border_radius=5)
        pygame.draw.rect(s, (115, 175, 235), field, width=2, border_radius=5)
        text = self._fit_text(self.ha_fields[0], field.width - 22)
        s.blit(self.small_font.render(text, True, (225, 230, 240)),
               (field.x + 10, field.y + 15))
        login_button = pygame.Rect(620, 390, 270, 46)
        logout_button = pygame.Rect(910, 390, 270, 46)
        pygame.draw.rect(s, (54, 95, 135), login_button, border_radius=6)
        pygame.draw.rect(s, (75, 65, 70), logout_button, border_radius=6)
        s.blit(self.font.render("OAuth 로그인", True, (245, 248, 255)),
               (login_button.x + 84, login_button.y + 14))
        s.blit(self.font.render("로그인 정보 삭제", True, (245, 235, 235)),
               (logout_button.x + 100, logout_button.y + 14))
        s.blit(self.small_font.render(
            "로그인 승인 후 이 앱으로 돌아오세요.  ENTER: 로그인  ESC: 닫기",
            True, (175, 185, 200)), (660, 472))
