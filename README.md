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

## Motor model

The HAL defines ten logical motor channels in `hal.py`: 1 iris size, 2 pupil X,
3 pupil Y, 4 eye-surround panel X, 5 eye-surround panel Y, 6 central-axis
rotation, 7 lower handle, 8 upper handle, 9 lower eyelid, and 10 upper eyelid. The
Gemini agent can call `set_motor_position`
with a motor ID and normalized target from `0.0` to `1.0`. The ten motor
sliders in the simulator can also be dragged to set positions directly; manual
slider positions take precedence over automatic gaze and eye-state animation.
Motors 2–6 use `0.5` as their center or neutral position. Eye openness drives
the iris and both eyelid channels unless the agent explicitly overrides them.
Side shell panels remain fixed.
Motor tool calls require Gemini Live; `FakeBrain` does not generate replies.
During wake/listen/think/speak, the core adds a smooth, bounded motion on the
eye X/Y, matching eye-surround panel X/Y, and central rotation channels. An
explicit agent motor command takes precedence over that automatic motion.
While speaking, the lower and upper handles gesture in opposite directions in
sync with the speaker output level, then return to neutral; manual handle
overrides remain in control.

Motors 2/3 move the pupil; motors 4/5 move the separate white eye-surround panel
on matching X/Y axes. Motor 6 rotates the eye, inner face plate, eyelids, and
gimbal together around Y, while excluding the eye-surround panel, side shells,
and handles.

The simulator loads the STEP-derived `assets/personality_core_mk_iii.glb` as
the 3D assembly. Drag over the model to orbit and use the mouse wheel to zoom.
Each motor target is shown in the panel and drives its assigned assembly
component. The CAD file does not define simulator joint constraints, so motion
axes and travel use conservative clearance limits rather than a full physics
solver. Pupil/panel translation and central rotation share a travel envelope
that increases as the eyelids open. The display names for motors 9 and 10 are
swapped as requested, but their existing animation assignments are unchanged:
motor 9 moves the fused upper-lid shell, and motor 10 moves a separate
generated lower-lid arc. The
STEP assembly has no native independent lower-lid part or full collision
solver. Iris size changes only the pupil aperture, never the eye or iris
assembly scale.

The expanded simulator travel is: pupil radius 6–34 mm; pupil and eye-surround
panel X/Y targets ±12 mm, central rotation ±12° before the clearance envelope;
upper/lower handle assemblies pivot together around their modeled X-axis
bearing lines through ±18°; upper lid up to 32 mm and lower lid up to 16 mm.
These are visualization ranges, not calibrated hardware limits.

Wake detection accepts finalized wake-word results, ignores speaker playback
in half-duplex mode, and removes the wake word itself from audio sent to Gemini.
Gemini receives audio only after three consecutive microphone blocks exceed
the default RMS threshold of 250, with a short pre-speech buffer to preserve
the start of the utterance. The app explicitly ends each detected audio stream
so Gemini can complete the turn. Set `VAD_THRESHOLD` to tune microphone sensitivity.
Without an API key (or with `--fake`), `FakeBrain` is silent and does not
synthesize demo replies.

These are logical channel assignments, not physical GPIO, driver, or servo-angle
settings. Map and calibrate them in the hardware platform implementation to
match the selected motors, driver, and mechanism.

## Setup and run

Run `run.bat` to set up the app, then choose the hardware simulator or Windows
assistant mode. On first run it creates `.venv`, installs the packages in
`requirements.txt`, and downloads and extracts the English Vosk wake-word model
to `models/vosk-model-small-en-us-0.15`. Python 3 and an internet connection are
required for first-time setup. You can also launch a mode directly with
`.venv\Scripts\python.exe main.py --mode hardware` or
`.venv\Scripts\python.exe main.py --mode assistant`; hardware mode remains the
default when `--mode` is omitted. The simulator uses the bundled GLB directly.
The environment and downloaded wake-word model are excluded from version
control.

The Gemini API key is requested only when no key is available in the environment
or `.env`. A key entered at the prompt is saved to `.env` for later runs.
The simulator opens two windows: a 3D model window (drag to orbit, wheel to
zoom) and a separate dark control panel styled like the assistant mode. The
panel has Gemini Live model, microphone and speaker drop-downs, signal meters,
a Home Assistant button, and **모터** / **Virtual GPIO** tabs. `SPACE` wakes the
core, `H` opens the Home Assistant page, and closing either window exits the app.

## Windows assistant mode

Assistant mode starts minimized to a notification-area icon and keeps running
when its compact voice window is hidden. Click the tray icon to open the
bottom-right window; use its minimize button to return to the tray or choose
**종료** in the tray menu to exit. The window shows a small 2D core-like avatar
and concise listening, speaking, and task status. Use **설정** at the bottom
right to select the microphone, speaker, and Gemini Live model. The assistant
uses voice input only; it has no typed chat or conversation-history panel.

With Gemini Live enabled, the microphone stream stays available for local Vosk
wake-word recognition while the assistant is idle. After the configured wake
word is detected, speech is sent to Gemini Live; following replies, voice input
remains active for `listen_timeout_seconds` before returning to wake-word
standby. The window and tray status indicate the microphone/wake-word state.
The `--fake` option disables live audio and replies.

## Home Assistant MCP

Press `H` in the simulator to enter the Home Assistant MCP server URL and start
OAuth login in your browser. After approving the connection, return to APEX.
The local callback uses `http://127.0.0.1:8765/oauth/callback`; keep that port
available. Use the **Device Control URL** shown under **Settings > System > AI**;
it limits APEX to entities exposed to voice assistants. If only the server host
or the Main URL (`/api/mcp`) is entered, APEX uses `/api/mcp/assist`. The server
URL is saved in `.env` as `HA_MCP_URL`; OAuth tokens are stored locally in the
ignored `.ha_mcp_oauth.json` file.

On connection, APEX reads Home Assistant's Assist context snapshot and includes
the exposed entity names, areas, and connection-time states in the model context.

Home Assistant uses OAuth Client ID Metadata Documents instead of dynamic
client registration. Copy `ha_oauth_client_metadata.json.example` to your Home
Assistant `/config/www/apex-mcp-client.json`, replace `YOUR_HOME_ASSISTANT_HOST`
with the host APEX uses, and verify that
`https://YOUR_HOME_ASSISTANT_HOST/local/apex-mcp-client.json` serves that JSON
directly. APEX uses this URL as the OAuth client ID. This requires a Gemini Live
API key; `--fake` mode does not execute MCP tools.
