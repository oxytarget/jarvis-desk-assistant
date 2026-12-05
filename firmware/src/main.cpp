// Прошивка Джарвіса для годинника SD PRO (ESP8266 + ST7789 240×240).
//
// Головне правило: оновлення по Wi-Fi (/update) мусить працювати ЗАВЖДИ — тоді будь-яку помилку
// можна виправити новою прошивкою або повернути заводську, не розбираючи годинник.
//  * три падіння поспіль під час старту → «безпечний режим»: лише Wi-Fi + сторінка оновлення, без екрана;
//  * Wi-Fi: наш файл → збережене в самому ESP → файли заводської прошивки → точка доступу «Jarvis-Clock»;
//  * LittleFS ніколи не форматується — налаштування заводської прошивки лишаються на місці.
//
// Керування з ПК (UDP, порт 4210, текстові рядки):
//   F <обличчя> [емоція промови]   F happy · F talk sad · F listen · F dance
//   M <0..100>                       гучність голосу / мікрофона (рот у такт)
//   L <x> <y>                        погляд
//   B <0..100>                       яскравість
//   N / W                            заснути (за хвилину згасне) / прокинутись
//   P                                «я тут» (ПК живий; без нього за 2 хв унизу зʼявиться годинник)
// HTTP: /info · /cmd?c=… · POST /card (JPEG 240×240 — картка) · /fb (кадр, для налагодження) · /update · /wifi
#include <Arduino.h>
#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266mDNS.h>
#include <WiFiUdp.h>
#include <LittleFS.h>
#include <TFT_eSPI.h>
#include <TJpg_Decoder.h>
#include <time.h>
#include "face.h"
extern "C" {
#include <user_interface.h>
}

#define FW_VERSION "JARVIS 0.8"
#define HOSTNAME "jarvis-clock"
#define PIN_BL 5            // підсвітка через P-MOSFET: LOW = світить
#define OWN_WIFI "/jarvis_wifi.json"
#define CARD_FILE "/jv_card.jpg"
#define UDP_PORT 4210

ESP8266WebServer server(80);
WiFiUDP udp;
TFT_eSPI tft;

bool safeMode = false, fsOk = false, apMode = false, screenOk = false, otaActive = false;
uint8_t brightness = 80;
String credSource = "none";

enum Screen : uint8_t { SC_FACE, SC_TO_CARD, SC_CARD };
Screen screen = SC_FACE;
uint32_t lastPc = 0, nightAt = 0, bootStatusUntil = 0;
bool nightOff = false, clockShown = false;
int clockMinute = -1;
File cardFile;
bool cardOk = false, cardRequested = false;

// ---------------------------------------------------------------------------
// Розбудити компʼютер (Wake-on-LAN): «магічний пакет» — 6×FF і 16 разів MAC — широкомовно на порт 9.
// MAC надсилає Джарвіс із ПК (UDP «K …») і він зберігається у LittleFS — переживає перезавантаження.
// ---------------------------------------------------------------------------
#define PC_FILE "/jarvis_pc.json"
uint8_t pcMac[6] = {0};
bool pcMacOk = false;
uint32_t wakeAt = 0, wolCount = 0;      // wakeAt — Unix-час найближчого будильника на ПК
bool wakeSent = false;
// Повтори: перший пакет після засинання ПК інколи не доходить — шлемо ще, доки ПК не озветься
uint32_t wolStart = 0, wolNext = 0, wolUntil = 0, wolEvery = 0;
char wolWhy = 0;

// Журнал (видно на сторінці й у /info): коли будили ПК і коли він замовкав/озивався — час годинника
#define PC_QUIET_MS 40000                 // Джарвіс шле «P» щопівхвилини; мовчить довше — ПК спить чи вимкнений
struct Ev { uint32_t t; char k; };       // k: a — будив перед будильником, w — кнопкою, s — ПК замовк, b — ПК озвався
Ev evLog[16];
uint32_t evN = 0;
bool pcQuiet = true;

void logEv(char k, uint32_t t = 0) {
  evLog[evN % 16] = {t ? t : (uint32_t)time(nullptr), k};
  evN++;
}

