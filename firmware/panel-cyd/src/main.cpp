// Needlestack panel firmware (docs/panel.md, contracts/schemas/panel_frame.schema.json).
// A thin terminal: the host decides what to show; this draws it, keeps its clocks running, and reports touches.
#include <Arduino.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <XPT2046_Touchscreen.h>
#include <ArduinoJson.h>
#include <TJpg_Decoder.h>
#include "mbedtls/base64.h"

#define FW "panel-cyd 1.0"
#define ART_PX 120
#define MAX_LINE 1536
#define ART_MAX 16384

// touch: its own SPI bus on this board
#define T_IRQ 36
#define T_MOSI 32
#define T_MISO 39
#define T_CLK 25
#define T_CS 33
// raw touch range (typical for this board; landscape, rotation 1)
#define TOUCH_X0 200
#define TOUCH_X1 3700
#define TOUCH_Y0 240
#define TOUCH_Y1 3800

TFT_eSPI tft;
SPIClass tspi(VSPI);
XPT2046_Touchscreen ts(T_CS, T_IRQ);

static const uint16_t C_BG = TFT_BLACK, C_FG = TFT_WHITE, C_DIM = 0x8410, C_OK = 0x07E8, C_WAIT = 0xFD20, C_BAD = 0xF904, C_BTN = 0x2124;

char line[MAX_LINE + 1];
size_t lineLen = 0;
bool lineOverflow = false;

uint8_t artBuf[ART_MAX];
char artId[20] = "", artBuilding[20] = "";
size_t artSize = 0, artGot = 0;
int artNext = 0;
bool artReady = false;

int level = 80;
long seq = 0;
String kind = "dark";
JsonDocument screen;
uint32_t shownAt = 0;         // millis() when the current screen arrived (clocks count from here)
int lastSecond = -1;

struct Button { int x, y, w, h; char id[16]; };
Button buttons[6];
int nButtons = 0;
uint32_t lastTouch = 0;

// ---------- serial ----------
void sendJson(JsonDocument &d) { serializeJson(d, Serial); Serial.write('\n'); }

void sendReady() {
  JsonDocument d;
  d["t"] = "ready"; d["v"] = 1; d["fw"] = FW; d["w"] = tft.width(); d["h"] = tft.height(); d["art_px"] = ART_PX;
  sendJson(d);
}

void logLine(const char *text) { JsonDocument d; d["t"] = "log"; d["text"] = text; sendJson(d); }

// ---------- backlight ----------
void backlight(int pct) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(TFT_BL, map(pct, 0, 100, 0, 255));
#else
  ledcWrite(0, map(pct, 0, 100, 0, 255));
#endif
}

// ---------- drawing helpers ----------
bool jpgOut(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *bmp) {
  if (y >= tft.height()) return false;
  tft.pushImage(x, y, w, h, bmp);
  return true;
}

String fmtTime(long s) {
  if (s < 0) s = 0;
  char b[16];
  if (s >= 3600) snprintf(b, sizeof b, "%ld:%02ld:%02ld", s / 3600, (s / 60) % 60, s % 60);
  else snprintf(b, sizeof b, "%ld:%02ld", s / 60, s % 60);
  return String(b);
}

// word-wrap text into width w at (x, y) with font f; at most maxLines (the last one ends in "..." if cut)
int wrap(const char *text, int x, int y, int w, int f, int maxLines, uint16_t color) {
  tft.setTextFont(f); tft.setTextColor(color, C_BG); tft.setTextDatum(TL_DATUM);
  int lh = tft.fontHeight(f) + 2, lines = 0;
  String rest = text, cur;
  while (rest.length() && lines < maxLines) {
    int sp = rest.indexOf(' ');
    String word = sp < 0 ? rest : rest.substring(0, sp);
    String trial = cur.length() ? cur + " " + word : word;
    if (tft.textWidth(trial) <= w) { cur = trial; rest = sp < 0 ? "" : rest.substring(sp + 1); continue; }
    if (!cur.length()) {           // one word wider than the line: cut it
      while (word.length() > 1 && tft.textWidth(word) > w) word.remove(word.length() - 1);
      cur = word; rest = rest.substring(word.length()); rest.trim();
    }
    if (lines == maxLines - 1 && rest.length()) {
      while (cur.length() > 1 && tft.textWidth(cur + "...") > w) cur.remove(cur.length() - 1);
      cur += "...";
      rest = "";
    }
    tft.drawString(cur, x, y + lines * lh); lines++; cur = "";
  }
  if (cur.length() && lines < maxLines) { tft.drawString(cur, x, y + lines * lh); lines++; }
  return lines * lh;
}

void fitString(const char *text, int x, int y, int w, int f, uint16_t color, uint8_t datum = TL_DATUM) {
  tft.setTextFont(f); tft.setTextColor(color, C_BG); tft.setTextDatum(datum);
  String s = text;
  if (tft.textWidth(s) > w) { while (s.length() > 1 && tft.textWidth(s + "...") > w) s.remove(s.length() - 1); s += "..."; }
  tft.drawString(s, x, y);
}

