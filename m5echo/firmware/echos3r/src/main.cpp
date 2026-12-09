// APEX audio endpoint for the M5Stack Atom EchoS3R.
//
// The device is a Wi-Fi microphone and speaker for APEX running on a PC:
//   microphone -> 16 kHz 16-bit mono PCM -> WebSocket -> PC (wake word + Gemini)
//   PC -> WebSocket -> 24 kHz 16-bit mono PCM -> speaker
// The EchoS3R codec cannot record and play at the same time (M5 docs), which matches APEX's
// half-duplex behaviour: the mic runs until audio arrives, then the speaker takes over, then back.
// Button: short press = manual wake (like SPACE in the simulator), long press = stop speaking.
// Protocol: see m5echo/device_server.py in the APEX repository.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <M5Unified.h>
#include <WebSocketsClient.h>
#include <WiFi.h>

#include "config.h"

namespace {

constexpr uint32_t kMicRate = 16000;
constexpr uint32_t kSpkRate = 24000;
constexpr size_t kMicFrame = 512;      // samples per frame = 32 ms, same block size the PC expects
constexpr size_t kMicBuffers = 4;
constexpr size_t kPlayChunk = 1200;    // samples = 50 ms
constexpr size_t kPlayBuffers = 4;     // at most 2 are in flight (playing + queued)
constexpr size_t kRingBytes = kSpkRate * 2 * 3;                 // 3 s jitter buffer
constexpr size_t kStartBytes = kSpkRate * 2 * 12 / 100;         // wait for 120 ms before playing
constexpr uint32_t kStartTimeoutMs = 150;  // ...or until the audio stops arriving
constexpr uint32_t kTailMs = 300;          // keep the speaker this long after the last audio

enum class Mode { Mic, Speaker };

WebSocketsClient ws;
bool wsReady = false;
Mode mode = Mode::Mic;

int16_t micBuf[kMicBuffers][kMicFrame];
int16_t txBuf[kMicFrame];
size_t micIdx = 0;
size_t micQueued = 0;

int16_t playBuf[kPlayBuffers][kPlayChunk];
size_t playIdx = 0;

uint8_t* ring = nullptr;
size_t ringHead = 0, ringTail = 0, ringCount = 0;
uint32_t lastAudioMs = 0;

void ringClear() { ringHead = ringTail = ringCount = 0; }

void ringPush(const uint8_t* data, size_t length) {
  for (size_t i = 0; i < length && ringCount < kRingBytes; ++i) {
    ring[ringHead] = data[i];
    ringHead = (ringHead + 1) % kRingBytes;
    ++ringCount;
  }
}

void ringPop(uint8_t* out, size_t length) {
  for (size_t i = 0; i < length; ++i) {
    out[i] = ring[ringTail];
    ringTail = (ringTail + 1) % kRingBytes;
  }
  ringCount -= length;
}

void enterMic() {
  M5.Speaker.end();
  M5.Mic.begin();
  micIdx = 0;
  micQueued = 0;
  mode = Mode::Mic;
}

void enterSpeaker() {
  M5.Mic.end();
  M5.Speaker.begin();
  M5.Speaker.setVolume(SPEAKER_VOLUME);
  mode = Mode::Speaker;
}

void sendText(const char* type, const char* key = nullptr, const char* value = nullptr) {
  JsonDocument doc;
  doc["type"] = type;
  if (key) doc[key] = value;
  String out;
  serializeJson(doc, out);
  ws.sendTXT(out);
}

void showState(JsonObjectConst message) {
  // Only devices with a display (e.g. an AtomS3R) show the state colour; EchoS3R has none.
  if (M5.Display.width() <= 0) return;
  JsonArrayConst color = message["color"];
  if (color.size() != 3) return;
  M5.Display.fillScreen(M5.Display.color565(color[0], color[1], color[2]));
}

void onText(const uint8_t* payload, size_t length) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) return;
  const char* type = doc["type"] | "";
  if (strcmp(type, "hello_ok") == 0) {
    wsReady = true;
    ringClear();
    Serial.println("[apex] connected");
  } else if (strcmp(type, "flush") == 0) {
    ringClear();
    M5.Speaker.stop();
  } else if (strcmp(type, "state") == 0) {
    showState(doc.as<JsonObjectConst>());
  }
}

