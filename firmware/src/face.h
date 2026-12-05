// Обличчя Джарвіса: власний рушій малювання (4 біти сірого, згладжування й сяйво через поля відстаней)
// і анімація — ті самі емоції, що в faces.py / на сторінці, але живуть у самому годиннику.
#pragma once
#include <Arduino.h>
#include <TFT_eSPI.h>

namespace face {

const int W = 240, H = 216, Y0 = 8;     // буфер кадру: рядки 8..223 екрана (низ — під годинник)

bool begin(TFT_eSPI* tft);              // виділити буфер (~26 КБ)
void end();                             // звільнити (перед оновленням прошивки)
bool ready();

void setState(const String& s);         // idle listen think talk happy confused sleep wink love cool alarm
                                        // sad angry laugh shy star dizzy sus wow dance
const String& state();
void setTalkMood(const String& s);      // з якою емоцією говорить (очі), рот — промова
void setLevel(uint8_t v);               // 0..100 — гучність голосу (рот) або мікрофона (під час «слухаю»)
void look(int x, int y);                // погляд, -10..10
void activity();                        // щось сталося — «нудьгувати» почне не одразу

void collapse();                        // згорнутись у світну крапку (перед карткою)
bool collapsed();
void expand();                          // поява з крапки
bool tick(uint32_t now);                // крок анімації; true — щось перемальовано

const uint8_t* buffer();                // для /fb (налагодження)
size_t bufferSize();
uint32_t drawUs();
uint32_t pushUs();
uint32_t frames();
}
