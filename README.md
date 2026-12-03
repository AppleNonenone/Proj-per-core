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

## Setup and run

Run `run.bat` to set up and launch the app. On first run it creates `.venv`,
installs the packages in `requirements.txt`, and downloads and extracts the
English Vosk wake-word model to `models/vosk-model-small-en-us-0.15`. Python 3
and an internet connection are required for first-time setup. The environment
and model are excluded from version control.

The Gemini API key is requested only when no key is available in the environment
or `.env`. A key entered at the prompt is saved to `.env` for later runs.
