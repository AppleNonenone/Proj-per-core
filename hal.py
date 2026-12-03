"""하드웨어 추상 계층(HAL). 시뮬레이터/실기기는 이 인터페이스만 맞추면 교체 가능."""
from abc import ABC, abstractmethod

# 가상 핀 이름 -> 임시 GPIO 번호 (하드웨어 단계에서 실제 배선에 맞게 수정)
PIN_MAP = {
    "EYE_R": "GPIO12", "EYE_G": "GPIO13", "EYE_B": "GPIO19",
    "AMP_EN": "GPIO27", "MIC_ON": "GPIO22", "LCD_BL": "GPIO18",
}


class Platform(ABC):
    @abstractmethod
    def write_pin(self, name: str, value: float): ...   # 0.0~1.0 (디지털은 0/1)

    @abstractmethod
    def set_eye(self, openness: float, color: tuple): ...  # 눈 뜸 정도 0~1, RGB 0~255

    @abstractmethod
    def blink(self): ...

    @abstractmethod
    def poll_events(self) -> list: ...   # "wake" | "music" | "quit"

    @abstractmethod
    def render(self) -> float: ...       # 한 프레임 처리 후 dt(초) 반환