bool parseMac(const String& s, uint8_t* out) {
  int n = 0;
  String hex;
  for (size_t i = 0; i <= s.length() && n < 6; i++) {
    char ch = i < s.length() ? s[i] : ':';
    if (isxdigit((unsigned char)ch)) { hex += ch; continue; }
    if (hex.length() == 2) { out[n++] = (uint8_t)strtoul(hex.c_str(), nullptr, 16); }
    else if (hex.length()) return false;
    hex = "";
  }
  return n == 6;
}

String macStr() {
  char b[18];
  snprintf(b, sizeof(b), "%02X:%02X:%02X:%02X:%02X:%02X", pcMac[0], pcMac[1], pcMac[2], pcMac[3], pcMac[4], pcMac[5]);
  return String(b);
}

void savePcMac();
void loadPcMac();

// ---------------------------------------------------------------------------
// Безпечний режим: лічильник падінь у RTC-памʼяті
// ---------------------------------------------------------------------------
struct RtcState { uint32_t magic; uint32_t crashes; };
const uint32_t RTC_MAGIC = 0x4A415256;

void checkSafeMode() {
  RtcState s;
  ESP.rtcUserMemoryRead(0, (uint32_t*)&s, sizeof(s));
  rst_info* ri = ESP.getResetInfoPtr();
  bool crash = ri && (ri->reason == REASON_WDT_RST || ri->reason == REASON_EXCEPTION_RST ||
                      ri->reason == REASON_SOFT_WDT_RST);
  if (s.magic != RTC_MAGIC || !crash) s.crashes = 0;
  if (crash) s.crashes++;
  s.magic = RTC_MAGIC;
  ESP.rtcUserMemoryWrite(0, (uint32_t*)&s, sizeof(s));
  safeMode = s.crashes >= 3;
}

void clearCrashes() {
  RtcState s = {RTC_MAGIC, 0};
  ESP.rtcUserMemoryWrite(0, (uint32_t*)&s, sizeof(s));
}

// ---------------------------------------------------------------------------
// Екран
// ---------------------------------------------------------------------------
void applyBacklight(uint8_t pct) { analogWrite(PIN_BL, 255 - (uint16_t)pct * 255 / 100); }
void setBacklight(uint8_t pct) {
  brightness = pct > 100 ? 100 : pct;
  if (!nightOff) applyBacklight(brightness);
}

void bottomText(const String& s, uint16_t color) {   // рядок під обличчям (y 224..239 — поза буфером обличчя)
  if (!screenOk) return;
  tft.fillRect(0, 224, 240, 16, TFT_BLACK);
  if (s.length()) {
    tft.setTextColor(color, TFT_BLACK);
    tft.drawCentreString(s, 120, 224, 2);
  }
}

bool jpgOut(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t* bitmap) {
  if (y >= 240) return false;
  tft.pushImage(x, y, w, h, bitmap);
  return true;
}

void initScreen() {
  pinMode(PIN_BL, OUTPUT);
  analogWriteRange(255);
  analogWriteFreq(1000);
  applyBacklight(0);                       // поки малюємо — підсвітка вимкнена
  tft.init();
  tft.setRotation(0);
  tft.fillScreen(TFT_BLACK);
  screenOk = true;
  TJpgDec.setJpgScale(1);
  TJpgDec.setSwapBytes(true);
  TJpgDec.setCallback(jpgOut);
  face::begin(&tft);
  face::tick(millis());
  applyBacklight(brightness);
}

// ---------------------------------------------------------------------------
// Wi-Fi
// ---------------------------------------------------------------------------
String jsonValue(const String& s, const char* key) {
  String k = String("\"") + key + "\"";
  int i = s.indexOf(k);
  if (i < 0) return "";
  i = s.indexOf(':', i + k.length());
  if (i < 0) return "";
  int q = s.indexOf('"', i + 1);
  if (q < 0) return "";
  for (int j = i + 1; j < q; j++)
    if (!isspace((unsigned char)s[j])) return "";
  String out;
  for (int j = q + 1; j < (int)s.length() && s[j] != '"'; j++) {
    if (s[j] == '\\' && j + 1 < (int)s.length()) j++;
    out += s[j];
  }
  return out;
}

