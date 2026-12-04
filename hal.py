"""하드웨어 추상 계층(HAL). 시뮬레이터/실기기는 이 인터페이스만 맞추면 교체 가능."""
from abc import ABC, abstractmethod
from dataclasses import dataclass

# 가상 핀 이름 -> 임시 GPIO 번호 (하드웨어 단계에서 실제 배선에 맞게 수정)
PIN_MAP = {
    "EYE_R": "GPIO12", "EYE_G": "GPIO13", "EYE_B": "GPIO19",
    "AMP_EN": "GPIO27", "MIC_ON": "GPIO22", "LCD_BL": "GPIO18",
}


@dataclass(frozen=True)
class MotorModel:
    motor_id: int
    role: str
    description: str
    default_position: float


MOTOR_MODELS = (
    MotorModel(1, "iris_size", "IRIS 동공 크기", 0.5),
    MotorModel(2, "pupil_x", "동공 X 위치", 0.5),
    MotorModel(3, "pupil_y", "동공 Y 위치", 0.5),
    MotorModel(4, "outer_cover_1", "외부 커버 연결부 1", 0.0),
    MotorModel(5, "outer_cover_2", "외부 커버 연결부 2", 0.0),
    MotorModel(6, "eye_y_rotation", "눈 Y축 회전", 0.5),
    MotorModel(7, "upper_handle", "코어 위 손잡이", 0.5),
    MotorModel(8, "lower_handle", "코어 아래 손잡이", 0.5),
    MotorModel(9, "upper_eyelid", "위 눈꺼풀", 0.0),
    MotorModel(10, "lower_eyelid", "아래 눈꺼풀", 0.0),
)
MOTOR_BY_ID = {motor.motor_id: motor for motor in MOTOR_MODELS}
MOTOR_ID_BY_ROLE = {motor.role: motor.motor_id for motor in MOTOR_MODELS}


class Platform(ABC):
    @abstractmethod
    def write_pin(self, name: str, value: float): ...   # 0.0~1.0 (디지털은 0/1)

    @abstractmethod
    def set_motor(self, motor_id: int, position: float): ...  # 정규화 위치 0.0~1.0

    @abstractmethod
    def set_eye(self, openness: float, color: tuple): ...  # 눈 뜸 정도 0~1, RGB 0~255

    @abstractmethod
    def blink(self): ...

    @abstractmethod
    def poll_events(self) -> list: ...   # "wake" | "quit"

    @abstractmethod
    def render(self) -> float: ...       # 한 프레임 처리 후 dt(초) 반환
