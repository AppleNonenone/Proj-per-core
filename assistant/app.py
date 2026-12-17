"""Windows tray assistant with a compact voice window."""
import queue
import time

from common.ui_common import (
    apply_dark_styles, hex_color, readable_color, list_audio_devices as _list_audio_devices,
    load_aperture_image as _load_aperture_image,
)


def _round_slider(tk, parent, bg="#0b1220"):
    """0~100 슬라이더: 양끝이 둥근 막대 위에서 둥근 손잡이를 끈다. tk.Scale 처럼 get/set 을 가진다."""
    radius, height, margin = 8, 24, 10

    class RoundSlider(tk.Canvas):
        def __init__(self):
            super().__init__(parent, height=height, bg=bg, highlightthickness=0,
                             takefocus=1, cursor="hand2")
            self.value = 0
            self.bind("<Configure>", lambda _e: self._draw())
            self.bind("<ButtonPress-1>", self._drag)
            self.bind("<B1-Motion>", self._drag)
            self.bind("<Left>", lambda _e: self.set(self.value - 5))
            self.bind("<Right>", lambda _e: self.set(self.value + 5))

        def get(self):
            return self.value

        def set(self, value):
            self.value = min(100, max(0, int(value)))
            self._draw()

        def _drag(self, event):
            self.focus_set()
            span = max(1, self.winfo_width() - 2 * margin)
            self.set(round((event.x - margin) / span * 100))

        def _draw(self):
            self.delete("all")
            right = max(margin + 1, self.winfo_width() - margin)
            x, y = margin + (right - margin) * self.value / 100, height / 2
            self.create_line(margin, y, right, y, width=6, capstyle="round", fill="#263248")
            if self.value:
                self.create_line(margin, y, x, y, width=6, capstyle="round", fill="#38bdf8")
            self.create_oval(x - radius, y - radius, x + radius, y + radius,
                             fill="#e5e7eb", outline="")

    return RoundSlider()