bool credsFromText(const String& s, String& ssid, String& pass) {
  String a = jsonValue(s, "ssid");
  if (!a.length()) return false;
  const char* keys[] = {"password", "pass", "psw", "pwd", "wifipass", "wifi_password", "passwd"};
  for (auto k : keys) {
    String b = jsonValue(s, k);
    if (b.length()) { ssid = a; pass = b; return true; }
  }
  ssid = a; pass = "";
  return true;
}

bool scanDir(const String& dir, String& ssid, String& pass, int depth) {
  Dir d = LittleFS.openDir(dir);
  while (d.next()) {
    String name = d.fileName();
    String path = dir + (dir.endsWith("/") ? "" : "/") + name;
    if (d.isDirectory()) {
      if (depth < 2 && scanDir(path, ssid, pass, depth + 1)) return true;
      continue;
    }
    String low = name; low.toLowerCase();
    if (low.endsWith(".gif") || low.endsWith(".jpg") || low.endsWith(".png") || low.endsWith(".html") ||
        low.endsWith(".js") || low.endsWith(".css") || low.endsWith(".bin") || d.fileSize() > 8192) continue;
    File f = LittleFS.open(path, "r");
    if (!f) continue;
    String s = f.readString();
    f.close();
    if (credsFromText(s, ssid, pass)) return true;
  }
  return false;
}

bool waitConnected(uint32_t ms) {
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < ms) {
    delay(40);
    if (screenOk) face::tick(millis());      // обличчя живе, поки шукаємо мережу
  }
  return WiFi.status() == WL_CONNECTED;
}

void startAp() {
  apMode = true;
  WiFi.mode(WIFI_AP);
  WiFi.softAP("Jarvis-Clock");
  credSource = "ap";
  bottomText("Wi-Fi: Jarvis-Clock 192.168.4.1", 0xFD20);
}

void startWifi() {
  WiFi.mode(WIFI_STA);
  WiFi.hostname(HOSTNAME);
  String ssid, pass;
  if (fsOk && LittleFS.exists(OWN_WIFI)) {
    File f = LittleFS.open(OWN_WIFI, "r");
    String s = f.readString();
    f.close();
    if (credsFromText(s, ssid, pass)) {
      WiFi.begin(ssid.c_str(), pass.c_str());
      if (waitConnected(20000)) { credSource = "own"; return; }
    }
  }
  station_config conf;
  wifi_station_get_config_default(&conf);
  if (conf.ssid[0]) {
    WiFi.begin();
    if (waitConnected(15000)) { credSource = "sdk"; return; }
  }
  if (fsOk && scanDir("/", ssid, pass, 0)) {
    WiFi.begin(ssid.c_str(), pass.c_str());
    if (waitConnected(20000)) { credSource = "fs"; return; }
  }
  startAp();
}

// ---------------------------------------------------------------------------
// Команди з ПК
// ---------------------------------------------------------------------------
void wakeUp() {
  nightAt = 0;
  if (nightOff) { nightOff = false; applyBacklight(brightness); }
}

void showFace() {                          // з картки — назад до обличчя (поява з крапки)
  if (screen == SC_FACE) return;
  screen = SC_FACE;
  cardRequested = false;
  tft.fillScreen(TFT_BLACK);
  clockShown = false; clockMinute = -1;
  face::expand();
}

