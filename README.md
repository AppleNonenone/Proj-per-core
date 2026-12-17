# APEX

A voice assistant built around a robotic eye core. It talks through **Gemini Live**,
controls **Home Assistant**, searches the web for news and facts, and can also run as
a 3D hardware simulator. Runs on Windows.

## Quick start

1. Install **Python 3.10 or newer** from <https://www.python.org/downloads/> and
   check **Add python.exe to PATH** during setup.
2. Get the code: `git clone <repository-url>` (or download the ZIP and extract it).
3. Double-click **`run.bat`** and choose a mode:
   **H** hardware simulator, **A** tray voice assistant, **R** remote assistant.
   - First run only: it creates `.venv`, installs the packages, and downloads the
     ~40 MB English and ~85 MB Korean wake-word models. This needs an internet
     connection and a few minutes. If the Korean download fails, only the English
     wake word is used.
4. When asked, paste your Gemini API key
   ([get one at Google AI Studio](https://aistudio.google.com/apikey)). It is saved
   to `.env`; you can also copy `.env.example` to `.env` and fill it in yourself.
   Leave it empty to run in silent demo mode (`--fake`).

Shortcuts: `run.bat hardware`, `run.bat assistant`, `run.bat remote`, or
`run.bat setup` (install only). Packages are reinstalled automatically when
`requirements.txt` changes. A working microphone and speaker are needed for voice
conversation.

## Project layout

The three ways to use APEX live in their own folders; shared code is in `common/`.

```
main.py                 entry point (--mode hardware | assistant | remote)
run.bat                 setup + launcher
start_assistant.vbs     silent tray launcher    start_remote.vbs   same, for remote mode
persona.json            name, voice, prompt, eye colours (edit this)
.env                    API key, Home Assistant, device token (git-ignored)

simulator/              hardware simulator      (3D window + control panel + state machine)
assistant/              Windows tray voice assistant
remote/                 remote assistant: another PC that uses this PC's APEX as its server
m5echo/                 M5Stack Atom EchoS3R:   device_server.py (PC side) + firmware/ (device side)
common/                 shared: brain.py (Gemini Live, web search), wakeword.py, home_assistant.py,
                        persona.py, hal.py, ui_common.py, paths.py
models/                 wake-word models downloaded by run.bat (git-ignored)
```

Settings and saved data (`persona.json`, `.env`, `.ha_mcp_oauth.json`, `models/`) stay in the
repository root, so moving code between folders never moves your configuration.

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

The HAL defines ten logical motor channels in `common/hal.py`: 1 iris size, 2 pupil X,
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

The simulator loads the STEP-derived `simulator/assets/personality_core_mk_iii.glb` as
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
These are visualization ranges, not calibrated hardware limits. Motor numbers are logical
channel assignments, not physical GPIO, driver, or servo-angle settings; map and calibrate
them in the hardware platform implementation to match the selected motors and mechanism.

## M5Stack Atom EchoS3R as microphone and speaker

An **Atom EchoS3R** (M5 now sells it as *Atom VoiceS3R*) can be a second microphone and speaker
of APEX over Wi-Fi. The PC still does wake-word detection and talks to Gemini; the device
streams its microphone to the PC and plays the reply. It works in both the simulator and the
assistant mode. The PC's own microphone and the speaker selected in the UI keep working while
the device is connected: whichever one hears the wake word first (or whose button/SPACE key wakes
it) owns that conversation, so the device's microphone is answered on the device speaker and the
PC microphone on the PC speaker. There is one Gemini session, so only one of them talks at a
time; the other microphone is ignored until the conversation returns to sleep.

1. On the PC, choose a secret and put it in `.env`: `APEX_DEVICE_TOKEN=<random text>`.
   The device server listens on port `8766` (`APEX_DEVICE_PORT` to change it) **only when a
   token is set**, and rejects devices that do not present it. Allow the port in the Windows
   firewall for your private network when asked. Traffic is plain WebSocket on your LAN, so use
   a trusted network.
2. Flash the firmware in [`m5echo/firmware/echos3r`](m5echo/firmware/echos3r) (PlatformIO): copy
   `include/config.h.example` to `include/config.h`, fill in Wi-Fi, the PC's LAN IP and the same
   token, then run `pio run -t upload`. Hold the side button for 3 seconds (green LED) for
   download mode if the board is not detected.
3. Start APEX. The status line shows "M5 장치 연결됨". Say the wake word near the device.
   Press the button briefly to wake without the wake word, and hold it to stop a reply.

The EchoS3R cannot record and play at the same moment, so the device listens until a reply
arrives, plays it, then listens again; you cannot interrupt by voice while it speaks (hold the
button instead). The device keeps streaming its microphone to the PC while connected; audio is
sent to Gemini only after the wake word, exactly like the PC microphone. The AtomS3R + Echo Base
combination uses different pins and is not covered by this firmware.

## Names and languages

Each wake word has its own name and language, and the two are never mixed.
`agent.wake_word` ("hey apex") starts a conversation as `agent.name` (APEX), in English.
`agent.korean_name` (default 춘식아) starts one as 춘식이, in Korean. Another language is
used only when you ask for it. Waking with the other wake word opens a new Gemini
session, so the earlier conversation is not carried over. Waking with a button uses
APEX. The English wake word is not sent to Gemini; the Korean name is. Korean wake
detection runs locally with `models/vosk-model-small-ko-0.22` (override with
`APEX_KO_MODEL_PATH`); it listens only for the name plus common Korean filler words, so
unusual speech can still be misheard as the name or the name missed. Remove
`agent.korean_name` from `persona.json` to turn the Korean name off.

Wake detection accepts finalized wake-word results, ignores speaker playback
in half-duplex mode, and removes the wake word itself from audio sent to Gemini.
Gemini receives audio only after three consecutive microphone blocks exceed
the default RMS threshold of 250, with a short pre-speech buffer to preserve
the start of the utterance. The app explicitly ends each detected audio stream
so Gemini can complete the turn. Set `VAD_THRESHOLD` to tune microphone sensitivity.
Without an API key (or with `--fake`), `FakeBrain` is silent and does not
synthesize demo replies.

## Hardware simulator

`run.bat hardware` (or `.venv\Scripts\python.exe main.py --mode hardware`, the default
when `--mode` is omitted) opens two windows: a 3D model window (drag to orbit, wheel to
zoom) and a dark control panel styled like the assistant mode. The simulator uses the
bundled GLB directly. The panel has Gemini Live model, microphone and speaker
drop-downs, signal meters, a Home Assistant button, and **모터** / **Virtual GPIO**
tabs. `SPACE` wakes the core, `H` opens the Home Assistant page, and closing either
window exits the app.

The Gemini API key is requested only when no key is available in the environment or
`.env`; a key entered at the prompt is saved to `.env`.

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

**Start at Windows login.** Choosing assistant mode in `run.bat` (or `run.bat assistant`)
registers a shortcut to `start_assistant.vbs` in your Startup folder if missing; remote mode
does the same for `start_remote.vbs` and removes the other one, so the two never run
together. Delete the `APEX ...` shortcut in `shell:startup` to turn it off. If Home Assistant
was unreachable at login (for example the network was not up yet), open **설정** and press
**Home Assistant 재접속**; it reconnects with the saved `HA_MCP_URL` and reopens the Gemini
session. Errors are written to `apex_assistant.log`.

**Microphone mute.** The mute button in the window footer and the tray menu item
**마이크 음소거** silence this PC's microphone, with a short chime on each change. Echo and
remote assistants can be muted individually in **설정**.

## Web search

For news, current events, and any other lookup except weather, Gemini Live calls the
`web_search` tool instead of Home Assistant (weather still comes from Home Assistant). It queries [`ddgs`](https://pypi.org/project/ddgs/) (DuckDuckGo) for news and web
results in the Korean region, and Gemini picks the relevant ones and answers aloud. No API
key or account is needed. Because `ddgs` is not an official API, requests can occasionally
be rate-limited; the assistant then says it could not look it up and the status line shows
the reason.

## Remote assistant

`run.bat remote` turns another PC into a microphone and speaker for this PC's APEX. It
detects the wake word locally, then streams audio to the server PC, which talks to Gemini
and Home Assistant. Set the **same** `APEX_DEVICE_TOKEN` in `.env` on both PCs, plus a
unique `APEX_ASSIST_NAME` (`assist1`, `assist2`, ...) on the remote one. The server is found
automatically on the LAN (UDP beacon on port 8767); `APEX_SERVER_HOST` is only a fallback.
Several devices can be connected at once; the one that is called first owns the conversation
until it ends. Errors are written to `apex_remote.log`. See `.env.example` for details.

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

### Staying signed in: long-lived access token (recommended)

OAuth access tokens expire after 30 minutes, and APEX has to sign in again in the
browser after a restart. To avoid that, create a **long-lived access token** in Home
Assistant (**Profile > Security > Long-lived access tokens**) and paste it into the
**장기 액세스 토큰** field of the Home Assistant page (`H` key in the simulator), or
put it in `.env` as `HA_MCP_TOKEN=...`. With a token APEX connects directly: no
browser login, no `apex-mcp-client.json`, no callback port, and plain `http://`
addresses work. The token is valid for 10 years and works in assistant mode too.
If it is deleted or mistyped, APEX shows "장기 액세스 토큰이 거부되었습니다". Treat
the token like a password: it is stored only in the ignored `.env` file and gives
full access to your Home Assistant account. **로그인 정보 삭제** removes it.
Without a token APEX falls back to the OAuth flow below.

### OAuth login (without a token)

Home Assistant uses OAuth Client ID Metadata Documents instead of dynamic
client registration. Copy `ha_oauth_client_metadata.json.example` to your Home
Assistant `/config/www/apex-mcp-client.json`, replace `YOUR_HOME_ASSISTANT_HOST`
with the host APEX uses, and verify that
`https://YOUR_HOME_ASSISTANT_HOST/local/apex-mcp-client.json` serves that JSON
directly. APEX uses this URL as the OAuth client ID. This requires a Gemini Live
API key; `--fake` mode does not execute MCP tools.