// ---------- screens ----------
void drawCover(bool have) {
  if (have && artReady && strcmp(artId, screen["screen"]["art"] | "") == 0) {
    TJpgDec.drawJpg(8, 8, artBuf, artSize);
  } else {
    tft.fillRect(8, 8, ART_PX, ART_PX, C_BTN);
    tft.fillCircle(8 + ART_PX / 2, 8 + ART_PX / 2, 46, TFT_BLACK);
    tft.fillCircle(8 + ART_PX / 2, 8 + ART_PX / 2, 14, C_DIM);
    tft.fillCircle(8 + ART_PX / 2, 8 + ART_PX / 2, 3, TFT_BLACK);
  }
}

void drawTrackClock(bool full) {
  JsonObject s = screen["screen"];
  long el = (long)((float)(s["elapsed_s"] | 0.0f) + (millis() - shownAt) / 1000.0f);
  float len = s["length_s"].isNull() ? 0 : (float)s["length_s"];
  String t = fmtTime(el) + (len > 0 ? " / " + fmtTime((long)len) : "");
  tft.fillRect(8, 140, 304, 34, C_BG);
  const char *pos = s["pos"] | "";
  tft.setTextFont(4); tft.setTextColor(C_FG, C_BG); tft.setTextDatum(TL_DATUM);
  int x = 8;
  if (*pos) { tft.setTextColor(C_DIM, C_BG); tft.drawString(pos, x, 144); x += tft.textWidth(pos) + 14; tft.setTextColor(C_FG, C_BG); }
  tft.drawString(t, x, 144);
  tft.fillRect(8, 182, 304, 6, C_BTN);
  if (len > 0) tft.fillRect(8, 182, (int)(304 * min(1.0f, el / len)), 6, C_OK);
  // status line animates while identifying
  const char *st = s["status"] | "";
  if (!strcmp(st, "identifying")) {
    static const char *dots[] = {"Identifying", "Identifying.", "Identifying..", "Identifying..."};
    tft.fillRect(136, 8, 176, 18, C_BG);
    fitString(dots[(millis() / 500) % 4], 136, 10, 176, 2, C_WAIT);
  }
}

void drawTrack() {
  JsonObject s = screen["screen"];
  tft.fillScreen(C_BG);
  drawCover(!s["art"].isNull());
  const char *st = s["status"] | "";
  const char *by = s["by"] | "";
  uint16_t sc = !strcmp(st, "identified") ? C_OK : !strcmp(st, "unknown") ? C_BAD : C_WAIT;
  const char *label = !strcmp(st, "identified") ? by : !strcmp(st, "unknown") ? "Not identified" : "Identifying";
  fitString(label, 136, 10, 176, 2, sc);
  const char *title = s["title"] | "";
  int y = 32;
  if (*title) y += wrap(title, 136, y, 176, 4, 2, C_FG) + 4;
  const char *artist = s["artist"] | "", *album = s["album"] | "";
  if (*artist) { fitString(artist, 136, y, 176, 2, C_FG); y += 20; }
  if (*album) wrap(album, 136, y, 176, 2, 2, C_DIM);
  drawTrackClock(true);
}

void drawCountdownClock() {
  JsonObject s = screen["screen"];
  long left = (long)((float)(s["remaining_s"] | 0.0f) - (millis() - shownAt) / 1000.0f);
  tft.fillRect(0, 84, 320, 60, C_BG);
  tft.setTextFont(7); tft.setTextColor(left > 60 ? C_FG : C_WAIT, C_BG); tft.setTextDatum(TC_DATUM);
  tft.drawString(fmtTime(left), 160, 88);
}

void drawCountdown() {
  JsonObject s = screen["screen"];
  tft.fillScreen(C_BG);
  fitString(s["heading"] | "", 160, 40, 300, 4, C_DIM, TC_DATUM);
  drawCountdownClock();
  fitString(s["detail"] | "", 160, 180, 300, 4, C_FG, TC_DATUM);
}

void drawQuestion() {
  JsonObject s = screen["screen"];
  tft.fillScreen(C_BG);
  int h = wrap(s["prompt"] | "", 8, 6, 304, 2, 5, C_FG);
  JsonArray bs = s["buttons"];
  nButtons = 0;
  int n = bs.size(), rows = (n + 1) / 2, top = max(h + 12, 240 - rows * 46 - 2);
  for (JsonObject b : bs) {
    if (nButtons >= 6) break;
    int i = nButtons, col = i % 2, row = i / 2;
    bool wide = (n % 2 == 1) && i == n - 1;
    Button &B = buttons[nButtons++];
    B.x = wide ? 6 : 6 + col * 156; B.y = top + row * 46; B.w = wide ? 308 : 152; B.h = 42;
    strlcpy(B.id, b["id"] | "", sizeof B.id);
    tft.fillRoundRect(B.x, B.y, B.w, B.h, 6, !strcmp(B.id, "later") ? C_BG : C_BTN);
    tft.drawRoundRect(B.x, B.y, B.w, B.h, 6, C_DIM);
    fitString(b["label"] | "", B.x + B.w / 2, B.y + 13, B.w - 10, 2, C_FG, TC_DATUM);
  }
}