void command(String line) {
  line.trim();
  if (!line.length()) return;
  if (pcQuiet) { logEv('b'); pcQuiet = false; }
  lastPc = millis();
  char c = line[0];
  String arg = line.length() > 2 ? line.substring(2) : "";
  arg.trim();
  if (c == 'F') {
    int sp = arg.indexOf(' ');
    String st = sp < 0 ? arg : arg.substring(0, sp);
    String mood = sp < 0 ? "" : arg.substring(sp + 1);
    wakeUp();
    face::setTalkMood(mood);
    face::setState(st.length() ? st : "idle");
    showFace();
  } else if (c == 'M') {
    face::setLevel((uint8_t)constrain(arg.toInt(), 0, 100));
  } else if (c == 'L') {
    int sp = arg.indexOf(' ');
    face::look(arg.toInt(), sp < 0 ? 0 : arg.substring(sp + 1).toInt());
  } else if (c == 'B') {
    setBacklight((uint8_t)constrain(arg.toInt(), 0, 100));
  } else if (c == 'N') {
    showFace();
    face::setState("night");
    nightAt = millis();
  } else if (c == 'W') {
    wakeUp();
    if (face::state() == "night") face::setState("idle");
    face::activity();
  } else if (c == 'K') {                   // MAC компʼютера — щоб будити його «магічним пакетом»
    uint8_t m[6];
    if (parseMac(arg, m) && memcmp(m, pcMac, 6) != 0) { memcpy(pcMac, m, 6); pcMacOk = true; savePcMac(); }
  } else if (c == 'A') {                   // коли найближчий будильник/нагадування (Unix-час) — розбудити ПК заздалегідь
    uint32_t a = (uint32_t)strtoul(arg.c_str(), nullptr, 10);
    if (a != wakeAt) { wakeAt = a; wakeSent = false; }
  }
  // 'P' — лише «ПК живий» (lastPc уже оновлено)
}

void handleUdp() {
  int n = udp.parsePacket();
  while (n > 0) {
    char buf[200];
    int len = udp.read(buf, sizeof(buf) - 1);
    if (len > 0) {
      buf[len] = 0;
      String s(buf);
      int start = 0;
      while (start < (int)s.length()) {
        int nl = s.indexOf('\n', start);
        if (nl < 0) nl = s.length();
        command(s.substring(start, nl));
        start = nl + 1;
      }
    }
    n = udp.parsePacket();
  }
}

void savePcMac() {
  if (!fsOk) return;
  File f = LittleFS.open(PC_FILE, "w");
  if (f) { f.print("{\"mac\":\"" + macStr() + "\"}"); f.close(); }
}

void loadPcMac() {
  if (!fsOk || !LittleFS.exists(PC_FILE)) return;
  File f = LittleFS.open(PC_FILE, "r");
  String s = f.readString();
  f.close();
  pcMacOk = parseMac(jsonValue(s, "mac"), pcMac);
}

int sendWol() {                             // кілька копій на обидві широкомовні адреси — пакети по Wi-Fi губляться
  if (!pcMacOk || apMode) return 0;
  uint8_t pkt[102];
  memset(pkt, 0xFF, 6);
  for (int i = 0; i < 16; i++) memcpy(pkt + 6 + i * 6, pcMac, 6);
  IPAddress ip = WiFi.localIP(), mask = WiFi.subnetMask(), bcast;
  for (int i = 0; i < 4; i++) bcast[i] = ip[i] | (uint8_t)~mask[i];
  int sent = 0;
  for (int k = 0; k < 3; k++) {
    for (IPAddress dst : {IPAddress(255, 255, 255, 255), bcast}) {
      for (uint16_t port : {(uint16_t)9, (uint16_t)7}) {
        udp.beginPacket(dst, port);
        udp.write(pkt, sizeof(pkt));
        if (udp.endPacket()) sent++;
      }
    }
    delay(30);
  }
  wolCount++;
  return sent;
}

// розбудити зараз і повторювати кожні everyMs, доки ПК не озветься (або минуло forMs)
int wakePc(char why, uint32_t forMs, uint32_t everyMs) {
  int n = sendWol();
  if (!n) return 0;
  logEv(why);
  wolWhy = why;
  wolStart = millis();
  wolEvery = everyMs;
  wolNext = wolStart + everyMs;
  wolUntil = wolStart + forMs;
  if (!wolUntil) wolUntil = 1;
  return n;
}

void wolRepeat() {
  if (!wolUntil) return;
  uint32_t now = millis();
  if ((int32_t)(lastPc - wolStart) > 0 || (int32_t)(now - wolUntil) >= 0) { wolUntil = 0; return; }
  if ((int32_t)(now - wolNext) >= 0) {
    if (sendWol()) logEv(wolWhy);
    wolNext = now + wolEvery;
  }
}

