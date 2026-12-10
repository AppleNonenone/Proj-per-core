"""APEX entry point.

  python main.py --mode hardware    3D hardware simulator          (package: simulator/)
  python main.py --mode assistant   tray voice assistant           (package: assistant/)
  python main.py --mode remote      remote assistant: connects to the server's assistant (package: remote/)

Shared code (Gemini brain, wake word, Home Assistant, persona) is in common/, and the
M5Stack Atom EchoS3R Wi-Fi audio endpoint (PC server + firmware) is in m5echo/.
"""
import argparse
import os
import sys


def prepare_background_assistant(mutex="Local\\APEX_Assistant_Mode", log_name="apex_assistant.log"):
    """A 모드를 콘솔 없이(트레이 아이콘만) 실행하기 위한 준비.

    - pythonw.exe 로 실행되면 stdout/stderr 가 없으므로 apex_assistant.log 에 기록한다.
    - 이미 실행 중이면 두 번째 인스턴스는 조용히 종료한다.
    - 이 프로세스가 직접 만든 콘솔 창이면 숨긴다. (터미널에서 띄운 경우는 그대로 둔다)
    """
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW(None, False, mutex)
        if kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            return False                        # 로그를 건드리기 전에 종료
    if (sys.stdout is None or sys.stderr is None
            or os.path.basename(sys.executable).lower().startswith("pythonw")):
        log_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), log_name)
        log = open(log_path, "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log
    if os.name == "nt":
        console = kernel32.GetConsoleWindow()
        if console:
            processes = (ctypes.c_uint * 2)()
            if kernel32.GetConsoleProcessList(processes, 2) == 1:
                ctypes.windll.user32.ShowWindow(console, 0)   # SW_HIDE
    return True


def main():
    parser = argparse.ArgumentParser(description="APEX 실행 모드")
    parser.add_argument(
        "--mode", choices=("hardware", "assistant", "remote"), default="hardware",
        help="hardware: 기존 시뮬레이터, assistant: Windows 트레이 음성 비서(서버 client), "
             "remote: 서버 client에 접속하는 원격 어시스턴트",
    )
    parser.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.mode == "assistant":
        if not prepare_background_assistant():
            return
        from assistant.app import run_assistant_mode
        run_assistant_mode()
    elif args.mode == "remote":
        if not prepare_background_assistant("Local\\APEX_Remote_Mode", "apex_remote.log"):
            return
        from remote.app import run_remote_mode
        run_remote_mode()
    else:
        from simulator.app import run_hardware_mode
        run_hardware_mode()


if __name__ == "__main__":
    main()
