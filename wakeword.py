import json
import queue
import re
import threading
import time
from pathlib import Path


WAKE_WORD = "APEX"
SAMPLE_RATE = 16000


def contains_wake_word(text, wake_word=WAKE_WORD):
    words = re.findall(r"[a-z]+", text.lower())
    target = re.findall(r"[a-z]+", wake_word.lower())
    if not target:
        return False
    variants = [target]
    if target == ["wheatley"]:
        variants.append(["wheat", "lee"])
    return any(
        words[index:index + len(variant)] == variant
        for variant in variants
        for index in range(len(words) - len(variant) + 1)
    )


def _wake_word_end(result, wake_word):
    target = re.findall(r"[a-z]+", wake_word.lower())
    if not target:
        return None
    variants = [target]
    if target == ["wheatley"]:
        variants.append(["wheat", "lee"])
    recognized = result.get("result", []) or []
    words = [
        re.findall(r"[a-z]+", token.get("word", "").lower())
        for token in recognized
    ]
    for variant in variants:
        for index in range(len(words) - len(variant) + 1):
            if words[index:index + len(variant)] == [[word] for word in variant]:
                try:
                    return float(recognized[index + len(variant) - 1]["end"])
                except (KeyError, TypeError, ValueError):
                    return None
    return None


class WakeWordDetector:
    def __init__(self, model_path, on_wake, on_error, wake_word=WAKE_WORD):
        from vosk import KaldiRecognizer, Model, SetLogLevel

        model_path = Path(model_path)
        if not model_path.is_dir():
            raise FileNotFoundError(f"Vosk model directory not found: {model_path}")
        SetLogLevel(-1)
        self._model = Model(str(model_path))
        self.wake_word = wake_word
        wake_phrase = " ".join(re.findall(r"[a-z]+", wake_word.lower()))
        alternatives = [wake_phrase, "[unk]"]
        if wake_phrase == "wheatley":
            alternatives.append("wheat lee")
        grammar = json.dumps(alternatives)
        self._recognizer = KaldiRecognizer(self._model, SAMPLE_RATE, grammar)
        self._recognizer.SetWords(True)
        self._on_wake, self._on_error = on_wake, on_error
        self._audio = queue.Queue(maxsize=128)
        self._closed = False
        self._overflow_reported = False
        self._last_wake = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(self, data, captured_at=None):
        if self._closed:
            return
        try:
            self._audio.put_nowait((
                data, time.monotonic() if captured_at is None else captured_at))
        except queue.Full:
            if not self._overflow_reported:
                self._overflow_reported = True
                self._on_error("APEX 감지 오디오가 밀리고 있습니다.")

    def close(self):
        self._closed = True
        try:
            self._audio.put_nowait(None)
        except queue.Full:
            try:
                self._audio.get_nowait()
            except queue.Empty:
                pass
            self._audio.put_nowait(None)
        self._thread.join(timeout=1)

    def _run(self):
        try:
            segment_start = None
            while True:
                audio = self._audio.get()
                if audio is None:
                    return
                data, captured_at = audio
                if segment_start is None:
                    segment_start = captured_at
                if self._recognizer.AcceptWaveform(data):
                    result = json.loads(self._recognizer.Result())
                    text = result.get("text", "")
                    now = time.monotonic()
                    if (contains_wake_word(text, self.wake_word)
                            and now - self._last_wake > 3):
                        word_end = _wake_word_end(result, self.wake_word)
                        if word_end is not None:
                            self._last_wake = now
                            self._on_wake(text, segment_start + word_end)
                    segment_start = None
        except (RuntimeError, ValueError) as e:
            self._on_error(f"{self.wake_word} 감지 실패: {e}")
