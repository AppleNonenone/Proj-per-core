import json
import queue
import re
import threading
import time
from pathlib import Path


WAKE_WORD = "APEX"
SAMPLE_RATE = 16000
# 호출어를 이루는 각 단어의 인식 신뢰도 하한. 높일수록 오인식이 줄고 호출이 까다로워진다.
MIN_WORD_CONF = 0.85
MIN_AVG_CONF = 0.92
_TOKEN = re.compile(r"[a-z]+|[가-힣]+")


# [unk] 가 없는 모델(한국어 small)에서 호출어 외의 말을 흡수하는 '미끼' 단어들.
# 문법에 호출어만 두면 아무 소리나 호출어로 잘못 인식되므로, 흔한 말을 함께 넣어
# 다른 말은 이 단어들로 인식되게 한다. 모델 어휘에 없는 단어는 자동으로 제외한다.
_DECOY_WORDS = """
안녕 안녕하세요 오늘 날씨 어때요 어때 불 켜 켜줘 꺼 꺼줘 거실 방 주방 화장실 지금 몇 시
시간 알려 알려줘 음악 틀어 틀어줘 볼륨 올려 내려 그래 네 아니 아니요 응 뭐 뭐해 왜 어디
누구 언제 어떻게 이거 저거 그거 좋아 싫어 고마워 미안 괜찮아 맞아 정말 진짜 그럼 그리고
하지만 근데 나 너 우리 저 당신 사람 친구 엄마 아빠 집 학교 회사 밥 물 커피 차 사과 영화
노래 게임 공부 일 오늘은 내일 어제 아침 저녁 밤 주말 봄 여름 가을 겨울 비 눈 바람 더워
추워 배고파 졸려 피곤해 사랑 행복 슬퍼 기뻐 화나 무서워 도와줘 해줘 가자 와 가 먹어 자
일어나 앉아 서 기다려 잠깐 빨리 천천히 많이 조금 아주 너무 제일 가장 하나 둘 셋 넷 다섯
여섯 일곱 여덟 아홉 열 백 천 만 문 창문 에어컨 선풍기 히터 텔레비전 티비 전등 조명 커튼
청소 세탁 요리 날씨는 뉴스 알람 타이머 전화 문자 메시지
""".split()


# 영어 호출어가 여러 단어일 때("hey apex") 함께 넣는 짧은 말. 문법에 호출어만 있으면
# "the apex" 처럼 앞에 다른 소리가 붙은 말까지 "hey apex" 로 끼워 맞춰 인식된다.
_EN_DECOY_WORDS = """
a an the and uh um oh at is it to of he she say my ok okay so hay day they play
""".split()


def _tokens(text):
    return _TOKEN.findall(text.lower())


def wake_variants(name):
    """호출어가 인식될 수 있는 단어열 목록. 한국어 이름이 '이'로 끝나면 '이' 뗀 형태도 허용한다 (춘식이 -> 춘식)."""
    target = _tokens(name)
    if not target:
        return []
    variants = [target]
    last = target[-1]
    if re.fullmatch(r"[가-힣]{3,}", last):
        stems = []
        if last[-1] in "아야":          # 호격 조사: 춘식아 -> 춘식, 춘식이
            stems += [last[:-1], last[:-1] + "이"]
        elif last.endswith("이"):       # 춘식이 -> 춘식
            stems.append(last[:-1])
        for stem in stems:
            if stem != last:
                variants.append(target[:-1] + [stem])
    return variants


def contains_wake_word(text, wake_word=WAKE_WORD):
    words = _tokens(text)
    return any(
        words[index:index + len(variant)] == variant
        for variant in wake_variants(wake_word)
        for index in range(len(words) - len(variant) + 1)
    )


def _wake_word_span(result, wake_word):
    """인식 결과에서 호출어의 (시작, 끝) 초 단위 시각. 찾지 못하거나 신뢰도가 낮으면 None."""
    recognized = result.get("result", []) or []
    words = [_tokens(token.get("word", "")) for token in recognized]
    for variant in wake_variants(wake_word):
        for index in range(len(words) - len(variant) + 1):
            if words[index:index + len(variant)] == [[word] for word in variant]:
                try:
                    confs = [float(recognized[index + i].get("conf", 1.0))
                             for i in range(len(variant))]
                    if min(confs) < MIN_WORD_CONF or sum(confs) / len(confs) < MIN_AVG_CONF:
                        continue
                    return (float(recognized[index]["start"]),
                            float(recognized[index + len(variant) - 1]["end"]))
                except (KeyError, TypeError, ValueError):
                    return None
    return None


