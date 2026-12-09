"""Simulator: pygame/OpenGL 3D window + a separate Tk control panel.

The 3D model lives in its own window. Audio/model selection, meters, Home
Assistant, virtual GPIO and motor sliders live in a dark Tk panel that shares
its look with the assistant mode (see ui_common).
"""
import collections, math
from pathlib import Path

import pygame
import sounddevice as sd

from common import ui_common as ui
from common.hal import MOTOR_BY_ID, MOTOR_ID_BY_ROLE, MOTOR_MODELS, Platform, PIN_MAP
from simulator.cad_renderer import CadModel

W, H = 720, 760            # 3D window size
PANEL_WIDTH = 470          # control panel width
PINS = list(PIN_MAP)
GPIO_ROW = 20
GPIO_WIDTH = PANEL_WIDTH - 50
GPIO_LABEL_W, GPIO_VALUE_W = 150, 40
GPIO_PIN_COLOR, GPIO_MOTOR_COLOR = ui.ACCENT, "#93c5fd"
HISTORY = 600


class SimPlatform(Platform):
    def __init__(self, sleep_color=(40, 50, 90)):
        import tkinter as tk
        from tkinter import ttk
        from pygame._sdl2.video import Window

        pygame.init()
        display_info = pygame.display.Info()
        pygame.display.gl_set_attribute(pygame.GL_DEPTH_SIZE, 24)
        pygame.display.set_mode((W, H), pygame.OPENGL | pygame.DOUBLEBUF)
        pygame.display.set_caption("APEX 3D  |  [drag]=회전  [wheel]=확대/축소")
        self.model_window = Window.from_display_module()
        total = W + PANEL_WIDTH + 12
        window_x = max(0, (display_info.current_w - total) // 2)
        window_y = max(0, (display_info.current_h - H) // 2 - 20)
        self.model_window.position = (window_x, window_y)
        self.overlay = pygame.Surface((W, H), pygame.SRCALPHA, 32)
        self.cad_model = CadModel(
            Path(__file__).parent / "assets" / "personality_core_mk_iii.glb")
        self.dragging_model = False
        self.last_mouse_position = None
        self.font = pygame.font.SysFont("malgungothic,consolas", 14)
        self.small_font = pygame.font.SysFont("malgungothic,consolas", 12)
        self.clock = pygame.time.Clock()
        self.cur = {p: 0.0 for p in PINS}
        self.hist = {p: collections.deque(maxlen=HISTORY) for p in PINS}
        self.motor_hist = {
            m.motor_id: collections.deque(maxlen=HISTORY) for m in MOTOR_MODELS}
        self.motor_positions = {
            motor.motor_id: motor.default_position for motor in MOTOR_MODELS
        }
        self.open_now = 0.0
        self.col_now = [float(channel) for channel in sleep_color]
        self.col_tgt = tuple(sleep_color)
        self.blink_t = None
        self.mic_level, self.speaker_level = 0.0, 0.0
        self.input_devices, self.output_devices = [], []
        self.input_position, self.output_position = 0, 0
        self.live_models, self.model_position = [], 0
        self.device_error = None
        self.dragging_motor = None
        self._events = []
        self._syncing = False
        self._frame = 0
        self._avatar_color = None
        self._status_error = False

        self.tk = tk
        self.root = tk.Tk()
        self.root.title("APEX Control")
        self.root.configure(bg=ui.BG)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", lambda: self._events.append("quit"))
        ui.apply_dark_styles(self.root)
        self._build_panel(ttk)
        self.root.update_idletasks()
        height = min(self.root.winfo_reqheight(), display_info.current_h - 80)
        self.root.geometry(
            f"{PANEL_WIDTH}x{height}+{window_x + W + 12}+{window_y}")
        self.set_status("오디오 장치를 불러오는 중")
        self.set_ha_status("설정하려면 H 키")
        self._load_audio_devices()

    # ---------- Tk control panel ----------
    def _build_panel(self, ttk):
        tk = self.tk
        header = tk.Frame(self.root, bg=ui.HEADER, padx=12, pady=10)
        header.pack(fill="x")
        self.avatar = tk.Canvas(
            header, width=60, height=60, bg=ui.HEADER, highlightthickness=0)
        self.avatar.pack(side="left", padx=(0, 10))
        tk.Button(
            header, text="깨우기", command=lambda: self._events.append("wake"),
            fg=ui.SOFT, bg=ui.BUTTON, activebackground=ui.BUTTON_ACTIVE,
            activeforeground=ui.TEXT, relief="flat", font=("Segoe UI", 9),
            padx=10, pady=3,
        ).pack(side="right", anchor="n")
        title = tk.Frame(header, bg=ui.HEADER)
        title.pack(side="left", fill="both", expand=True)
        tk.Label(
            title, text="APEX", fg=ui.TEXT, bg=ui.HEADER,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(4, 0))
        tk.Label(
            title, text="Hardware Simulator", fg=ui.MUTED, bg=ui.HEADER,
            font=("Segoe UI", 8),
        ).pack(anchor="w")
        self.status_label = tk.Label(
            title, text="", fg=ui.ACCENT, bg=ui.HEADER, font=("Segoe UI", 9),
            wraplength=250, justify="left", anchor="w")
        self.status_label.pack(anchor="w", pady=(2, 0))

        self.body = tk.Frame(self.root, bg=ui.BG, padx=12, pady=8)
        self.body.pack(fill="both", expand=True)
        self._build_main(ttk, self.body)
        self._build_ha_page()

    def _section(self, parent, text):
        self.tk.Label(
            parent, text=text, fg=ui.MUTED, bg=ui.BG, font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(8, 2))

    def _selector(self, ttk, parent, label, handler):
        self._section(parent, label)
        box = ttk.Combobox(parent, state="readonly", style="Apex.TCombobox")
        box.pack(fill="x")
        box.bind("<<ComboboxSelected>>", lambda _e: handler(box.current()))
        return box

    def _meter(self, parent, label, color):
        tk = self.tk
        row = tk.Frame(parent, bg=ui.BG)
        row.pack(fill="x", pady=(4, 0))
        tk.Label(
            row, text=label, fg=ui.SOFT, bg=ui.BG, font=("Segoe UI", 8),
            width=8, anchor="w",
        ).pack(side="left")
        value = tk.Label(
            row, text="0%", fg=ui.SOFT, bg=ui.BG, font=("Segoe UI", 8), width=5)
        value.pack(side="right")
        canvas = tk.Canvas(
            row, height=10, bg=ui.BUTTON, highlightthickness=0)
        canvas.pack(side="left", fill="x", expand=True, padx=(0, 6))
        bar = canvas.create_rectangle(0, 0, 0, 10, fill=color, width=0)
        return canvas, bar, value

    def _build_main(self, ttk, parent):
        tk = self.tk
        self.main_page = tk.Frame(parent, bg=ui.BG)
        self.main_page.pack(fill="both", expand=True)
        page = self.main_page
        self.model_box = self._selector(
            ttk, page, "Gemini Live 모델", self._on_model_selected)
        self.input_box = self._selector(
            ttk, page, "입력 장치 (마이크)", self._on_input_selected)
        self.output_box = self._selector(
            ttk, page, "출력 장치 (스피커)", self._on_output_selected)

        self._section(page, "신호 레벨")
        self.mic_meter = self._meter(page, "마이크", "#5eead4")
        self.speaker_meter = self._meter(page, "스피커", "#c4b5fd")

        ha_row = tk.Frame(page, bg=ui.BG)
        ha_row.pack(fill="x", pady=(10, 0))
        tk.Button(
            ha_row, text="Home Assistant", command=lambda: self._events.append(
                ("open_ha_config",)),
            fg=ui.SOFT, bg=ui.BUTTON, activebackground=ui.BUTTON_ACTIVE,
            activeforeground=ui.TEXT, relief="flat", font=("Segoe UI", 9),
            padx=10, pady=3,
        ).pack(side="left")
        self.ha_label = tk.Label(
            ha_row, text="", fg=ui.OK, bg=ui.BG, font=("Segoe UI", 8),
            wraplength=290, justify="left", anchor="w")
        self.ha_label.pack(side="left", padx=(8, 0), fill="x", expand=True)

        self.tabs = ttk.Notebook(page, style="Apex.TNotebook")
        self.tabs.pack(fill="both", expand=True, pady=(12, 0))
        motor_tab = tk.Frame(self.tabs, bg=ui.PAGE, padx=10, pady=8)
        gpio_tab = tk.Frame(self.tabs, bg=ui.PAGE, padx=10, pady=8)
        self.tabs.add(motor_tab, text="모터")
        self.tabs.add(gpio_tab, text="Virtual GPIO")
        self._build_motors(ttk, motor_tab)
        self._build_gpio(gpio_tab)

    def _build_motors(self, ttk, parent):
        tk = self.tk
        self.scales, self.motor_values = {}, {}
        for motor in MOTOR_MODELS:
            row = tk.Frame(parent, bg=ui.PAGE)
            row.pack(fill="x", pady=1)
            tk.Label(
                row, text=f"{motor.motor_id:02d}  {motor.description}",
                fg=ui.SOFT, bg=ui.PAGE, font=("Segoe UI", 8), width=22,
                anchor="w",
            ).pack(side="left")
            scale = ttk.Scale(
                row, from_=0.0, to=1.0, style="Apex.Horizontal.TScale",
                command=lambda v, mid=motor.motor_id: self._on_slider(mid, v))
            scale.pack(side="left", fill="x", expand=True, padx=6)
            scale.bind("<ButtonPress-1>",
                       lambda _e, mid=motor.motor_id: self._grab(mid))
            scale.bind("<ButtonRelease-1>", lambda _e: self._grab(None))
            value = tk.Label(
                row, text="0.00", fg=ui.TEXT, bg=ui.PAGE,
                font=("Segoe UI", 8), width=5)
            value.pack(side="left")
            self.scales[motor.motor_id] = scale
            self.motor_values[motor.motor_id] = value
            self._syncing = True
            scale.set(self.motor_positions[motor.motor_id])
            self._syncing = False

    def _build_gpio(self, parent):
        """모든 가상 핀과 모터 채널을 한 줄씩 파형으로 표시한다."""
        rows = len(PINS) + len(MOTOR_MODELS)
        self.gpio_canvas = self.tk.Canvas(
            parent, width=GPIO_WIDTH, height=GPIO_ROW * rows,
            bg=ui.PAGE, highlightthickness=0)
        self.gpio_canvas.pack()
        self.gpio_items = []     # (key, kind, value_text_id, line_id)
        entries = (
            [(pin, "pin", f"{pin} ({PIN_MAP[pin]})", GPIO_PIN_COLOR)
             for pin in PINS]
            + [(m.motor_id, "motor", f"M{m.motor_id:02d} {m.description}",
                GPIO_MOTOR_COLOR) for m in MOTOR_MODELS])
        for idx, (key, kind, text, color) in enumerate(entries):
            y = idx * GPIO_ROW
            self.gpio_canvas.create_line(
                0, y + GPIO_ROW - 1, GPIO_WIDTH, y + GPIO_ROW - 1,
                fill=ui.BUTTON)
            self.gpio_canvas.create_text(
                0, y + GPIO_ROW // 2, anchor="w", fill=ui.SOFT,
                font=("Segoe UI", 8), text=text)
            value = self.gpio_canvas.create_text(
                GPIO_WIDTH, y + GPIO_ROW // 2, anchor="e", fill=ui.TEXT,
                font=("Segoe UI", 8), text="0.00")
            line = self.gpio_canvas.create_line(
                0, 0, 0, 0, fill=color, width=1)
            self.gpio_items.append((key, kind, value, line))

    def _build_ha_page(self):
        tk = self.tk
        self.ha_page = tk.Frame(self.body, bg=ui.PAGE, padx=14, pady=12)
        tk.Label(
            self.ha_page, text="Home Assistant 연결", fg=ui.TEXT,
            bg=ui.PAGE, font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w")
        tk.Label(
            self.ha_page, justify="left", anchor="w", fg=ui.MUTED, bg=ui.PAGE,
            font=("Segoe UI", 8), wraplength=PANEL_WIDTH - 70,
            text=("먼저 HA /config/www에 OAuth 메타데이터 파일을 설치하세요 "
                  "(README 참고).\nDevice Control URL을 사용하세요. 서버 주소만 "
                  "입력하면 /api/mcp/assist로 보정됩니다."),
        ).pack(anchor="w", pady=(4, 10))
        tk.Label(
            self.ha_page, text="MCP 서버 URL", fg=ui.MUTED, bg=ui.PAGE,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(0, 2))
        self.ha_entry = tk.Entry(
            self.ha_page, bg=ui.FIELD, fg="#f9fafb", insertbackground="#f9fafb",
            relief="flat", font=("Segoe UI", 10))
        self.ha_entry.pack(fill="x", ipady=8)
        self.ha_entry.bind("<Return>", lambda _e: self._ha_connect())
        self.ha_entry.bind("<Escape>", lambda _e: self.close_ha_config())
        tk.Label(
            self.ha_page, text="장기 액세스 토큰 (선택)", fg=ui.MUTED,
            bg=ui.PAGE, font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(12, 2))
        self.ha_token_entry = tk.Entry(
            self.ha_page, bg=ui.FIELD, fg="#f9fafb", insertbackground="#f9fafb",
            relief="flat", font=("Segoe UI", 10), show="\u2022")
        self.ha_token_entry.pack(fill="x", ipady=8)
        self.ha_token_entry.bind("<Return>", lambda _e: self._ha_connect())
        self.ha_token_hint = tk.Label(
            self.ha_page, justify="left", anchor="w", fg=ui.MUTED, bg=ui.PAGE,
            font=("Segoe UI", 8), wraplength=PANEL_WIDTH - 70)
        self.ha_token_hint.pack(anchor="w", pady=(4, 0))
        buttons = tk.Frame(self.ha_page, bg=ui.PAGE)
        buttons.pack(fill="x", pady=(14, 0))
        tk.Button(
            buttons, text="연결", command=self._ha_connect,
            fg="#07131c", bg=ui.ACCENT, activebackground=ui.ACCENT_ACTIVE,
            relief="flat", font=("Segoe UI", 9, "bold"), padx=12, pady=5,
        ).pack(side="left")
        tk.Button(
            buttons, text="로그인 정보 삭제", command=self._ha_disconnect,
            fg=ui.SOFT, bg=ui.BUTTON, activebackground=ui.BUTTON_ACTIVE,
            activeforeground=ui.TEXT, relief="flat", font=("Segoe UI", 9),
            padx=12, pady=5,
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            buttons, text="닫기", command=self.close_ha_config,
            fg=ui.SOFT, bg=ui.BUTTON, activebackground=ui.BUTTON_ACTIVE,
            activeforeground=ui.TEXT, relief="flat", font=("Segoe UI", 9),
            padx=12, pady=5,
        ).pack(side="right")

    # ---------- panel callbacks ----------
    def _on_model_selected(self, i):
        if 0 <= i < len(self.live_models):
            self.model_position = i
            self._events.append(("live_model", self.live_models[i]))

    def _on_input_selected(self, i):
        if 0 <= i < len(self.input_devices):
            self.input_position = i
            self._events.append(
                ("audio_device", "input", self.input_devices[i][1]))

    def _on_output_selected(self, i):
        if 0 <= i < len(self.output_devices):
            self.output_position = i
            self._events.append(
                ("audio_device", "output", self.output_devices[i][1]))

    def _grab(self, motor_id):
        self.dragging_motor = motor_id

    def _on_slider(self, motor_id, value):
        # 사용자가 직접 잡고 움직인 슬라이더만 수동 조작(override)으로 취급한다.
        # 프로그램이 값을 갱신할 때 나는 콜백은 무시해야 자동 애니메이션이 유지된다.
        if self._syncing or self.dragging_motor != motor_id:
            return
        position = max(0.0, min(1.0, float(value)))
        self.set_motor(motor_id, position)
        self._events.append(("motor_position", motor_id, position))

    def _ha_connect(self):
        url = self.ha_entry.get()
        token = self.ha_token_entry.get()
        self.close_ha_config()
        self._events.append(("ha_oauth_connect", url, token))

    def _ha_disconnect(self):
        self.close_ha_config()
        self._events.append(("ha_oauth_disconnect",))

    # ---------- state setters ----------
    def close(self):
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass
        pygame.quit()

    def _load_audio_devices(self):
        try:
            defaults = sd.default.device
            self.input_devices = ui.list_audio_devices("input", False)
            self.output_devices = ui.list_audio_devices("output", False)
            self.input_position = self._default_position(
                self.input_devices, defaults[0])
            self.output_position = self._default_position(
                self.output_devices, defaults[1])
        except sd.PortAudioError as e:
            self.device_error = str(e)
        if not self.input_devices or not self.output_devices:
            self.device_error = self.device_error or "사용 가능한 마이크 또는 스피커가 없습니다."
        for box, devices, position in (
                (self.input_box, self.input_devices, self.input_position),
                (self.output_box, self.output_devices, self.output_position)):
            box.configure(values=[d[0] for d in devices] or ["사용 가능한 장치 없음"])
            box.current(position if devices else 0)
        if self.device_error:
            self.set_status(f"오디오 장치 오류: {self.device_error}", error=True)
        else:
            self.set_status("마이크와 스피커를 선택할 수 있습니다.")

    @staticmethod
    def _default_position(devices, default_index):
        for position, (_label, index) in enumerate(devices):
            if index == default_index:
                return position
        return 0

    @property
    def input_device(self):
        if not self.input_devices:
            return None
        return self.input_devices[self.input_position][1]

    @property
    def output_device(self):
        if not self.output_devices:
            return None
        return self.output_devices[self.output_position][1]

    def set_audio_levels(self, mic, speaker):
        self.mic_level = max(0.0, min(1.0, mic))
        self.speaker_level = max(0.0, min(1.0, speaker))

    def set_live_models(self, models, selected):
        self.live_models = list(dict.fromkeys(models))
        if selected and selected not in self.live_models:
            self.live_models.insert(0, selected)
        if selected in self.live_models:
            self.model_position = self.live_models.index(selected)
        self.model_box.configure(values=self.live_models)
        if self.live_models:
            self.model_box.current(self.model_position)

    def set_status(self, message, error=False):
        self._status_error = error
        self.status_label.configure(text=message, fg=self._state_text_color())

    def _state_text_color(self):
        """상태 글자색 = 현재 눈(상태) 색. 오류면 빨강."""
        if self._status_error:
            return ui.ERROR
        return ui.hex_color(ui.readable_color(self.col_tgt))

    def set_ha_status(self, message, error=False):
        self.ha_label.configure(
            text=message[:90], fg=ui.ERROR if error else ui.OK)

    def open_ha_config(self, url, token_saved=False):
        self.main_page.pack_forget()
        self.ha_page.pack(fill="both", expand=True)
        self.ha_entry.delete(0, "end")
        self.ha_entry.insert(0, url or "")
        self.ha_token_entry.delete(0, "end")
        self.ha_token_hint.configure(text=(
            "저장된 토큰을 사용 중입니다. 비워 두면 그대로 유지하고, 새 값을 "
            "입력하면 교체합니다." if token_saved else
            "HA 프로필 > 보안 > 장기 액세스 토큰에서 발급합니다. 입력하면 OAuth "
            "로그인 없이 연결하며 만료되지 않습니다. 비워 두면 OAuth를 사용합니다."))
        self.ha_entry.focus_set()

    def close_ha_config(self):
        self.ha_page.pack_forget()
        self.main_page.pack(fill="both", expand=True)

    def write_pin(self, name, value):
        self.cur[name] = float(value)

    def set_motor(self, motor_id, position):
        if motor_id not in MOTOR_BY_ID:
            raise ValueError(f"Unknown motor ID: {motor_id}")
        if not math.isfinite(position) or not 0.0 <= position <= 1.0:
            raise ValueError("Motor position must be between 0.0 and 1.0")
        self.motor_positions[motor_id] = float(position)

    def set_eye(self, openness, color):
        self.col_tgt = color
        for role in ("iris_size", "upper_eyelid", "lower_eyelid"):
            self.motor_positions[MOTOR_ID_BY_ROLE[role]] = openness

    def blink(self):
        self.blink_t = 0.0

    # ---------- events ----------
    def poll_events(self):
        ev = []
        for e in pygame.event.get():
            position = getattr(e, "pos", None)
            if e.type in (pygame.QUIT, pygame.WINDOWCLOSE):
                ev.append("quit")
            elif e.type == pygame.KEYDOWN:
                if e.key == pygame.K_SPACE: ev.append("wake")
                elif e.key == pygame.K_ESCAPE: ev.append("quit")
                elif e.key == pygame.K_h: ev.append(("open_ha_config",))
            elif e.type == pygame.MOUSEBUTTONUP and e.button == 1:
                self.dragging_model = False
                self.last_mouse_position = None
            elif e.type == pygame.MOUSEBUTTONDOWN and e.button == 1 and position:
                self.dragging_model = True
                self.last_mouse_position = position
            elif e.type == pygame.MOUSEMOTION and self.dragging_model and position:
                if self.last_mouse_position is not None:
                    dx = position[0] - self.last_mouse_position[0]
                    dy = position[1] - self.last_mouse_position[1]
                    self.cad_model.orbit(dx, dy)
                self.last_mouse_position = position
            elif e.type == pygame.MOUSEWHEEL:
                self.cad_model.zoom(e.y)
        try:
            self.root.update()
        except self.tk.TclError:
            ev.append("quit")
        ev.extend(self._events)
        self._events.clear()
        return ev

    # ---------- rendering ----------
    def _sync_panel(self):
        self._syncing = True
        try:
            for motor_id, scale in self.scales.items():
                position = self.motor_positions[motor_id]
                if (motor_id != self.dragging_motor
                        and abs(float(scale.get()) - position) > 0.002):
                    scale.set(position)
                if motor_id != self.dragging_motor:
                    self.motor_values[motor_id].configure(text=f"{position:.2f}")
                else:
                    self.motor_values[motor_id].configure(
                        text=f"{float(scale.get()):.2f}")
        finally:
            self._syncing = False
        for (canvas, bar, value), level in (
                (self.mic_meter, self.mic_level),
                (self.speaker_meter, self.speaker_level)):
            width = max(1, canvas.winfo_width())
            canvas.coords(bar, 0, 0, width * level, 10)
            value.configure(text=f"{level * 100:.0f}%")

    def _draw_gpio(self):
        left = GPIO_LABEL_W
        right = GPIO_WIDTH - GPIO_VALUE_W
        step = (right - left) / HISTORY
        for idx, (key, kind, value_id, line) in enumerate(self.gpio_items):
            history = self.hist[key] if kind == "pin" else self.motor_hist[key]
            if not history:
                continue
            self.gpio_canvas.itemconfigure(
                value_id, text=f"{history[-1]:.2f}")
            base = idx * GPIO_ROW + GPIO_ROW - 4
            if len(history) > 1:
                coords = []
                last = len(history) - 1
                for i, value in enumerate(history):
                    coords += (right - (last - i) * step,
                               base - max(0.0, min(1.0, value)) * (GPIO_ROW - 8))
                self.gpio_canvas.coords(line, *coords)

    def _update_avatar(self):
        color = ui.readable_color(self.col_tgt)
        if color == self._avatar_color:
            return
        from PIL import ImageTk
        self._avatar_color = color
        self.status_label.configure(fg=self._state_text_color())
        self.avatar_image = ImageTk.PhotoImage(
            ui.load_aperture_image(54, color + (255,)))
        self.avatar.delete("all")
        self.avatar.create_image(31, 31, image=self.avatar_image)

    def render(self):
        dt = self.clock.tick(60) / 1000
        k = min(1.0, dt * 10)
        eye_open = min(
            self.motor_positions[MOTOR_ID_BY_ROLE["upper_eyelid"]],
            self.motor_positions[MOTOR_ID_BY_ROLE["lower_eyelid"]])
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

        for pin in PINS:
            self.hist[pin].append(self.cur[pin])
        for motor_id, position in self.motor_positions.items():
            self.motor_hist[motor_id].append(position)
        self._frame += 1
        self._sync_panel()
        if self._frame % 3 == 0:
            self._update_avatar()
            if self.tabs.index(self.tabs.select()) == 1:
                self._draw_gpio()

        self.overlay.fill((0, 0, 0, 0))
        pygame.draw.rect(self.overlay, (18, 18, 22, 190), (0, 0, W, 34))
        self.overlay.blit(self.small_font.render(
            "PERSONALITY CORE MK III  |  Drag: rotate  Wheel: zoom  "
            "SPACE: wake  ESC: quit",
            True, (210, 218, 235)), (14, 10))
        iris_color = tuple(channel / 255.0 for channel in self.col_now)
        self.cad_model.render(
            render_positions, self.overlay, (W, H), iris_color=iris_color)
        pygame.display.flip()
        return dt
