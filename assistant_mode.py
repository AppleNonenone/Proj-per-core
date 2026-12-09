"""Windows tray assistant with a compact voice-and-text chat window."""
import queue
import time
from pathlib import Path


def _load_aperture_image(size, color):
    from PIL import Image, ImageChops

    image_path = Path(__file__).resolve().parent / "assets" / "aperture_eye.png"
    with Image.open(image_path) as source:
        image = source.convert("RGBA").resize(
            (size, size), Image.Resampling.LANCZOS)
    ink = image.convert("L").point(
        lambda value: min(255, max(0, 230 - value) * 255 // 210))
    ink = ImageChops.multiply(ink, image.getchannel("A"))
    overlay = Image.new("RGBA", image.size, color)
    overlay.putalpha(ink)
    image.alpha_composite(overlay)
    return image


class AssistantApp:
    WIDTH, HEIGHT = 370, 460
    AVATAR_COLORS = {
        "idle": "#64748b",
        "listen": "#5eead4",
        "think": "#facc15",
        "speak": "#c4b5fd",
        "error": "#fb7185",
    }

    def __init__(self, brain, persona):
        import tkinter as tk
        from tkinter import scrolledtext
        import pystray

        self.tk = tk
        self.brain = brain
        self.persona = persona
        self.ui_events = queue.Queue()
        self.listening_until = None
        self.awaiting_response = False
        self.response_complete = False
        self.output_audio_pending = False
        self.avatar_state = "idle"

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
        tk.Label(
            title, text=self.persona.name, fg="#e5e7eb", bg="#172033",
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w", pady=(10, 2))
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
        self.chat.vbar.configure(
            bg="#334155", activebackground="#475569",
            troughcolor="#0b1220", borderwidth=0, highlightthickness=0,
            relief="flat", width=9,
        )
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

        footer = tk.Frame(self.root, bg="#111827", padx=10, pady=8)
        footer.pack(fill="x")
        self.entry = tk.Entry(
            footer, bg="#1f2937", fg="#f9fafb", insertbackground="#f9fafb",
            relief="flat", font=("Segoe UI", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 8))
        self.entry.bind("<Return>", self._send_text)
        tk.Button(
            footer, text="전송", command=self._send_text, fg="#07131c",
            bg="#5eead4", activebackground="#99f6e4", relief="flat",
            font=("Segoe UI", 9, "bold"), padx=12, pady=6,
        ).pack(side="right")

    @staticmethod
    def _make_tray_image(color):
        return _load_aperture_image(64, color)

    def _queue_show(self, icon, item):
        del icon, item
        self.ui_events.put("show")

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
        self.entry.focus_set()

    def hide(self):
        self.root.withdraw()

    def _send_text(self, event=None):
        del event
        text = self.entry.get().strip()
        if not text:
            return "break"
        self.entry.delete(0, "end")
        self._append_message("나", text, "user")
        try:
            self.brain.send_text(text)
        except (RuntimeError, ValueError) as error:
            self._append_message("안내", str(error), "system")
        else:
            self.awaiting_response = True
            self.response_complete = False
            self._set_status("응답을 준비하고 있어요", "think")
        return "break"

    def _append_message(self, speaker, message, tag):
        self.chat.configure(state="normal")
        self.chat.insert("end", f"{speaker}: {message}\n\n", tag)
        line_count = int(self.chat.index("end-1c").split(".")[0])
        if line_count > 180:
            self.chat.delete("1.0", "30.0")
        self.chat.configure(state="disabled")
        self.chat.see("end")

    def _set_status(self, message, state=None):
        self.status.configure(text=message)
        if state is not None:
            self.avatar_state = state
            self._draw_avatar()
            if hasattr(self, "tray"):
                self.tray.icon = self._make_tray_image(
                    self._avatar_color())
        if hasattr(self, "tray"):
            self.tray.title = f"APEX - {message}"

    def _avatar_color(self):
        return self.AVATAR_COLORS.get(
            self.avatar_state, self.AVATAR_COLORS["idle"])

    def _sleep_status(self):
        return f"수면 모드 · '{self.persona.wake_word}' 호출 대기"

    def _is_asleep(self):
        return (
            self.listening_until is None
            and not self.awaiting_response
            and not self.response_complete
            and not self.output_audio_pending
            and not self.brain.is_playing
        )

    def _finish_response(self):
        self.awaiting_response = False
        self.response_complete = False
        self.output_audio_pending = False
        if self.listening_until is not None:
            self.listening_until = (
                time.monotonic() + self.persona.listen_timeout_seconds)
            self._set_status(
                "마이크 대기 중 · 이어서 말씀해도 돼요", "listen")
        else:
            self._set_status(self._sleep_status(), "idle")

    def _handle_brain_event(self, event):
        kind = event[0]
        if kind == "wake_word":
            self.brain.set_listening(True)
            self.listening_until = time.monotonic() + self.persona.listen_timeout_seconds
            self.awaiting_response = False
            self.response_complete = False
            self._set_status("호출어 인식 · 말씀해 주세요", "listen")
        elif kind == "speech_start":
            self.awaiting_response = False
            self.response_complete = False
            self.listening_until = None
            self._set_status("음성 입력 인식 중", "listen")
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
                self._append_message("나", message, "user")
            else:
                self._append_message(self.persona.name, message, "assistant")
        elif kind == "tool_result":
            name, payload = event[1], event[2]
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
                if self.listening_until is None:
                    self.listening_until = (
                        time.monotonic() + self.persona.listen_timeout_seconds)
            is_asleep = (
                kind == "status" and self._is_asleep())
            self._set_status(
                self._sleep_status() if is_asleep else event[1][:42],
                "error" if kind == "error" else self.avatar_state)
            if kind == "error":
                self._append_message("안내", event[1], "system")

    def _poll(self):
        while True:
            try:
                command = self.ui_events.get_nowait()
            except queue.Empty:
                break
            if command == "show":
                self.show()
            elif command == "exit":
                self.root.quit()
                return

        for event in self.brain.poll(0.1):
            self._handle_brain_event(event)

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
            self.brain.set_listening(False)
            self.listening_until = None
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
    from brain import FakeBrain, make_brain
    from persona import load_persona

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