String hms(uint32_t t) {                   // Unix-час → «20:16:33» за місцевим часом
  time_t tt = t;
  struct tm* lt = localtime(&tt);
  char b[12];
  snprintf(b, sizeof(b), "%02d:%02d:%02d", lt->tm_hour, lt->tm_min, lt->tm_sec);
  return b;
}

// ---------------------------------------------------------------------------
// Вебсервер
// ---------------------------------------------------------------------------
String infoJson() {
  String s = "{";
  s += "\"version\":\"" FW_VERSION "\",";
  s += "\"ip\":\"" + (apMode ? WiFi.softAPIP().toString() : WiFi.localIP().toString()) + "\",";
  s += "\"rssi\":" + String(apMode ? 0 : WiFi.RSSI()) + ",";
  s += "\"heap\":" + String(ESP.getFreeHeap()) + ",";
  s += "\"sketch\":" + String(ESP.getSketchSize()) + ",";
  s += "\"free_sketch\":" + String(ESP.getFreeSketchSpace()) + ",";
  s += "\"uptime\":" + String(millis() / 1000) + ",";
  s += "\"safe_mode\":" + String(safeMode ? "true" : "false") + ",";
  s += "\"screen\":\"" + String(screen == SC_FACE ? "face" : screen == SC_CARD ? "card" : "to_card") + "\",";
  s += "\"face\":\"" + face::state() + "\",";
  s += "\"frames\":" + String(face::frames()) + ",";
  s += "\"draw_us\":" + String(face::drawUs()) + ",";
  s += "\"push_us\":" + String(face::pushUs()) + ",";
  s += "\"pc_seen_s\":" + (lastPc ? String((millis() - lastPc) / 1000) : String(-1)) + ",";
  s += "\"night\":" + String(nightAt ? "true" : "false") + ",";
  s += "\"fs\":" + String(fsOk ? "true" : "false") + ",";
  s += "\"wifi_from\":\"" + credSource + "\",";
  s += "\"pc_mac\":\"" + (pcMacOk ? macStr() : String("")) + "\",";
  s += "\"wake_at\":" + String(wakeAt) + ",";
  s += "\"wol_sent\":" + String(wolCount) + ",";
  s += "\"now\":" + String((uint32_t)time(nullptr)) + ",";
  s += "\"log\":[";
  uint32_t first = evN > 16 ? evN - 16 : 0;
  for (uint32_t i = first; i != evN; i++) {
    const Ev& e = evLog[i % 16];
    if (i != first) s += ",";
    s += "[" + String(e.t) + ",\"" + String(e.k) + "\"]";
  }
  s += "],";
  s += "\"brightness\":" + String(brightness);
  s += "}";
  return s;
}

String logHtml() {                        // журнал людською мовою — для сторінки на телефоні
  String s;
  uint32_t first = evN > 16 ? evN - 16 : 0;
  for (uint32_t i = evN; i != first; i--) {  // нові згори
    const Ev& e = evLog[(i - 1) % 16];
    const char* what = e.k == 'a' ? "будив ПК перед будильником" : e.k == 'w' ? "будив ПК кнопкою"
                     : e.k == 's' ? "ПК замовк (спить чи вимкнений)" : "ПК на звʼязку";
    s += (e.t > 1700000000 ? hms(e.t) : String("--:--:--")) + " — " + what + "<br>";
  }
  return s;
}

const char PAGE_HEAD[] PROGMEM =
    "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
    "<title>Jarvis clock</title><style>body{font:15px system-ui;background:#0b0d10;color:#e8eef3;max-width:520px;"
    "margin:24px auto;padding:0 14px}a,button,input{font:inherit}a{color:#9fd3ff}input{padding:6px;margin:4px 0;"
    "width:100%;box-sizing:border-box}code{color:#9fb0bf;word-break:break-all}</style>";

