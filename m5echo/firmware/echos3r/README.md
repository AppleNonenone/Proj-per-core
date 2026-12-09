# APEX audio endpoint for the M5Stack Atom EchoS3R

Firmware that turns an Atom EchoS3R (Atom VoiceS3R) into the Wi-Fi microphone and speaker of
APEX. See the main README, section "M5Stack Atom EchoS3R as microphone and speaker".

```
copy include\config.h.example include\config.h    # then edit it
pio run -t upload
pio device monitor
```

- Audio: microphone 16 kHz 16-bit mono to the PC; reply 24 kHz 16-bit mono from the PC.
- Button (G41): click = wake, hold = stop speaking.
- Wire protocol: see the docstring of `m5echo/device_server.py`.
- Codec, pins and I2S are handled by M5Unified (`M5.Mic`, `M5.Speaker`).
- Status: compiled for the build environment in `platformio.ini`; behaviour on real hardware
  has to be verified (latency, microphone level, playback gaps).
