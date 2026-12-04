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

The HAL defines ten logical motor channels in `hal.py`: 1 iris size, 2/3 pupil
X/Y, 4/5 outer-cover linkages, 6 eye Y-axis rotation, 7/8 upper/lower handles,
and 9/10 upper/lower eyelids. The Gemini agent can call `set_motor_position`
with a motor ID and normalized target from `0.0` to `1.0`. Axis motors 2, 3,
and 6 use `0.5` as center. Eye openness drives the iris and both eyelid
channels unless the agent explicitly overrides them.
Motor tool calls require Gemini Live; `FakeBrain` only emits canned responses.

The simulator loads the STEP-derived `assets/personality_core_mk_iii.glb` as
the 3D assembly. Drag over the model to orbit and use the mouse wheel to zoom.
Each motor target is shown in the panel and drives its assigned assembly
component. The CAD file does not define simulator joint constraints, so motion
axes and travel use conservative clearance limits rather than a full physics
solver. Eye translation and rotation share a travel envelope that increases as
the eyelids and covers open. The source CAD has one fused eyelid mesh; the
simulator keeps that part rigid. The two lid motors must agree to open it;
their difference adds a small bounded skew, avoiding artificial mesh splits
and preserving the fused geometry. This is not a full collision solver, and
the STEP assembly does not contain independent upper/lower lid parts. Iris
size changes only the pupil aperture, never the eye or iris assembly scale.

These are logical channel assignments, not physical GPIO, driver, or servo-angle
settings. Map and calibrate them in the hardware platform implementation to
match the selected motors, driver, and mechanism.

## Setup and run

Run `run.bat` to set up and launch the app. On first run it creates `.venv`,
installs the packages in `requirements.txt`, and downloads and extracts the
English Vosk wake-word model to `models/vosk-model-small-en-us-0.15`. Python 3
and an internet connection are required for first-time setup. The
STEP-to-GLB conversion tool is optional and its CadQuery dependency is listed
in `requirements-cad.txt`; the simulator uses the bundled GLB directly.
The environment and downloaded wake-word model are excluded from version
control.

The Gemini API key is requested only when no key is available in the environment
or `.env`. A key entered at the prompt is saved to `.env` for later runs.