class _Stream:
    """하나의 언어 모델 + 호출어 인식기."""

    def __init__(self, model_path, wake_word, language):
        from vosk import KaldiRecognizer, Model

        model_path = Path(model_path)
        if not model_path.is_dir():
            raise FileNotFoundError(f"Vosk model directory not found: {model_path}")
        self.model = Model(str(model_path))
        self.wake_word, self.language = wake_word, language
        if self.model.vosk_model_find_word("[unk]") >= 0:
            # [unk] 가 있는 모델: 호출어만 찾도록 문법을 제한해 가볍고 정확하게 인식한다.
            phrases = self._known_phrases(wake_word)
            parts = list(dict.fromkeys(
                word for phrase in phrases if " " in phrase for word in phrase.split()))
            decoys = [
                word for word in dict.fromkeys(parts + _EN_DECOY_WORDS)
                if parts and word not in phrases
                and self.model.vosk_model_find_word(word) >= 0]
            grammar = json.dumps(phrases + decoys + ["[unk]"], ensure_ascii=False)
            self.recognizer = KaldiRecognizer(self.model, SAMPLE_RATE, grammar)
        else:
            # [unk] 가 없는 모델(한국어 small): 호출어만 문법에 두면 아무 소리나
            # 호출어로 인식된다. 자유 인식은 이름을 놓치므로, 미끼 단어를 함께 넣는다.
            phrases = self._known_phrases(wake_word)
            decoys = [
                word for word in dict.fromkeys(_DECOY_WORDS)
                if word not in phrases and self.model.vosk_model_find_word(word) >= 0]
            grammar = json.dumps(phrases + decoys, ensure_ascii=False)
            self.recognizer = KaldiRecognizer(self.model, SAMPLE_RATE, grammar)
        self.recognizer.SetWords(True)
        self.segment_start = None

    def _known_phrases(self, wake_word):
        """모델 어휘에 있는 단어로만 이루어진 호출어 형태 (없는 단어는 인식될 수 없다)."""
        phrases = [
            " ".join(variant) for variant in wake_variants(wake_word)
            if all(self.model.vosk_model_find_word(word) >= 0 for word in variant)]
        if not phrases:
            raise ValueError(f"호출어 '{wake_word}'가 모델 어휘에 없습니다.")
        return phrases


class WakeWordDetector:
    """영어 호출어(필수)와 한국어 호출어(선택)를 같은 마이크 입력에서 동시에 감시한다.

    on_wake(text, wake_ended_at, wake_started_at, language) 로 알린다.
    language 는 "en" 또는 "ko".
    """

    def __init__(self, model_path, on_wake, on_error, wake_word=WAKE_WORD,
                 korean_model_path=None, korean_name=""):
        from vosk import SetLogLevel

        SetLogLevel(-1)
        self.wake_word = wake_word
        self._streams = [_Stream(model_path, wake_word, "en")]
        if korean_name and korean_model_path:
            try:
                self._streams.append(_Stream(korean_model_path, korean_name, "ko"))
            except Exception as e:
                on_error(f"한국어 호출어({korean_name}) 사용 불가: {e}")
        self._on_wake, self._on_error = on_wake, on_error
        self._audio = queue.Queue(maxsize=128)
        self._closed = False
        self._overflow_reported = False
        self._last_wake = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def korean_enabled(self):
        return any(stream.language == "ko" for stream in self._streams)

    def set_on_wake(self, on_wake):
        """호출어를 알릴 대상을 바꾼다 (미리 읽어 둔 인식기를 나중에 어느 소스에 붙일 때)."""
        self._on_wake = on_wake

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
            while True:
                audio = self._audio.get()
                if audio is None:
                    return
                data, captured_at = audio
                for stream in self._streams:
                    if stream.segment_start is None:
                        stream.segment_start = captured_at
                    if not stream.recognizer.AcceptWaveform(data):
                        continue
                    result = json.loads(stream.recognizer.Result())
                    text = result.get("text", "")
                    now = time.monotonic()
                    if (contains_wake_word(text, stream.wake_word)
                            and now - self._last_wake > 3):
                        span = _wake_word_span(result, stream.wake_word)
                        if span is not None:
                            self._last_wake = now
                            self._on_wake(
                                text, stream.segment_start + span[1],
                                stream.segment_start + span[0], stream.language)
                    stream.segment_start = None
        except (RuntimeError, ValueError) as e:
            self._on_error(f"{self.wake_word} 감지 실패: {e}")
