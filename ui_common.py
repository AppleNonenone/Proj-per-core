"""Shared Tk look-and-feel and audio-device helpers for assistant and hardware UIs."""
from pathlib import Path

BG = "#111827"          # window / footer
HEADER = "#172033"      # header band
PAGE = "#0b1220"        # content pages
FIELD = "#1f2937"       # inputs
BUTTON = "#263248"
BUTTON_ACTIVE = "#334155"
ACCENT = "#5eead4"
ACCENT_ACTIVE = "#99f6e4"
TEXT = "#e5e7eb"
MUTED = "#94a3b8"
SOFT = "#cbd5e1"
ERROR = "#fb7185"
OK = "#86efac"


def readable_color(rgb, min_luma=0.55):
    """어두운 상태색(예: 수면)을 어두운 배경 위에서도 읽을 수 있게 밝힌다. (r,g,b) 반환."""
    r, g, b = (max(0, min(255, int(c))) for c in rgb)
    for _ in range(20):
        if (0.299 * r + 0.587 * g + 0.114 * b) / 255 >= min_luma:
            break
        r, g, b = (c + (255 - c) // 6 + 4 for c in (r, g, b))
        r, g, b = min(r, 255), min(g, 255), min(b, 255)
    return r, g, b


def hex_color(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(c))) for c in rgb)


def load_aperture_image(size, color):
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


def list_audio_devices(direction, include_default=True):
    """[(label, device index)] of usable input/output devices.

    With include_default the first entry is ("시스템 기본", None).
    """
    import sounddevice as sd

    devices = [("시스템 기본", None)] if include_default else []
    key = "max_input_channels" if direction == "input" else "max_output_channels"
    check = (sd.check_input_settings if direction == "input"
             else sd.check_output_settings)
    rate = 16000 if direction == "input" else 24000
    try:
        for index, device in enumerate(sd.query_devices()):
            if device[key] < 1:
                continue
            try:
                check(device=index, channels=1, samplerate=rate, dtype="int16")
            except sd.PortAudioError:
                continue
            host = sd.query_hostapis(device["hostapi"])["name"]
            devices.append((f"{device['name']} ({host})", index))
    except sd.PortAudioError:
        pass
    return devices


def apply_dark_styles(root):
    """Dark ttk styles shared by both modes (combobox, tabs, sliders)."""
    from tkinter import ttk

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        "Apex.TCombobox", fieldbackground=FIELD, background=BUTTON,
        foreground="#f9fafb", arrowcolor=SOFT, bordercolor=BUTTON_ACTIVE,
        lightcolor=FIELD, darkcolor=FIELD, selectbackground=FIELD,
        selectforeground="#f9fafb")
    style.map("Apex.TCombobox",
              fieldbackground=[("readonly", FIELD)],
              foreground=[("readonly", "#f9fafb")])
    style.configure(
        "Apex.TNotebook", background=BG, borderwidth=0, bordercolor=BG,
        lightcolor=BG, darkcolor=BG, tabmargins=(0, 0, 0, 0))
    style.configure(
        "Apex.TNotebook.Tab", background=BUTTON, foreground=SOFT,
        padding=(14, 5), borderwidth=0, font=("Segoe UI", 9))
    style.map("Apex.TNotebook.Tab",
              background=[("selected", PAGE)],
              foreground=[("selected", ACCENT)])
    style.configure(
        "Apex.Horizontal.TScale", background=SOFT, troughcolor=BUTTON,
        bordercolor=BUTTON, lightcolor=SOFT, darkcolor=SOFT)
    root.option_add("*TCombobox*Listbox.background", FIELD)
    root.option_add("*TCombobox*Listbox.foreground", "#f9fafb")
    root.option_add("*TCombobox*Listbox.selectBackground", BUTTON_ACTIVE)