void handleRoot() {
  String s = FPSTR(PAGE_HEAD);
  s += "<h2>Джарвіс — годинник</h2>";
  uint32_t quiet = lastPc ? (millis() - lastPc) / 1000 : 0;
  s += !lastPc ? String("<p>Компʼютер ще не озивався після запуску годинника.</p>")
       : quiet * 1000 < PC_QUIET_MS ? String("<p>Компʼютер <b>на звʼязку</b>.</p>")
       : "<p>Компʼютер мовчить " + (quiet < 120 ? String(quiet) + " с" : String(quiet / 60) + " хв") +
         " — мабуть, <b>спить</b> або вимкнений.</p>";
  if (pcMacOk)                                // велика кнопка — зручно натиснути з телефона
    s += "<form method=post action=/wakepc><button style='font-size:22px;padding:16px 22px;width:100%;"
         "border-radius:14px;border:0;background:#fff;color:#000'>Розбудити компʼютер</button></form>"
         "<p style='color:#7d8a97'>Шле «магічний пакет» (Wake-on-LAN) на " + macStr() + "</p>";
  else
    s += "<p style='color:#7d8a97'>Розбудити компʼютер можна буде, щойно Джарвіс на ПК повідомить свою адресу.</p>";
  if (evN) s += "<p style='color:#9fb0bf'>" + logHtml() + "</p>";
  s += "<details><summary>Технічне</summary><p><code>" + infoJson() + "</code></p></details>";
  s += "<p><a href=/update>Оновити прошивку</a> (сюди ж можна залити заводську <code>SDP_*.bin</code>)</p>";
  s += "<p><a href=/wifi>Змінити Wi-Fi</a></p>";
  s += "<form method=post action=/reboot><button>Перезавантажити</button></form>";
  server.send(200, "text/html; charset=utf-8", s);
}

void handleWifiForm() {
  String s = FPSTR(PAGE_HEAD);
  s += "<h2>Wi-Fi</h2><form method=post action=/wifi>Мережа<input name=ssid>Пароль<input name=pass type=password>"
       "<button>Зберегти й перезавантажити</button></form>";
  server.send(200, "text/html; charset=utf-8", s);
}

void handleWifiSave() {
  String ssid = server.arg("ssid"), pass = server.arg("pass");
  if (!ssid.length() || !fsOk) {
    server.send(400, "text/plain; charset=utf-8", "Потрібна назва мережі");
    return;
  }
  ssid.replace("\"", "\\\""); pass.replace("\"", "\\\"");
  File f = LittleFS.open(OWN_WIFI, "w");
  f.print("{\"ssid\":\"" + ssid + "\",\"password\":\"" + pass + "\"}");
  f.close();
  server.send(200, "text/plain; charset=utf-8", "Збережено, перезавантажуюсь");
  delay(500);
  ESP.restart();
}

// власний оновлювач (як ESP8266HTTPUpdateServer), але спершу звільняє памʼять обличчя
void handleUpdatePage() {
  String s = FPSTR(PAGE_HEAD);
  s += "<h2>Оновлення прошивки</h2><form method=post enctype=multipart/form-data>"
       "<input type=file name=firmware accept=.bin><button>Залити</button></form>";
  server.send(200, "text/html; charset=utf-8", s);
}

void handleUpdateDone() {
  bool ok = !Update.hasError();
  server.send(ok ? 200 : 500, "text/plain", ok ? "OK, rebooting" : "FAIL");
  delay(400);
  ESP.restart();
}

void handleUpdateUpload() {
  HTTPUpload& up = server.upload();
  if (up.status == UPLOAD_FILE_START) {
    otaActive = true;
    face::end();
    udp.stop();
    if (screenOk) { tft.fillScreen(TFT_BLACK); bottomText("Updating...", TFT_WHITE); }
    uint32_t maxSketch = (ESP.getFreeSketchSpace() - 0x1000) & 0xFFFFF000;
    Update.begin(maxSketch, U_FLASH);
  } else if (up.status == UPLOAD_FILE_WRITE) {
    Update.write(up.buf, up.currentSize);
  } else if (up.status == UPLOAD_FILE_END) {
    Update.end(true);
  } else if (up.status == UPLOAD_FILE_ABORTED) {
    Update.end();
  }
  yield();
}

void handleCardDone() {
  server.send(cardOk ? 200 : 500, "text/plain", cardOk ? "ok" : "fail");
  if (cardOk) cardRequested = true;
}

