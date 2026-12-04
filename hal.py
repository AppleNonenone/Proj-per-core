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


MOTOR_MODELS = (
    MotorModel(1, "iris_size", "IRIS pupil size"),
    MotorModel(2, "pupil_x", "Pupil X position"),
    MotorModel(3, "pupil_y", "Pupil Y position"),
    MotorModel(4, "outer_cover_1", "Outer eye cover linkage 1"),
    MotorModel(5, "outer_cover_2", "Outer eye cover linkage 2"),
    MotorModel(6, "eye_y_rotation", "Eye Y-axis rotation"),
    MotorModel(7, "upper_handle", "Core upper handle"),
    MotorModel(8, "lower_handle", "Core lower handle"),
    MotorModel(9, "upper_eyelid", "Upper eyelid"),
    MotorModel(10, "lower_eyelid", "Lower eyelid"),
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
