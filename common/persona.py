import json
import os
import re
from dataclasses import dataclass


from common.paths import PERSONA_PATH
REQUIRED_EYE_STATES = ("sleep", "wake", "listen", "think", "speak")


@dataclass(frozen=True)
class Persona:
    name: str
    model: str
    language_code: str
    voice: str
    wake_word: str
    personality_prompt: str
    listen_timeout_seconds: float
    eye_colors: dict[str, tuple[int, int, int]]
    named_eye_colors: dict[str, tuple[int, int, int]]
    korean_name: str = ""   # 한국어 호칭. 이 이름으로 부르면 한국어 인격으로 대화한다 (선택)

    @property
    def korean_display_name(self):
        """부르는 말에서 호격 조사를 뗀 이름 (춘식아 -> 춘식이, 철수야 -> 철수)."""
        name = self.korean_name
        if len(name) > 2 and name.endswith("아"):
            return name[:-1] + "이"
        if len(name) > 2 and name.endswith("야"):
            return name[:-1]
        return name


def _required_text(data, key, section):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"persona.json: '{section}.{key}' must be a non-empty string")
    return value.strip()


def _optional_text(data, key, section):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ValueError(f"persona.json: '{section}.{key}' must be a string")
    return value.strip()


def _read_colors(value, section):
    if not isinstance(value, dict) or not value:
        raise ValueError(f"persona.json: '{section}' must be a non-empty RGB object")
    colors = {}
    for name, rgb in value.items():
        if (not isinstance(name, str) or not isinstance(rgb, list) or len(rgb) != 3
                or any(type(channel) is not int or not 0 <= channel <= 255 for channel in rgb)):
            raise ValueError(
                f"persona.json: '{section}.{name}' must be three integers from 0 to 255")
        colors[name.lower()] = tuple(rgb)
    return colors


def load_persona(path=PERSONA_PATH):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("agent"), dict):
        raise ValueError("persona.json must contain an 'agent' object")

    agent = data["agent"]
    eye_colors = _read_colors(data.get("eye_colors"), "eye_colors")
    missing_states = set(REQUIRED_EYE_STATES) - eye_colors.keys()
    if missing_states:
        raise ValueError(f"persona.json is missing eye states: {', '.join(sorted(missing_states))}")

    timeout = data.get("listen_timeout_seconds")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("persona.json: 'listen_timeout_seconds' must be greater than zero")

    wake_word = _required_text(agent, "wake_word", "agent")
    if not re.fullmatch(r"[A-Za-z]+(?: [A-Za-z]+)*", wake_word):
        raise ValueError("persona.json: 'agent.wake_word' must contain English words")

    return Persona(
        name=_required_text(agent, "name", "agent"),
        model=_required_text(agent, "model", "agent"),
        language_code=_required_text(agent, "language_code", "agent"),
        voice=_required_text(agent, "voice", "agent"),
        wake_word=wake_word,
        personality_prompt=_required_text(agent, "personality_prompt", "agent"),
        listen_timeout_seconds=float(timeout),
        eye_colors=eye_colors,
        named_eye_colors=_read_colors(data.get("named_eye_colors"), "named_eye_colors"),
        korean_name=_optional_text(agent, "korean_name", "agent"),
    )


def save_persona_model(model, path=PERSONA_PATH):
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Live model must be a non-empty string")
    path = os.fspath(path)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("agent"), dict):
        raise ValueError("persona.json must contain an 'agent' object")

    data["agent"]["model"] = model.strip()
    temporary_path = path + ".tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(temporary_path, path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)
