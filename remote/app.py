"""원격 어시스턴트 실행: 서버 client와 같은 UI(AssistantApp)에 RemoteBrain 을 붙인다."""


def run_remote_mode():
    from assistant.app import AssistantApp
    from common.persona import load_persona
    from remote.brain import RemoteBrain

    persona = load_persona()
    brain = RemoteBrain(persona)
    try:
        brain.start()
        app = AssistantApp(brain, persona)
        app.run()
    finally:
        brain.close()