void handleCardUpload() {
  HTTPUpload& up = server.upload();
  if (up.status == UPLOAD_FILE_START) {
    lastPc = millis();
    cardFile = LittleFS.open(CARD_FILE ".tmp", "w");
    cardOk = (bool)cardFile;
  } else if (up.status == UPLOAD_FILE_WRITE) {
    if (cardFile && cardFile.write(up.buf, up.currentSize) != up.currentSize) cardOk = false;
  } else if (up.status == UPLOAD_FILE_END || up.status == UPLOAD_FILE_ABORTED) {
    if (cardFile) cardFile.close();
    if (up.status == UPLOAD_FILE_ABORTED) cardOk = false;
    if (cardOk) { LittleFS.remove(CARD_FILE); cardOk = LittleFS.rename(CARD_FILE ".tmp", CARD_FILE); }
  }
}

void handleFb() {                          // сирий 4-бітний кадр 240×216 — щоб бачити обличчя з ПК
  const uint8_t* b = face::buffer();
  if (!b) { server.send(503, "text/plain", "no buffer"); return; }
  server.setContentLength(face::bufferSize());
  server.send(200, "application/octet-stream", "");
  size_t n = face::bufferSize(), off = 0;
  while (off < n) {
    size_t chunk = n - off > 1024 ? 1024 : n - off;
    server.sendContent((const char*)b + off, chunk);
    off += chunk;
  }
}

void setupServer() {
  server.on("/", HTTP_GET, handleRoot);
  server.on("/info", HTTP_GET, []() { server.send(200, "application/json", infoJson()); });
  server.on("/wifi", HTTP_GET, handleWifiForm);
  server.on("/wifi", HTTP_POST, handleWifiSave);
  server.on("/reboot", HTTP_POST, []() {
    server.send(200, "text/plain", "ok");
    delay(300);
    ESP.restart();
  });
  server.on("/bl", HTTP_GET, []() {
    if (server.hasArg("v")) setBacklight(server.arg("v").toInt());
    server.send(200, "application/json", infoJson());
  });
  server.on("/cmd", HTTP_GET, []() {
    String c = server.arg("c");
    c.replace("|", "\n");
    int start = 0;
    while (start < (int)c.length()) {
      int nl = c.indexOf('\n', start);
      if (nl < 0) nl = c.length();
      command(c.substring(start, nl));
      start = nl + 1;
    }
    server.send(200, "application/json", infoJson());
  });
  server.on("/fb", HTTP_GET, handleFb);
  server.on("/wakepc", []() {                // GET або POST: розбудити компʼютер (і повторювати пів хвилини)
    int n = wakePc('w', 30000, 5000);
    if (server.method() == HTTP_POST) {
      String s = FPSTR(PAGE_HEAD);
      if (n)                                  // сторінка сама скаже, коли ПК озветься (Джарвіс на ньому шле «я тут»)
        s += F("<h2 id=h>Надіслав сигнал — чекаю, поки компʼютер озветься…</h2><p id=p style='color:#7d8a97'></p>"
               "<script>var t0=Date.now();function f(){fetch('/info').then(function(r){return r.json()})"
               ".then(function(j){var s=(Date.now()-t0)/1000;if(j.pc_seen_s>=0&&j.pc_seen_s<s){"
               "h.textContent='Компʼютер прокинувся ✓';p.textContent='';return}"
               "p.textContent='Минуло '+Math.round(s)+' с'+(s>45?' — не озивається. Він точно спить, а не вимкнений? "
               "Спробуйте ще раз.':'');if(s<120)setTimeout(f,2000)})"
               ".catch(function(){setTimeout(f,3000)})}setTimeout(f,1500)</script>");
      else
        s += "<h2>Не знаю адреси компʼютера</h2>";
      s += "<p><a href=/>Назад</a></p>";
      server.send(200, "text/html; charset=utf-8", s);
    } else {
      server.send(200, "application/json", String("{\"sent\":") + n + ",\"mac\":\"" + (pcMacOk ? macStr() : "") + "\"}");
    }
  });
  server.on("/card", HTTP_POST, handleCardDone, handleCardUpload);
  server.on("/update", HTTP_GET, handleUpdatePage);
  server.on("/update", HTTP_POST, handleUpdateDone, handleUpdateUpload);
  server.onNotFound([]() { server.send(404, "text/plain", "not found"); });
  server.begin();
}