void drawMessage() {
  tft.fillScreen(C_BG);
  tft.setTextDatum(MC_DATUM);
  wrap(screen["screen"]["text"] | "", 16, 96, 288, 4, 3, C_FG);
}

void draw() {
  nButtons = 0;
  lastSecond = -1;
  if (kind == "dark") { backlight(0); tft.fillScreen(C_BG); return; }
  if (kind == "track") drawTrack();
  else if (kind == "countdown") drawCountdown();
  else if (kind == "question") drawQuestion();
  else if (kind == "message") drawMessage();
  backlight(level);
}

void tick() {
  int sec = (millis() - shownAt) / 500;          // twice a second: the identifying dots, the clocks
  if (sec == lastSecond) return;
  lastSecond = sec;
  if (kind == "track") drawTrackClock(false);
  else if (kind == "countdown") drawCountdownClock();
}

// ---------- frames ----------
void onArt(JsonDocument &d) {
  const char *id = d["id"] | "";
  int part = d["part"] | -1, parts = d["parts"] | 0;
  size_t size = d["size"] | 0;
  if (part == 0) { strlcpy(artBuilding, id, sizeof artBuilding); artGot = 0; artNext = 0; artSize = size; artReady = false; }
  if (strcmp(id, artBuilding) || part != artNext || size > ART_MAX) return;
  const char *data = d["data"] | "";
  size_t out = 0;
  if (mbedtls_base64_decode(artBuf + artGot, ART_MAX - artGot, &out, (const unsigned char *)data, strlen(data)) != 0) return;
  artGot += out; artNext++;
  if (artNext == parts && artGot == artSize) { strlcpy(artId, artBuilding, sizeof artId); artReady = true; }
}

void onFrame(char *text) {
  JsonDocument d;
  if (deserializeJson(d, text)) return;
  const char *t = d["t"] | "";
  if (!strcmp(t, "hello")) sendReady();
  else if (!strcmp(t, "ping")) { JsonDocument r; r["t"] = "pong"; r["n"] = d["n"] | 0; sendJson(r); }
  else if (!strcmp(t, "light")) { level = constrain((int)(d["level"] | 80), 0, 100); if (kind != "dark") backlight(level); }
  else if (!strcmp(t, "art")) onArt(d);
  else if (!strcmp(t, "show")) {
    screen = d;
    seq = d["seq"] | 0;
    kind = (const char *)(d["screen"]["kind"] | "dark");
    shownAt = millis();
    draw();
  }
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      line[lineLen] = 0;
      if (!lineOverflow && lineLen && line[0] == '{') onFrame(line);
      lineLen = 0; lineOverflow = false;
    } else if (c != '\r') {
      if (lineLen < MAX_LINE) line[lineLen++] = c; else lineOverflow = true;
    }
  }
}

// ---------- touch ----------
void readTouch() {
  if (!ts.tirqTouched() || !ts.touched() || millis() - lastTouch < 350) return;
  TS_Point p = ts.getPoint();
  lastTouch = millis();
  int x = constrain(map(p.x, TOUCH_X0, TOUCH_X1, 0, tft.width()), 0, tft.width() - 1);
  int y = constrain(map(p.y, TOUCH_Y0, TOUCH_Y1, 0, tft.height()), 0, tft.height() - 1);
  for (int i = 0; i < nButtons; i++) {
    Button &B = buttons[i];
    if (x >= B.x && x < B.x + B.w && y >= B.y && y < B.y + B.h) {
      tft.drawRoundRect(B.x, B.y, B.w, B.h, 6, C_OK);
      tft.drawRoundRect(B.x + 1, B.y + 1, B.w - 2, B.h - 2, 6, C_OK);
      JsonDocument d; d["t"] = "press"; d["seq"] = seq; d["id"] = B.id;
      sendJson(d);
      return;
    }
  }
}

void setup() {
  Serial.setRxBufferSize(4096);
  Serial.begin(PANEL_BAUD);
  tft.init();
  tft.setRotation(1);
  tft.setSwapBytes(true);
  tft.fillScreen(C_BG);
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(TFT_BL, 5000, 8);
#else
  ledcSetup(0, 5000, 8);
  ledcAttachPin(TFT_BL, 0);
#endif
  backlight(0);
  tspi.begin(T_CLK, T_MISO, T_MOSI, T_CS);
  ts.begin(tspi);
  ts.setRotation(1);
  TJpgDec.setJpgScale(1);
  TJpgDec.setSwapBytes(true);
  TJpgDec.setCallback(jpgOut);
  sendReady();
}

void loop() {
  readSerial();
  readTouch();
  tick();
  delay(5);
}
