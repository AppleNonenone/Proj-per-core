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


def hide_own_console():
    """이 프로세스(와 그 런처)만 쓰는 콘솔 창을 숨긴다. 사용자의 터미널은 건드리지 않는다.

    venv 의 pythonw.exe 는 콘솔 서브시스템 런처라서 진짜 python.exe 를 자식으로 띄우고 둘이 같은
    콘솔을 쓴다. 그래서 '콘솔을 쓰는 프로세스가 나 하나'일 때만 숨기면 이 창이 남는다.
    나뿐이거나(더블클릭), pythonw 로 시작해 나와 내 런처뿐이면 우리가 만든 창이므로 숨긴다.
    터미널에서 python 으로 띄웠다면 셸도 같이 있어 숨기지 않는다.
    """
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = ctypes.windll.kernel32
    console = kernel32.GetConsoleWindow()
    if not console:
        return False
    processes = (ctypes.c_uint * 8)()
    count = kernel32.GetConsoleProcessList(processes, 8)
    sharing = set(processes[:min(count, 8)])
    own = {os.getpid()}
    if os.path.basename(sys.executable).lower().startswith("pythonw"):
        own.add(os.getppid())       # pythonw 로 시작했다면 부모는 셸이 아니라 우리 런처다
    if count == 0 or count > 8 or not sharing <= own:
        return False
    ctypes.windll.user32.ShowWindow(console, 0)      # SW_HIDE
    return True


def prepare_background_assistant(mutex="Local\\APEX_Assistant_Mode", log_name="apex_assistant.log"):
    """A 모드를 콘솔 없이(트레이 아이콘만) 실행하기 위한 준비.

    - pythonw.exe 로 실행되면 stdout/stderr 가 없으므로 apex_assistant.log 에 기록한다.
    - 이미 실행 중이면 두 번째 인스턴스는 조용히 종료한다.
    - 이 프로세스(와 pythonw 런처)가 만든 콘솔 창이면 숨긴다. (터미널에서 띄운 경우는 그대로 둔다)
    """
    hide_own_console()          # 중복 실행으로 곧 종료하더라도 창이 남지 않게 가장 먼저 숨긴다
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