// ---------------------------------------------------------------------------
void setup() {
  checkSafeMode();
  LittleFSConfig cfg;
  cfg.setAutoFormat(false);             // ніколи не форматувати: там налаштування заводської прошивки
  LittleFS.setConfig(cfg);
  fsOk = LittleFS.begin();
  loadPcMac();
  if (!safeMode) initScreen();
  startWifi();
  setupServer();
  MDNS.begin(HOSTNAME);
  MDNS.addService("http", "tcp", 80);
  MDNS.addService("jarvis", "udp", UDP_PORT);
  udp.begin(UDP_PORT);
  configTime("EET-2EEST,M3.5.0/3,M10.5.0/4", "pool.ntp.org", "time.google.com");
  if (safeMode) return;
  bottomText(apMode ? "AP 192.168.4.1" : WiFi.localIP().toString(), 0x7BEF);
  bootStatusUntil = millis() + 8000;
}

void loop() {
  server.handleClient();
  if (otaActive) return;
  MDNS.update();
  handleUdp();
  uint32_t now = millis();
  static bool cleared = false;
  if (!cleared && now > 30000) { clearCrashes(); cleared = true; }   // пропрацювали 30 с — це не цикл падінь

  // за 90 с до будильника чи нагадування на ПК — будимо компʼютер: якщо він спить, таймер там не спрацює
  if (wakeAt && !wakeSent && pcMacOk) {
    time_t nowT = time(nullptr);
    if (nowT > 1700000000 && (uint32_t)nowT + 90 >= wakeAt) {
      if ((uint32_t)nowT < wakeAt + 600) wakePc('a', 60000, 15000);   // давно минуле — не будимо
      wakeSent = true;
    }
  }
  wolRepeat();
  if (!pcQuiet && lastPc && now - lastPc > PC_QUIET_MS) {           // ПК замовк — записуємо, коли чули востаннє
    pcQuiet = true;
    logEv('s', (uint32_t)time(nullptr) - (now - lastPc) / 1000);
  }
  if (safeMode || !screenOk) return;

  if (bootStatusUntil && now > bootStatusUntil) { bootStatusUntil = 0; bottomText("", 0); }

  // картка: обличчя згортається в крапку → JPEG з ПК на весь екран
  if (cardRequested && screen == SC_FACE) { screen = SC_TO_CARD; face::collapse(); }
  if ((screen == SC_TO_CARD && face::collapsed()) || (cardRequested && screen == SC_CARD)) {
    cardRequested = false;
    tft.fillScreen(TFT_BLACK);
    TJpgDec.drawFsJpg(0, 0, CARD_FILE, LittleFS);
    screen = SC_CARD;
    clockShown = false;
  }

  // сон: за хвилину плавно гасне
  if (nightAt && !nightOff && now - nightAt > 60000) {
    uint32_t k = now - nightAt - 60000;
    if (k >= 3000) { nightOff = true; applyBacklight(0); }
    else applyBacklight((uint8_t)(brightness * (3000 - k) / 3000));
  }

  // ПК мовчить понад 2 хв — унизу тьмяний годинник (час з інтернету)
  bool standby = !bootStatusUntil && screen == SC_FACE && (!lastPc || now - lastPc > 120000);
  time_t t = time(nullptr);
  struct tm* lt = localtime(&t);
  if (standby && lt->tm_year > 120) {
    if (!clockShown || lt->tm_min != clockMinute) {
      char buf[8];
      snprintf(buf, sizeof(buf), "%02d:%02d", lt->tm_hour, lt->tm_min);
      bottomText(buf, 0x6B4D);
      clockShown = true; clockMinute = lt->tm_min;
    }
  } else if (clockShown && !standby) {
    bottomText("", 0);
    clockShown = false;
  }

  static uint32_t lastFrame = 0;
  if (screen != SC_CARD && now - lastFrame >= 25) {    // до 40 кадрів/с
    lastFrame = now;
    face::tick(now);
  }
}
