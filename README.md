# Core Simulator

## Persona and appearance

Edit [`persona.json`](./persona.json) to change the agent without editing Python:

- `agent.model`: default Gemini Live model. Changing the model in the UI saves it here.
- `agent.personality_prompt`: response style and instructions.
- `agent.name`, `agent.language_code`, `agent.voice`, `agent.wake_word`: identity and speech settings.
- `eye_colors`: RGB values for the sleep, wake, listen, think, and speak states.
- `named_eye_colors`: colors available to the eye-color tool.
- `listen_timeout_seconds`: idle time before returning to sleep.

RGB channels are integers from `0` to `255`. The API key belongs in `.env`, not in
`persona.json`. The optional `GEMINI_LIVE_MODEL` process environment variable
overrides the model in `persona.json`.

## Local wake-word model

The English Vosk model is stored locally at
`models/vosk-model-small-en-us-0.15` and is excluded from version control. If it
is missing, download and extract
[`vosk-model-small-en-us-0.15.zip`](https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip)
to that directory.

Run the app with `run.bat`, or start it with
`.venv\Scripts\python.exe main.py`.