class AssistantApp:
    WIDTH, HEIGHT = 370, 560
    THINK_TIMEOUT = 30.0      # 응답 대기 중 아무 신호가 없을 때 포기하는 시간(초)
    TOOL_IDLE_TIMEOUT = 6.0   # 도구 실행 후 추가 응답이 없으면 완료로 보는 시간(초)
    ERROR_COLOR = (251, 113, 133)
    MUTED_HEX = "#ef4444"     # 마이크 음소거 중에는 눈/상태 글자/트레이를 이 색으로 표시
    # 아바타 상태 -> persona.json eye_colors 키 (H 모드 눈 색과 동일한 색 체계)
    STATE_EYE_KEY = {
        "idle": "sleep", "wake": "wake", "listen": "listen",
        "think": "think", "speak": "speak",
    }
    WAKE_FLASH_SECONDS = 0.9

    def __init__(self, brain, persona):
        import tkinter as tk
        from tkinter import scrolledtext
        import pystray

        self.tk = tk
        self.settings_open = False
        self.brain = brain
        self.persona = persona
        self.ui_events = queue.Queue()
        self.listening_until = None
        self.awaiting_response = False
        self.response_complete = False
        self.output_audio_pending = False
        self.avatar_state = "idle"
        self.custom_color = None   # set_eye_color 도구로 지정된 색 (listen/speak에 적용)
        self.wake_at = 0.0
        self.woken_by = ""         # 이번 대화를 깨운 호출어 (버튼이면 "버튼")
        self.woken_korean = False  # 이번 대화의 상대가 한국어 이름(춘식이)인가
        self.last_activity = time.monotonic()
        self.tool_done_pending = False

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#111827")
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self._build_window(scrolledtext)

        self.tray = pystray.Icon(
            "apex-assistant",
            self._make_tray_image(self._avatar_color()),
            f"APEX - {self._sleep_status()}",
            menu=pystray.Menu(
                pystray.MenuItem("대화창 열기", self._queue_show, default=True),
                pystray.MenuItem(
                    "마이크 음소거", self._queue_mute,
                    checked=lambda item: getattr(self.brain, "muted", False)),
                pystray.MenuItem("종료", self._queue_exit),
            ),
        )
        self.tray.run_detached(setup=self._show_tray_icon)
        self.root.after(100, self._poll)

    def _build_window(self, scrolledtext):
        tk = self.tk
        header = tk.Frame(self.root, bg="#172033", padx=12, pady=10)
        header.pack(fill="x")

        self.avatar = tk.Canvas(
            header, width=68, height=68, bg="#172033",
            highlightthickness=0)
        self.avatar.pack(side="left", padx=(0, 10))
        self._draw_avatar()
        window_actions = tk.Frame(header, bg="#172033")
        window_actions.pack(side="right", anchor="n")
        tk.Button(
            window_actions, text="—", command=self.hide,
            fg="#cbd5e1", bg="#263248", activebackground="#334155",
            relief="flat", font=("Segoe UI", 10), width=2,
        ).pack(side="left", padx=(4, 0))

        title = tk.Frame(header, bg="#172033")
        title.pack(side="left", fill="both", expand=True)
        self.title_label = tk.Label(
            title, text=self._title_text(),
            fg="#e5e7eb", bg="#172033",
            font=("Segoe UI", 13, "bold"))
        self.title_label.pack(anchor="w", pady=(10, 2))
        self.status = tk.Label(
            title, text=self._sleep_status(), fg="#5eead4",
            bg="#172033", font=("Segoe UI", 9), wraplength=190,
            justify="left", anchor="w",
        )
        self.status.pack(anchor="w")

        self.chat = scrolledtext.ScrolledText(
            self.root, wrap="word", state="disabled", height=14,
            bg="#0b1220", fg="#e5e7eb", insertbackground="#e5e7eb",
            relief="flat", padx=12, pady=10, font=("Segoe UI", 10),
        )
        self.chat.vbar.pack_forget()  # 스크롤 바 숨김 (마우스 휠 스크롤은 유지)
        self.chat.frame.configure(
            bg="#0b1220", borderwidth=0, highlightthickness=0, relief="flat")
        self.chat.pack(fill="both", expand=True, padx=10, pady=(10, 8))
        self.chat.tag_configure("user", foreground="#7dd3fc")
        self.chat.tag_configure(
            "user", justify="right", lmargin1=36, lmargin2=36, rmargin=10)
        self.chat.tag_configure("assistant", foreground="#c4b5fd")
        self.chat.tag_configure(
            "assistant", justify="left", lmargin1=10, lmargin2=10, rmargin=36)
        self.chat.tag_configure("system", foreground="#fda4af")
        self.chat.tag_configure("tool", foreground="#fcd34d")
        self.chat.tag_configure("home_assistant", foreground="#86efac")

        self.footer = tk.Frame(self.root, bg="#111827", padx=10, pady=8)
        self.footer.pack(fill="x")
        self.settings_button = tk.Button(
            self.footer, text="\u2699", command=self._toggle_settings,
            fg="#cbd5e1", bg="#263248", activebackground="#334155",
            activeforeground="#e5e7eb", relief="flat",
            font=("Segoe UI Symbol", 13), width=3, pady=0,
        )
        self.settings_button.pack(side="right")
        self.mute_button = tk.Button(
            self.footer, command=self._toggle_mute,
            fg="#cbd5e1", bg="#263248", activebackground="#334155",
            activeforeground="#e5e7eb", relief="flat",
            font=("Segoe UI Symbol", 12), width=3, pady=0,
        )
        self.mute_button.pack(side="right", padx=(0, 6))
        self._refresh_mute_button()
        self._build_settings_page()

    def _build_settings_page(self):
        from tkinter import ttk

        tk = self.tk
        apply_dark_styles(self.root)

        self.settings_outer = tk.Frame(self.root, bg="#0b1220")
        self.settings_canvas = tk.Canvas(
            self.settings_outer, bg="#0b1220", highlightthickness=0, height=120)
        self.settings_canvas.pack(fill="both", expand=True)
        self.settings_page = tk.Frame(
            self.settings_canvas, bg="#0b1220", padx=14, pady=12)
        page_window = self.settings_canvas.create_window(
            (0, 0), window=self.settings_page, anchor="nw")
        self.settings_page.bind("<Configure>", lambda _e: self.settings_canvas.configure(
            scrollregion=self.settings_canvas.bbox("all")))
        self.settings_canvas.bind("<Configure>", lambda e: self.settings_canvas.itemconfigure(
            page_window, width=e.width))
        self.root.bind_all("<MouseWheel>", self._on_settings_wheel, add="+")
        self.root.bind_class("TCombobox", "<MouseWheel>", lambda _e: "break")
        tk.Label(
            self.settings_page, text="설정", fg="#e5e7eb", bg="#0b1220",
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        self.model_box = self._settings_row(
            ttk, "Gemini Live 모델", self._on_model_selected)
        self.input_box = self._settings_row(
            ttk, "입력 장치 (마이크)", self._on_input_selected)
        self.output_box = self._settings_row(
            ttk, "출력 장치 (스피커)", self._on_output_selected)
        self.model_values, self.input_devices, self.output_devices = [], [], []
        tk.Label(
            self.settings_page, text="마이크 음소거", fg="#94a3b8", bg="#0b1220",
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(14, 2))
        self.mute_frame = tk.Frame(self.settings_page, bg="#0b1220")
        self.mute_frame.pack(fill="x")
        self._mute_shown = None
        self._mute_vars = {}
        if hasattr(self.brain, "set_admin"):
            self._build_admin_grant_section()
        if hasattr(self.brain, "set_echo_volume") and not hasattr(self.brain, "admin_state"):
            self._build_volume_section(self.settings_page)
        tk.Label(
            self.settings_page, text="Home Assistant", fg="#94a3b8", bg="#0b1220",
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(14, 2))
        self.ha_button = tk.Button(
            self.settings_page, text="Home Assistant 재접속",
            command=self._on_ha_reconnect,
            fg="#e5e7eb", bg="#263248", activebackground="#334155",
            activeforeground="#e5e7eb", relief="flat", font=("Segoe UI", 10),
            pady=6,
        )
        self.ha_button.pack(fill="x")

        self.panel_title = tk.Label(
            self.settings_page, text=self._panel_text("title"), fg="#94a3b8",
            bg="#0b1220", font=("Segoe UI", 9))
        self.panel_title.pack(anchor="w", pady=(14, 2))
        echo_row = tk.Frame(self.settings_page, bg="#0b1220")
        echo_row.pack(fill="x")
        self.echo_dot = tk.Canvas(
            echo_row, width=12, height=12, bg="#0b1220", highlightthickness=0)
        self.echo_dot.pack(side="left", padx=(0, 6))
        self.echo_label = tk.Label(
            echo_row, text="", fg="#e5e7eb", bg="#0b1220",
            font=("Segoe UI", 10), anchor="w", justify="left", wraplength=240)
        self.echo_label.pack(side="left", fill="x", expand=True)
        self.echo_button = tk.Button(
            self.settings_page, text=self._panel_text("button"),
            command=self._on_echo_reconnect,
            fg="#e5e7eb", bg="#263248", activebackground="#334155",
            activeforeground="#e5e7eb", relief="flat", font=("Segoe UI", 10),
            pady=6,
        )
        self.echo_button.pack(fill="x", pady=(6, 0))
        self._echo_shown = None
        if hasattr(self.brain, "admin_state"):     # 원격 어시스턴트: 권한이 있을 때만 보인다
            self._build_admin_section()
        elif hasattr(self.brain, "location_entries"):
            self._build_location_section(self.settings_page)
        if hasattr(self.brain, "set_name"):
            tk.Label(
                self.settings_page, text="이 기기 이름 (서버에 표시)", fg="#94a3b8",
                bg="#0b1220", font=("Segoe UI", 9),
            ).pack(anchor="w", pady=(14, 2))
            name_row = tk.Frame(self.settings_page, bg="#0b1220")
            name_row.pack(fill="x")
            self.name_entry = tk.Entry(
                name_row, bg="#1f2937", fg="#e5e7eb", insertbackground="#e5e7eb",
                relief="flat", font=("Segoe UI", 10))
            self.name_entry.pack(side="left", fill="x", expand=True, ipady=4)
            self.name_entry.bind("<Return>", lambda _e: self._on_name_apply())
            tk.Button(
                name_row, text="변경", command=self._on_name_apply,
                fg="#e5e7eb", bg="#263248", activebackground="#334155",
                activeforeground="#e5e7eb", relief="flat", font=("Segoe UI", 10),
                width=6,
            ).pack(side="left", padx=(6, 0))

    def _location_focused(self):
        """위치 입력칸에 입력 중이면 목록을 다시 그려 입력을 날리지 않는다."""
        focus = self.root.focus_get()
        return focus is not None and str(focus).startswith(str(self.location_frame))

    def _on_settings_wheel(self, event):
        if not self.settings_open:
            return
        canvas = self.settings_canvas
        top, bottom = canvas.yview()
        if top <= 0.0 and bottom >= 1.0:
            return          # 한 화면에 다 들어가면 스크롤하지 않는다
        canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    # ---------- 기기 위치 (서버 client 전용) ----------
    LOCATION_PRESETS = ("거실", "침실")     # 기본으로 알려진 구역 (그 밖의 구역 이름도 직접 입력할 수 있다)

    def _section_label(self, parent, text):
        self.tk.Label(
            parent, text=text, fg="#94a3b8", bg="#0b1220", font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(14, 2))

    def _check_row(self, parent, text, value, handler):
        """체크박스 한 줄. handler(새 값) 을 부른다."""
        var = self.tk.BooleanVar(value=value)
        self.tk.Checkbutton(
            parent, text=text, variable=var, command=lambda: handler(var.get()),
            fg="#e5e7eb", bg="#0b1220", selectcolor="#1f2937",
            activebackground="#0b1220", activeforeground="#e5e7eb",
            font=("Segoe UI", 10), anchor="w", highlightthickness=0,
        ).pack(fill="x")

    # ---------- 관리 권한 부여 (A 모드) ----------
    def _build_admin_grant_section(self):
        self._section_label(self.settings_page, "원격 기기 관리 권한 (전체 기기 설정 허용)")
        self.admin_grant_frame = self.tk.Frame(self.settings_page, bg="#0b1220")
        self.admin_grant_frame.pack(fill="x")
        self._admin_grant_shown = None

    def _refresh_admin_grants(self):
        entries = self.brain.admin_entries()        # [(이름, 권한, 접속 중)]
        if entries == self._admin_grant_shown:
            return
        self._admin_grant_shown = entries
        for child in self.admin_grant_frame.winfo_children():
            child.destroy()
        for name, granted, online in entries:
            self._check_row(
                self.admin_grant_frame, name + ("" if online else " · 오프라인"), granted,
                lambda on, n=name: self.brain.set_admin(n, on))
        if not entries:
            self.tk.Label(
                self.admin_grant_frame, text="연결된 원격 어시스턴트 없음", fg="#64748b",
                bg="#0b1220", font=("Segoe UI", 9), anchor="w",
            ).pack(fill="x")

    # ---------- Echo 소리 크기 ----------
    def _build_volume_section(self, parent):
        tk = self.tk
        self._section_label(parent, "Echo 소리 크기")
        self.volume_scales, self._volume_held = {}, False
        for kind, label in (("alert", "알림음"), ("voice", "목소리")):
            row = tk.Frame(parent, bg="#0b1220")
            row.pack(fill="x")
            tk.Label(
                row, text=label, fg="#e5e7eb", bg="#0b1220", font=("Segoe UI", 9),
                width=7, anchor="w",
            ).pack(side="left")
            scale = _round_slider(tk, row)
            scale.pack(side="left", fill="x", expand=True)
            scale.bind("<ButtonPress-1>",
                       lambda _e: setattr(self, "_volume_held", True), add="+")
            for event in ("<ButtonRelease-1>", "<KeyRelease>"):
                scale.bind(event, lambda _e, k=kind: self._on_volume_set(k), add="+")
            self.volume_scales[kind] = scale

    def _on_volume_set(self, kind):
        self._volume_held = False
        self.brain.set_echo_volume(kind, self.volume_scales[kind].get())

    def _refresh_volumes(self):
        volumes = self.brain.echo_volumes()
        if volumes is None or self._volume_held:
            return
        for kind, scale in self.volume_scales.items():
            if scale.get() != volumes[kind]:
                scale.set(volumes[kind])

    # ---------- 전체 기기 관리 (R 모드, 권한을 받은 경우) ----------
    def _build_admin_section(self):
        tk = self.tk
        self.admin_holder = tk.Frame(self.settings_page, bg="#0b1220")
        self.admin_holder.pack(fill="x")
        tk.Frame(self.admin_holder, bg="#0b1220", height=1).pack()   # 비어도 높이가 줄게 한다
        self.admin_frame = tk.Frame(self.admin_holder, bg="#0b1220")
        self._section_label(self.admin_frame, "전체 기기 마이크 음소거 (관리)")
        self.admin_mute_frame = tk.Frame(self.admin_frame, bg="#0b1220")
        self.admin_mute_frame.pack(fill="x")
        self._admin_mute_shown = None
        self._build_location_section(self.admin_frame)
        self._build_volume_section(self.admin_frame)
        tk.Button(
            self.admin_frame, text="서버의 기기 전체 재연결",
            command=lambda: self.brain.admin_command("reconnect"),
            fg="#e5e7eb", bg="#263248", activebackground="#334155",
            activeforeground="#e5e7eb", relief="flat", font=("Segoe UI", 10), pady=6,
        ).pack(fill="x", pady=(10, 0))

    def _refresh_admin_section(self):
        state = self.brain.admin_state
        if state is None:
            self.admin_frame.pack_forget()
            self._admin_mute_shown = self._locations_shown = None
            return
        if not self.admin_frame.winfo_manager():
            self.admin_frame.pack(fill="x")
        mutes = [tuple(row) for row in state["mutes"]]
        if mutes != self._admin_mute_shown:
            self._admin_mute_shown = mutes
            for child in self.admin_mute_frame.winfo_children():
                child.destroy()
            for target, label, muted in mutes:
                self._check_row(
                    self.admin_mute_frame, label, muted,
                    lambda on, t=target: self.brain.set_admin_mute(t, on))
        if not self._location_focused():
            self._refresh_locations()
        self._refresh_volumes()

    def _build_location_section(self, parent):
        tk = self.tk
        self._section_label(parent, "기기 위치 (Home Assistant 기본 제어 구역)")
        self.location_frame = tk.Frame(parent, bg="#0b1220")
        self.location_frame.pack(fill="x")
        self._locations_shown = None

    def _refresh_locations(self, force=False):
        """PC와 접속한 기기마다 위치 입력칸을 만든다. 기기 목록이 바뀌었을 때만 다시 그린다."""
        from tkinter import ttk

        entries = self.brain.location_entries()     # [(이름, 위치, 접속 중인가, 종류)]
        if not force and entries == self._locations_shown:
            return
        self._locations_shown = entries
        for child in self.location_frame.winfo_children():
            child.destroy()
        known = list(self.LOCATION_PRESETS)
        for _name, place, _online, _kind in entries:
            if place and place not in known:
                known.append(place)
        for name, place, online, kind in entries:
            row = self.tk.Frame(self.location_frame, bg="#0b1220")
            row.pack(fill="x", pady=2)
            self.tk.Label(
                row, text=f"{name}" + (f" ({kind})" if kind else "")
                + ("" if online else " · 오프라인"),
                fg="#e5e7eb" if online else "#64748b", bg="#0b1220",
                font=("Segoe UI", 9), width=18, anchor="w",
            ).pack(side="left")
            box = ttk.Combobox(row, values=known, style="Apex.TCombobox", width=12)
            box.set(place)
            box.pack(side="left", fill="x", expand=True)
            apply = lambda _e=None, _n=name, _b=box: self._on_location_set(_n, _b.get())
            box.bind("<<ComboboxSelected>>", apply)
            box.bind("<Return>", apply)
            box.bind("<FocusOut>", apply)

    def _on_location_set(self, name, place):
        saved = self.brain.set_location(name, place)
        if saved is not None:
            self._set_status(f"위치 저장: {name} → {saved}"[:42])
            self._locations_shown = None        # 다음 갱신에서 값/목록을 다시 맞춘다

    def _title_text(self):
        name = getattr(self.brain, "display_name", "")
        return self.persona.name + (f" · {name}" if name else "")

    def _on_name_apply(self):
        ok, message = self.brain.set_name(self.name_entry.get())
        if ok:
            self.title_label.configure(text=self._title_text())
            self.panel_title.configure(text=self._panel_text("title"))
        self._set_status(message[:42], None if ok else "error")
        self._append_message("연결", message, "home_assistant" if ok else "system")

    ECHO_STATUS = {      # 상태 코드 -> (점 색, 표시 문구)
        "connected": ("#4ade80", "연결됨"),
        "waiting": ("#fcd34d", "장치 대기 중"),
        "error": ("#fb7185", "서버 오류 (포트를 열지 못함)"),
        "disabled": ("#64748b", "사용 안 함 (APEX_DEVICE_TOKEN 없음)"),
    }
    DEFAULT_PANEL = {
        "title": "원격 기기 (Echo / assist)", "button": "기기 재연결",
        "reconnect": "재연결을 시도합니다. 기기가 몇 초 안에 다시 접속합니다.",
    }

    def _panel_text(self, key):
        panel = getattr(self.brain, "device_panel", None) or {}
        return panel.get(key) or self.DEFAULT_PANEL.get(key) or self.ECHO_STATUS[key][1]

    def _refresh_echo_status(self):
        state, name, port = self.brain.device_status()
        if (state, name, port) == self._echo_shown:
            return
        self._echo_shown = (state, name, port)
        color = self.ECHO_STATUS[state][0]
        text = self._panel_text(state)
        if state == "connected" and name:
            text = f"{text}: {name}"
        if port and state != "disabled":
            text += f" · 포트 {port}"
        self.echo_dot.delete("all")
        self.echo_dot.create_oval(1, 1, 11, 11, fill=color, outline=color)
        self.echo_label.configure(text=text)
        self.echo_button.configure(
            state="disabled" if state == "disabled" else "normal")

    def _on_echo_reconnect(self):
        if self.brain.reconnect_device():
            self._set_status("재연결 중")
            self._append_message(
                "연결", self._panel_text("reconnect"), "home_assistant")
        else:
            self._set_status("재연결할 수 없음", "error")
            self._append_message(
                "연결", "재연결할 수 없습니다: APEX_DEVICE_TOKEN이 설정되어 있지 않습니다.",
                "system")

    def _on_ha_reconnect(self):
        if self.brain.reconnect_home_assistant():
            self._set_status("Home Assistant 재접속 중")
            self._append_message(
                "Home Assistant", "재접속을 시도합니다. (대화 세션도 새로 연결됩니다)",
                "home_assistant")
        else:
            self._set_status("Home Assistant 주소 없음", "error")
            self._append_message(
                "Home Assistant",
                "재접속할 수 없습니다: Home Assistant 주소(HA_MCP_URL)가 설정되어 있지 않습니다.",
                "system")
        self._close_settings()

    def _settings_row(self, ttk, label, handler):
        self.tk.Label(
            self.settings_page, text=label, fg="#94a3b8", bg="#0b1220",
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(8, 2))
        box = ttk.Combobox(
            self.settings_page, state="readonly", style="Apex.TCombobox")
        box.pack(fill="x")
        box.bind("<<ComboboxSelected>>", lambda _e: handler(box.current()))
        return box

    def _toggle_settings(self):
        if self.settings_open:
            self._close_settings()
        else:
            self._open_settings()

    def _open_settings(self):
        models = list(self.brain.available_models)
        if self.brain.model not in models:
            models.insert(0, self.brain.model)
        self.model_values = models
        self.input_devices = _list_audio_devices("input")
        self.output_devices = _list_audio_devices("output")

        def position(devices, current):
            for i, (_label, index) in enumerate(devices):
                if index == current:
                    return i
            return 0

        self.model_box.configure(values=models)
        self.model_box.current(models.index(self.brain.model))
        self.input_box.configure(values=[d[0] for d in self.input_devices])
        self.input_box.current(
            position(self.input_devices, self.brain.input_device))
        self.output_box.configure(values=[d[0] for d in self.output_devices])
        self.output_box.current(
            position(self.output_devices, self.brain.output_device))

        self._echo_shown = None
        self._mute_shown = None
        self._refresh_mute_list()
        self._refresh_management(force=True)
        if hasattr(self, "name_entry"):
            self.name_entry.delete(0, "end")
            self.name_entry.insert(0, self.brain.name)
        self.panel_title.configure(text=self._panel_text("title"))
        self.title_label.configure(text=self._title_text())
        self._refresh_echo_status()
        self.chat.pack_forget()
        self.settings_outer.pack(
            fill="both", expand=True, padx=10, pady=(10, 8), before=self.footer)
        self.settings_canvas.yview_moveto(0)
        self.settings_button.configure(text="\u2190")
        self.settings_open = True

    def _refresh_management(self, force=False):
        """설정 화면의 관리 항목(권한, 위치, 소리 크기)을 최신 상태로 맞춘다."""
        if hasattr(self, "admin_frame"):
            self._refresh_admin_section()
            return
        if hasattr(self, "admin_grant_frame"):
            self._refresh_admin_grants()
        if hasattr(self, "volume_scales"):
            self._refresh_volumes()
        if hasattr(self, "location_frame") and (force or not self._location_focused()):
            self._refresh_locations(force=force)

    def _close_settings(self):
        self.settings_outer.pack_forget()
        self.chat.pack(
            fill="both", expand=True, padx=10, pady=(10, 8), before=self.footer)
        self.settings_button.configure(text="\u2699")
        self.settings_open = False

    def _on_model_selected(self, i):
        self._apply_model(self.model_values[i])

    def _on_input_selected(self, i):
        self._apply_device("input", self.input_devices[i][1])

    def _on_output_selected(self, i):
        self._apply_device("output", self.output_devices[i][1])

    def _apply_model(self, model):
        self.brain.set_model(model)
        self._set_status(f"Live 모델 변경 중: {model}"[:42])

    def _apply_device(self, direction, device_index):
        if direction == "input":
            self.brain.set_audio_devices(input_device=device_index)
        else:
            self.brain.set_audio_devices(output_device=device_index)
        self._set_status("입력 장치를 변경했습니다." if direction == "input"
                         else "출력 장치를 변경했습니다.")

    @staticmethod
    def _make_tray_image(color):
        return _load_aperture_image(64, color)

    def _queue_show(self, icon, item):
        del icon, item
        self.ui_events.put("show")

    def _queue_mute(self, icon, item):
        del icon, item
        self.ui_events.put("mute")

    def _refresh_mute_button(self):
        muted = getattr(self.brain, "muted", False)
        self.mute_button.configure(
            text="\U0001F507" if muted else "\U0001F3A4",
            bg="#7f1d1d" if muted else "#263248",
            activebackground="#991b1b" if muted else "#334155")

    def _toggle_mute(self):
        muted = not getattr(self.brain, "muted", False)
        old_sleep_status = self._sleep_status()
        was_playing = self.brain.is_playing     # 음소거 효과음이 재생 상태에 섞이기 전의 값
        self.brain.set_muted(muted)
        message, state = self.status.cget("text"), self.avatar_state
        if muted and self.brain.uses_local_mic():
            # 말하는 중(speech_start 뒤)에는 listening_until 이 None 이어도 두뇌는 듣고 있다.
            self.brain.set_listening(False)
            self.listening_until = None
            if state in ("listen", "wake"):
                if was_playing:
                    message, state = "음성으로 답변 중", "speak"
                elif self.awaiting_response:
                    message, state = "응답을 준비하고 있어요", "think"
                else:
                    message, state = self._sleep_status(), "idle"
        if message == old_sleep_status:     # 수면 안내 문구는 음소거 여부에 맞춰 항상 바꾼다
            message = self._sleep_status()
        if self._is_asleep():
            message, state = self._sleep_status(), "idle"
        self._refresh_mute_button()
        self._set_status(message, state)        # 색을 바로 다시 칠한다
        if hasattr(self, "tray"):
            self.tray.update_menu()

    def _refresh_mute_list(self):
        """설정의 마이크 음소거 목록: 이 PC + 연결된 기기들 (바뀐 경우에만 다시 그린다)."""
        brain, tk = self.brain, self.tk
        devices = sorted(brain.connected_devices()) if hasattr(
            brain, "connected_devices") else []
        muted_devices = (
            frozenset(brain.muted_devices()) if hasattr(brain, "muted_devices")
            else frozenset())
        signature = (bool(getattr(brain, "muted", False)), tuple(devices),
                     muted_devices)
        if signature == self._mute_shown:
            return
        self._mute_shown = signature
        for child in self.mute_frame.winfo_children():
            child.destroy()
        rows = [("이 PC 마이크", signature[0], self._toggle_mute)]
        for name in devices:
            rows.append((
                name, name in muted_devices,
                lambda n=name: brain.set_device_muted(
                    n, not brain.is_device_muted(n))))
        for label, muted, handler in rows:
            var = tk.BooleanVar(value=muted)
            tk.Checkbutton(
                self.mute_frame, text=label, variable=var, command=handler,
                fg="#e5e7eb", bg="#0b1220", selectcolor="#1f2937",
                activebackground="#0b1220", activeforeground="#e5e7eb",
                font=("Segoe UI", 10), anchor="w", highlightthickness=0,
            ).pack(fill="x")
        if not devices:
            tk.Label(
                self.mute_frame, text="연결된 기기 없음", fg="#64748b",
                bg="#0b1220", font=("Segoe UI", 9), anchor="w",
            ).pack(fill="x")

    def _queue_exit(self, icon, item):
        del icon, item
        self.ui_events.put("exit")

    @staticmethod
    def _show_tray_icon(icon):
        icon.visible = True

    def _position_window(self):
        x = max(0, self.root.winfo_screenwidth() - self.WIDTH - 18)
        y = max(0, self.root.winfo_screenheight() - self.HEIGHT - 55)
        self.root.geometry(f"{self.WIDTH}x{self.HEIGHT}+{x}+{y}")

    def show(self):
        self._position_window()
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)

    def hide(self):
        self.root.withdraw()

    def _append_message(self, speaker, message, tag):
        self.chat.configure(state="normal")
        self.chat.insert("end", f"{speaker}: {message}\n\n", tag)
        line_count = int(self.chat.index("end-1c").split(".")[0])
        if line_count > 180:
            self.chat.delete("1.0", "30.0")
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def _set_status(self, message, state=None):
        self.status.configure(text=message, fg=self._avatar_color())
        if state is not None:
            self.avatar_state = state
            self.status.configure(fg=self._avatar_color())
            self._notify_device(message)
            self._draw_avatar()
            if hasattr(self, "tray"):
                self.tray.icon = self._make_tray_image(
                    self._avatar_color())
        if hasattr(self, "tray"):
            self.tray.title = f"APEX - {message}"

    def _notify_device(self, message):
        """M5 장치에 현재 상태를 알린다 (장치가 연결돼 있지 않으면 무시된다)."""
        if self.avatar_state == "error":
            key, rgb = "error", self.ERROR_COLOR
        else:
            key = self.STATE_EYE_KEY.get(self.avatar_state, "sleep")
            rgb = self.persona.eye_colors[key]
        self.brain.set_device_state(
            "sleep" if key == "sleep" else key, rgb, message)

    def _avatar_color(self):
        if getattr(self.brain, "muted", False):
            return self.MUTED_HEX
        if self.avatar_state == "error":
            rgb = self.ERROR_COLOR
        else:
            key = self.STATE_EYE_KEY.get(self.avatar_state, "sleep")
            rgb = self.persona.eye_colors[key]
            if self.custom_color and key in ("listen", "speak"):
                rgb = self.custom_color
        return hex_color(readable_color(rgb))

    def _sleep_status(self):
        if getattr(self.brain, "muted", False):
            return "마이크 음소거됨 · 호출어를 듣지 않습니다"
        return f"수면 모드 · '{self.persona.wake_word}' 호출 대기"

    def _is_asleep(self):
        return (
            self.listening_until is None
            and not self.awaiting_response
            and not self.response_complete
            and not self.output_audio_pending
            and not self.brain.is_playing
            and not self.brain.is_listening    # 말하는 중에는 타이머가 없어도 수면이 아니다
        )

    def _local_mic_muted(self):
        return getattr(self.brain, "muted", False) and self.brain.uses_local_mic()

    def _finish_response(self):
        self.tool_done_pending = False
        self.awaiting_response = False
        self.response_complete = False
        self.output_audio_pending = False
        if self.listening_until is not None:
            self.listening_until = (
                time.monotonic() + self.persona.listen_timeout_seconds)
            self._set_status(
                "마이크 대기 중 · 이어서 말씀해도 돼요", "listen")
        elif self.brain.is_listening:       # 말하는 도중에 앞 응답이 끝난 경우
            self._set_status("음성 입력 인식 중", "listen")
        else:
            self._set_status(self._sleep_status(), "idle")

    def _handle_brain_event(self, event):
        kind = event[0]
        if kind in ("speech_start", "speech_end", "audio_start", "text",
                    "tool", "tool_result", "turn_done"):
            self.last_activity = time.monotonic()
        if kind in ("speech_start", "speech_end"):
            self.tool_done_pending = False
        if kind == "admin_mute_pc":         # 권한을 받은 원격 어시스턴트의 요청
            if event[1] != getattr(self.brain, "muted", False):
                self._toggle_mute()
            return
        if kind == "device_mute":
            name, muted = event[1], event[2]
            self._append_message(
                "안내", f"{name} 마이크 {'음소거' if muted else '음소거 해제'}", "system")
            if (muted and self.listening_until is not None
                    and self.brain.is_listening_on(name)):
                self.brain.set_listening(False)     # 첫 클릭이 시작한 대화 대기를 취소
                self.listening_until = None
                self.awaiting_response = False
                self._set_status(self._sleep_status(), "idle")
            return
        if (kind in ("wake_word", "speech_start", "speech_end", "speech_cancel")
                and self._local_mic_muted()):
            self.brain.set_listening(False)     # 음소거 직전에 쌓인 마이크 이벤트는 버린다
            return
        if kind == "wake_word" or (
                kind == "button" and event[1] == "click" and self._is_asleep()):
            self.brain.set_listening(True)
            self.listening_until = time.monotonic() + self.persona.listen_timeout_seconds
            self.awaiting_response = False
            self.response_complete = False
            self.wake_at = time.monotonic()
            if kind == "wake_word":
                self.woken_by = event[1]
            else:       # 원격 어시스턴트의 호출은 버튼 신호에 호출어가 실려 온다
                self.woken_by = (event[2] if len(event) > 2 else "") or "버튼"
            korean_name = self.persona.korean_name
            self.woken_korean = bool(korean_name) and (
                self.woken_by == korean_name
                or (kind == "button" and len(event) > 3 and event[3] == "ko"))
            self._set_status(
                (f"'{self.woken_by}' 호출" if self.woken_by != "버튼" else "버튼 호출")
                + " · 말씀해 주세요", "wake")
        elif kind == "speech_start":
            self.awaiting_response = False
            self.response_complete = False
            self.listening_until = None
            self._set_status("음성 입력 인식 중", "listen")
        elif kind == "speech_cancel":
            # 잡음/잔향이었음: 응답을 기다리지 않고 대기 타이머를 다시 시작
            self.listening_until = (
                time.monotonic() + self.persona.listen_timeout_seconds)
            self._set_status("마이크 대기 중 · 이어서 말씀해도 돼요", "listen")
        elif kind == "speech_end":
            self.awaiting_response = True
            self.response_complete = False
            self.listening_until = (
                time.monotonic() + self.persona.listen_timeout_seconds)
            self._set_status("응답을 준비하고 있어요", "think")
        elif kind == "audio_start":
            self.output_audio_pending = True
            self._set_status("음성으로 답변 중", "speak")
        elif kind == "turn_done":
            self.awaiting_response = False
            self.response_complete = True
            if self.output_audio_pending or self.brain.is_playing:
                self.output_audio_pending = True
                self._set_status("음성으로 답변 중", "speak")
            else:
                self._finish_response()
        elif kind == "text":
            speaker, message = event[1], event[2]
            if speaker == "user":
                device = event[3] if len(event) > 3 and event[3] else ""
                origin = " · ".join(part for part in (device, self.woken_by) if part)
                self._append_message(
                    f"나 ({origin})" if origin else "나", message, "user")
            else:
                self._append_message(
                    self.persona.korean_display_name if self.woken_korean
                    else self.persona.name,
                    message, "assistant")
        elif kind == "tool":
            if event[1] == "set_eye_color" and isinstance(event[2], dict):
                self.custom_color = self.persona.named_eye_colors.get(
                    str(event[2].get("color", "")).lower(), self.custom_color)
                self._set_status(self.status.cget("text"), self.avatar_state)
        elif kind == "tool_result":
            name, payload = event[1], event[2]
            self.tool_done_pending = True
            if isinstance(payload, dict) and "result" in payload:
                self._append_message(
                    "완료", f"{str(name).replace('_', ' ')} 완료", "tool")
        elif kind == "ha_status":
            message, is_error = event[1], event[2]
            is_asleep = self._is_asleep()
            self._set_status(
                self._sleep_status() if is_asleep else message[:42],
                "error" if is_error else "idle" if is_asleep
                else self.avatar_state)
            self._append_message(
                "Home Assistant", message, "system" if is_error
                else "home_assistant")
        elif kind in ("status", "error"):
            if kind == "error":
                self.awaiting_response = False
                self.response_complete = False
                if self.listening_until is None and not self._local_mic_muted():
                    self.listening_until = (
                        time.monotonic() + self.persona.listen_timeout_seconds)
            is_asleep = (
                kind == "status" and self._is_asleep())
            self._set_status(
                self._sleep_status() if is_asleep else event[1][:42],
                "error" if kind == "error" else self.avatar_state)
            if kind == "error":
                self._append_message("안내", event[1], "system")

    def _check_stalled_response(self):
        """응답 대기('생각 중') 상태가 끝나지 않는 경우를 정리한다.

        - 도구(예: Home Assistant)를 실행했는데 말 없이 끝난 경우:
          turn_done 이 오지 않아도 TOOL_IDLE_TIMEOUT 뒤 완료로 처리.
        - 그 외 아무 신호도 없는 경우: THINK_TIMEOUT 뒤 오류로 처리.
        """
        if (not self.awaiting_response or self.output_audio_pending
                or self.brain.is_playing):
            return
        idle = time.monotonic() - self.last_activity
        if self.tool_done_pending and idle > self.TOOL_IDLE_TIMEOUT:
            self._finish_response()
        elif idle > self.THINK_TIMEOUT:
            self._finish_response()
            self._set_status("응답이 없어 대기 상태로 돌아갑니다", "error")
            self._append_message(
                "안내", "Gemini 응답이 없어 대기 상태로 돌아갔습니다.", "system")

    def _poll(self):
        while True:
            try:
                command = self.ui_events.get_nowait()
            except queue.Empty:
                break
            if command == "show":
                self.show()
            elif command == "mute":
                self._toggle_mute()
            elif command == "exit":
                self.root.quit()
                return

        for event in self.brain.poll(0.1):
            self._handle_brain_event(event)

        if (self.avatar_state == "wake"
                and time.monotonic() - self.wake_at > self.WAKE_FLASH_SECONDS):
            self._set_status(self.status.cget("text"), "listen")
        self._check_stalled_response()
        if self.settings_open:      # 설정 화면이 열려 있으면 Echo 상태를 실시간 갱신
            self._refresh_echo_status()
            self._refresh_mute_list()
            self._refresh_management()
        if self.output_audio_pending and not self.brain.is_playing:
            self.output_audio_pending = False
        if (self.response_complete and not self.output_audio_pending
                and not self.brain.is_playing):
            self._finish_response()
        if (self.listening_until is not None
                and not self.awaiting_response
                and not self.response_complete
                and not self.output_audio_pending
                and not self.brain.is_playing
                and time.monotonic() >= self.listening_until):
            if self.brain.is_listening:     # 잠든 상태에서 난 오류의 타이머는 소리 없이 정리
                self.brain.play_sleep_chime()
            self.brain.set_listening(False)
            self.listening_until = None
            self._set_status(self._sleep_status(), "idle")
        # 안전장치: 두뇌는 듣지 않고 할 일도 없는데 대화 색이 남아 있으면 수면으로 되돌린다
        if (self.avatar_state in ("wake", "listen", "think", "speak")
                and self._is_asleep()):
            self._set_status(self._sleep_status(), "idle")
        self.root.after(100, self._poll)

    def _draw_avatar(self):
        canvas = self.avatar
        canvas.delete("all")
        from PIL import ImageTk

        self.avatar_image = ImageTk.PhotoImage(
            _load_aperture_image(58, self._avatar_color()))
        canvas.create_image(34, 34, image=self.avatar_image)

    def run(self):
        try:
            self.root.mainloop()
        finally:
            self.tray.stop()
            try:
                self.root.destroy()
            except self.tk.TclError:
                pass


def run_assistant_mode():
    from common.brain import FakeBrain, make_brain
    from common.persona import load_persona

    persona = load_persona()
    brain = make_brain(persona)
    try:
        brain.start()
        app = AssistantApp(brain, persona)
        if isinstance(brain, FakeBrain):
            app._set_status("데모 모드 · 마이크 비활성", "idle")
            app._append_message(
                "안내", "Gemini API 키가 없어 음성 인식과 응답은 비활성 상태입니다.",
                "system")
        app.run()
    finally:
        brain.close()