void onWsEvent(WStype_t type, uint8_t* payload, size_t length) {
  switch (type) {
    case WStype_CONNECTED: {
      JsonDocument doc;
      doc["type"] = "hello";
      doc["token"] = APEX_TOKEN;
      doc["device"] = "echos3r";
      doc["fw"] = 1;
      String out;
      serializeJson(doc, out);
      ws.sendTXT(out);
      break;
    }
    case WStype_DISCONNECTED:
      wsReady = false;
      ringClear();
      Serial.println("[apex] disconnected");
      break;
    case WStype_TEXT:
      onText(payload, length);
      break;
    case WStype_BIN:
      if (wsReady) {
        ringPush(payload, length);
        lastAudioMs = millis();
      }
      break;
    default:
      break;
  }
}

void micPump() {
  if (!M5.Mic.isEnabled()) return;
  if (!M5.Mic.record(micBuf[micIdx], kMicFrame, kMicRate)) return;
  // With at most two recordings pending, the buffer submitted two calls ago is complete.
  if (micQueued >= 2) {
    const int16_t* done = micBuf[(micIdx + kMicBuffers - 2) % kMicBuffers];
    for (size_t i = 0; i < kMicFrame; ++i) {
      int32_t v = static_cast<int32_t>(done[i] * MIC_GAIN);
      txBuf[i] = static_cast<int16_t>(v > 32767 ? 32767 : (v < -32768 ? -32768 : v));
    }
    ws.sendBIN(reinterpret_cast<uint8_t*>(txBuf), sizeof(txBuf));
  } else {
    ++micQueued;
  }
  micIdx = (micIdx + 1) % kMicBuffers;
}

void playFromRing(size_t bytes) {
  ringPop(reinterpret_cast<uint8_t*>(playBuf[playIdx]), bytes);
  M5.Speaker.playRaw(playBuf[playIdx], bytes / 2, kSpkRate, false, 1, 0, false);
  playIdx = (playIdx + 1) % kPlayBuffers;
}

void speakerPump() {
  while (ringCount >= kPlayChunk * 2 && M5.Speaker.isPlaying(0) < 2) {
    playFromRing(kPlayChunk * 2);
  }
  // Last, shorter piece of a reply once the PC stops sending.
  if (ringCount > 0 && ringCount < kPlayChunk * 2 && millis() - lastAudioMs > 80 &&
      M5.Speaker.isPlaying(0) < 2) {
    playFromRing(ringCount & ~static_cast<size_t>(1));
    ringClear();
  }
}

void handleButton() {
  if (M5.BtnA.wasClicked()) {
    if (wsReady) sendText("button", "action", "click");
  } else if (M5.BtnA.wasHold()) {
    if (wsReady) sendText("button", "action", "hold");
    ringClear();
    M5.Speaker.stop();
  }
}

}  // namespace

void setup() {
  auto cfg = M5.config();
  M5.begin(cfg);
  Serial.begin(115200);

  ring = static_cast<uint8_t*>(heap_caps_malloc(kRingBytes, MALLOC_CAP_SPIRAM));
  if (!ring) ring = static_cast<uint8_t*>(malloc(kRingBytes));

  enterMic();

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);              // lower latency
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  ws.begin(APEX_HOST, APEX_PORT, "/");
  ws.onEvent(onWsEvent);
  ws.setReconnectInterval(3000);
  ws.enableHeartbeat(15000, 3000, 2);
}

void loop() {
  M5.update();
  ws.loop();
  handleButton();
  if (!wsReady) return;

  if (mode == Mode::Mic) {
    const bool enough = ringCount >= kStartBytes;
    const bool stalled = ringCount > 0 && millis() - lastAudioMs > kStartTimeoutMs;
    if (enough || stalled) {
      enterSpeaker();
    } else {
      micPump();
    }
  } else {
    speakerPump();
    if (ringCount == 0 && M5.Speaker.isPlaying() == 0 && millis() - lastAudioMs > kTailMs) {
      enterMic();
    }
  }
}
