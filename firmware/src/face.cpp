// Рушій обличчя. Кадр — 4 біти на піксель (16 відтінків сірого) у власному буфері 240×216.
// Кожна фігура задається «полем відстаней» (SDF) у цілих числах (1/16 пікселя): із відстані до краю
// беремо яскравість за таблицею — так виходять і згладжені краї, і мʼяке сяйво, як у faces.py.
// Змінені рядки перетворюються на RGB565 і йдуть на екран; якщо нічого не змінилось — кадр пропускаємо.
#include "face.h"
#include <math.h>

namespace face {

static TFT_eSPI* T = nullptr;
static uint8_t* fb = nullptr;
static const size_t FB_BYTES = (size_t)W * H / 2;
static uint16_t PAL[16];
static const int LUT_OFS = 32, LUT_N = 32 + 176;        // відстань від -2 до +11 px (1/16 px)
static uint8_t LUT[LUT_N], COV[LUT_N];
static uint32_t tDraw = 0, tPush = 0, nFrames = 0;
static uint16_t line[W];

// Перемальовуємо лише прямокутник, де щось змінилось: спершу «вимірюємо», де будуть змінені частини
// (очі / рот / додатки), потім чистимо цей прямокутник і малюємо в ньому все з обрізанням.
struct Box {
  int x0 = 9999, y0 = 9999, x1 = -1, y1 = -1;
  bool empty() const { return x1 < x0 || y1 < y0; }
  void add(int a0, int b0, int a1, int b1) {
    if (a0 < x0) x0 = a0;
    if (b0 < y0) y0 = b0;
    if (a1 > x1) x1 = a1;
    if (b1 > y1) y1 = b1;
  }
  void add(const Box& o) { if (!o.empty()) add(o.x0, o.y0, o.x1, o.y1); }
};
static Box clipR;
static bool measuring = false;

// список прямокутників: близькі (до 12 px) зливаються — менше дрібних передач на екран
struct BoxList {
  static const int MAXB = 14;
  int n = 0;
  Box b[MAXB];
  static bool near(const Box& a, const Box& c) {
    return !(c.x0 > a.x1 + 12 || c.x1 < a.x0 - 12 || c.y0 > a.y1 + 12 || c.y1 < a.y0 - 12);
  }
  void add(const Box& x) {
    if (x.empty()) return;
    Box m = x;
    for (bool merged = true; merged;) {                 // поглинаємо всі сусідні
      merged = false;
      for (int i = 0; i < n; i++)
        if (near(b[i], m)) { m.add(b[i]); b[i] = b[--n]; merged = true; break; }
    }
    if (n < MAXB) b[n++] = m;
    else b[n - 1].add(m);
  }
  void add(const BoxList& o) { for (int i = 0; i < o.n; i++) add(o.b[i]); }
};
static BoxList measured;
static const int GLOW = 8;                 // запас під сяйво, px

// ---------------------------------------------------------------------------
// Математика
// ---------------------------------------------------------------------------
static inline int32_t Q(float v) { return (int32_t)lroundf(v * 16.0f); }
static inline int32_t iabs32(int32_t v) { return v < 0 ? -v : v; }
static inline int32_t imax(int32_t a, int32_t b) { return a > b ? a : b; }
static inline int32_t imin(int32_t a, int32_t b) { return a < b ? a : b; }
static inline uint32_t isqrt32(uint32_t n) {
  uint32_t r = 0, b = 1UL << 30;
  while (b > n) b >>= 2;
  while (b) {
    if (n >= r + b) { n -= r + b; r = (r >> 1) + b; }
    else r >>= 1;
    b >>= 2;
  }
  return r;
}
static inline int32_t len2(int32_t x, int32_t y) { return (int32_t)isqrt32((uint32_t)(x * x + y * y)); }
static inline float easef(float x) { return x * x * (3 - 2 * x); }
static inline float clamp01(float x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }
static inline float frand() { return (float)random(10000) / 10000.0f; }

// ---------------------------------------------------------------------------
// Растеризація: для кожного пікселя рамки — відстань до фігури → яскравість
// ---------------------------------------------------------------------------
// межі фігури (+запас) → у межах буфера; у режимі вимірювання лише запамʼятовуємо, де фігура
static inline bool clipBox(int& x0, int& y0, int& x1, int& y1, int margin) {
  x0 -= margin; y0 -= margin; x1 += margin; y1 += margin;
  if (x0 < 0) x0 = 0;
  if (x1 > W - 1) x1 = W - 1;
  if (y0 < Y0) y0 = Y0;
  if (y1 > Y0 + H - 1) y1 = Y0 + H - 1;
  if (x0 > x1 || y0 > y1) return false;
  if (measuring) { Box bx; bx.add(x0, y0, x1, y1); measured.add(bx); return false; }
  if (x0 < clipR.x0) x0 = clipR.x0;
  if (x1 > clipR.x1) x1 = clipR.x1;
  if (y0 < clipR.y0) y0 = clipR.y0;
  if (y1 > clipR.y1) y1 = clipR.y1;
  return x0 <= x1 && y0 <= y1;
}

template <typename F>
static void raster(float fx0, float fy0, float fx1, float fy1, uint8_t peak, F sdf) {
  int x0 = (int)floorf(fx0), y0 = (int)floorf(fy0), x1 = (int)ceilf(fx1), y1 = (int)ceilf(fy1);
  if (!peak || !clipBox(x0, y0, x1, y1, GLOW)) return;
  for (int y = y0; y <= y1; y++) {
    int32_t py = (y << 4) + 8;
    uint8_t* row = fb + (y - Y0) * (W / 2);
    for (int x = x0; x <= x1; x++) {
      int32_t i = sdf((x << 4) + 8, py) + LUT_OFS;
      if (i >= LUT_N) continue;
      uint8_t v = i <= 0 ? 15 : LUT[i];
      if (!v) continue;
      if (peak < 15) v = (v * peak + 7) / 15;
      uint8_t* p = row + (x >> 1);
      if (x & 1) { if ((*p & 0x0F) < v) *p = (*p & 0xF0) | v; }
      else { if ((*p >> 4) < v) *p = (*p & 0x0F) | (v << 4); }
    }
  }
}

// «вирізати» фігуру (чорним, зі згладженим краєм) — повіки сумних/злих очей, скельця окулярів
template <typename F>
static void rasterCut(float fx0, float fy0, float fx1, float fy1, F sdf) {
  int x0 = (int)floorf(fx0), y0 = (int)floorf(fy0), x1 = (int)ceilf(fx1), y1 = (int)ceilf(fy1);
  if (!clipBox(x0, y0, x1, y1, 1)) return;
  for (int y = y0; y <= y1; y++) {
    int32_t py = (y << 4) + 8;
    uint8_t* row = fb + (y - Y0) * (W / 2);
    for (int x = x0; x <= x1; x++) {
      int32_t i = sdf((x << 4) + 8, py) + LUT_OFS;
      if (i >= LUT_N) continue;
      uint8_t c = i <= 0 ? 15 : COV[i];
      if (!c) continue;
      uint8_t* p = row + (x >> 1);
      if (x & 1) { uint8_t o = *p & 0x0F; *p = (*p & 0xF0) | (uint8_t)(o * (15 - c) / 15); }
      else { uint8_t o = *p >> 4; *p = (*p & 0x0F) | (uint8_t)((o * (15 - c) / 15) << 4); }
    }
  }
}

// зафарбувати фігуру рівним тоном (язик у «сміху»)
template <typename F>
static void rasterSet(float fx0, float fy0, float fx1, float fy1, uint8_t val, F sdf) {
  int x0 = (int)floorf(fx0), y0 = (int)floorf(fy0), x1 = (int)ceilf(fx1), y1 = (int)ceilf(fy1);
  if (!clipBox(x0, y0, x1, y1, 1)) return;
  for (int y = y0; y <= y1; y++) {
    int32_t py = (y << 4) + 8;
    uint8_t* row = fb + (y - Y0) * (W / 2);
    for (int x = x0; x <= x1; x++) {
      int32_t i = sdf((x << 4) + 8, py) + LUT_OFS;
      if (i >= LUT_N) continue;
      uint8_t c = i <= 0 ? 15 : COV[i];
      if (!c) continue;
      uint8_t* p = row + (x >> 1);
      uint8_t o = (x & 1) ? (*p & 0x0F) : (*p >> 4);
      uint8_t v = (uint8_t)(o + ((int)val - (int)o) * c / 15);
      if (x & 1) *p = (*p & 0xF0) | v;
      else *p = (*p & 0x0F) | (v << 4);
    }
  }
}

// ---------------------------------------------------------------------------
// Фігури (координати в пікселях екрана, як у faces.py)
// ---------------------------------------------------------------------------
static inline int32_t sdBox(int32_t px, int32_t py, int32_t CX, int32_t CY, int32_t AX, int32_t AY, int32_t R) {
  int32_t qx = iabs32(px - CX) - AX, qy = iabs32(py - CY) - AY;
  if (qx > 0 && qy > 0) return len2(qx, qy) - R;
  return imax(qx, qy) - R;
}

static void roundBox(float cx, float cy, float hw, float hh, float r, uint8_t peak = 15) {
  if (hw <= 0.2f || hh <= 0.2f) return;
  r = fminf(r, fminf(hw, hh));
  int32_t CX = Q(cx), CY = Q(cy), AX = Q(hw - r), AY = Q(hh - r), R = Q(r);
  raster(cx - hw, cy - hh, cx + hw, cy + hh, peak,
         [=](int32_t px, int32_t py) { return sdBox(px, py, CX, CY, AX, AY, R); });
}

static void pill(float cx, float cy, float w, float h, uint8_t peak = 15) {
  roundBox(cx, cy, w / 2, h / 2, fminf(w, h) / 2, peak);
}

// обвідка заокругленого прямокутника (зовнішні півсторони hw/hh, товщина w — всередину)
static void roundBoxStroke(float cx, float cy, float hw, float hh, float r, float w, uint8_t peak = 15) {
  float chw = hw - w / 2, chh = hh - w / 2, cr = fmaxf(0.5f, r - w / 2);
  int32_t CX = Q(cx), CY = Q(cy), AX = Q(chw - cr), AY = Q(chh - cr), R = Q(cr), HW = Q(w / 2);
  raster(cx - hw, cy - hh, cx + hw, cy + hh, peak,
         [=](int32_t px, int32_t py) { return iabs32(sdBox(px, py, CX, CY, AX, AY, R)) - HW; });
}

static void ellipseFill(float cx, float cy, float rx, float ry, uint8_t peak = 15) {
  if (rx <= 0.2f || ry <= 0.2f) return;
  int32_t CX = Q(cx), CY = Q(cy), RX = Q(rx), KI = (int32_t)(4096.0f * rx / ry);
  raster(cx - rx, cy - ry, cx + rx, cy + ry, peak, [=](int32_t px, int32_t py) {
    int32_t vx = px - CX, vy = ((py - CY) * KI) >> 12;
    return len2(vx, vy) - RX;
  });
}

static void circleFill(float cx, float cy, float r, uint8_t peak = 15) { ellipseFill(cx, cy, r, r, peak); }

// як ellipse(outline, width) у PIL: rx/ry — зовнішній край, товщина w усередину
static void ringStroke(float cx, float cy, float rx, float ry, float w, uint8_t peak = 15) {
  float crx = fmaxf(0.5f, rx - w / 2), cry = fmaxf(0.5f, ry - w / 2);
  int32_t CX = Q(cx), CY = Q(cy), RC = Q(crx), HW = Q(w / 2), KI = (int32_t)(4096.0f * crx / cry);
  raster(cx - rx, cy - ry, cx + rx, cy + ry, peak, [=](int32_t px, int32_t py) {
    int32_t vx = px - CX, vy = ((py - CY) * KI) >> 12;
    return iabs32(len2(vx, vy) - RC) - HW;
  });
}

// відрізок із круглими кінцями
static void capsule(float ax, float ay, float bx, float by, float w, uint8_t peak = 15) {
  int32_t AX = Q(ax), AY = Q(ay), BAX = Q(bx) - AX, BAY = Q(by) - AY, HW = Q(w / 2);
  int64_t den = (int64_t)BAX * BAX + (int64_t)BAY * BAY;
  int64_t inv = den ? ((int64_t)1 << 40) / den : 0;
  raster(fminf(ax, bx) - w / 2, fminf(ay, by) - w / 2, fmaxf(ax, bx) + w / 2, fmaxf(ay, by) + w / 2, peak,
         [=](int32_t px, int32_t py) {
           int32_t pax = px - AX, pay = py - AY;
           int64_t num = (int64_t)pax * BAX + (int64_t)pay * BAY;
           if (num < 0) num = 0;
           if (num > den) num = den;
           int64_t h = num * inv;                       // Q40
           int32_t cx = (int32_t)(((int64_t)BAX * h) >> 40), cy = (int32_t)(((int64_t)BAY * h) >> 40);
           return len2(pax - cx, pay - cy) - HW;
         });
}

// дуга як _arc у faces.py: рамка cx±rx, cy±ry (зовнішній край), кути PIL (0° — праворуч, за годинниковою)
static void arcStroke(float cx, float cy, float rx, float ry, float a0, float a1, float w, uint8_t peak = 15) {
  float rc = fmaxf(0.5f, rx - w / 2), ryc = fmaxf(0.5f, ry - w / 2);
  float r0 = a0 * (float)M_PI / 180, r1 = a1 * (float)M_PI / 180;
  int32_t CX = Q(cx), CY = Q(cy), RC = Q(rc), HW = Q(w / 2), KI = (int32_t)(4096.0f * rc / ryc);
  int32_t SX = (int32_t)(cosf(r0) * 4096), SY = (int32_t)(sinf(r0) * 4096);
  int32_t EX = (int32_t)(cosf(r1) * 4096), EY = (int32_t)(sinf(r1) * 4096);
  int32_t CSX = (RC * SX) >> 12, CSY = (RC * SY) >> 12, CEX = (RC * EX) >> 12, CEY = (RC * EY) >> 12;
  raster(cx - rx, cy - ry, cx + rx, cy + ry, peak, [=](int32_t px, int32_t py) {
    int32_t vx = px - CX, vy = ((py - CY) * KI) >> 12;
    bool in = ((int64_t)SX * vy - (int64_t)SY * vx >= 0) && ((int64_t)vx * EY - (int64_t)vy * EX >= 0);
    if (in) return iabs32(len2(vx, vy) - RC) - HW;
    return imin(len2(vx - CSX, vy - CSY), len2(vx - CEX, vy - CEY)) - HW;
  });
}

// нижня половина еліпса з центром (cx, ccy) — як chord(0..180) у PIL
static void halfEllipseDown(float cx, float ccy, float rx, float ry, uint8_t peak = 15) {
  int32_t CX = Q(cx), CCY = Q(ccy), RX = Q(rx), KI = (int32_t)(4096.0f * rx / ry);
  raster(cx - rx, ccy, cx + rx, ccy + ry, peak, [=](int32_t px, int32_t py) {
    int32_t vx = px - CX, vy = ((py - CCY) * KI) >> 12;
    return imax(len2(vx, vy) - RX, CCY - py);
  });
}

// опуклий многокутник: відстань ≈ найбільша з відстаней до площин ребер
struct Poly {
  int n;
  int32_t nx[10], ny[10], c[10];
  float x0, y0, x1, y1;
};

static void polyMake(Poly& P, const float* xs, const float* ys, int n) {
  P.n = n;
  float mx = 0, my = 0;
  P.x0 = P.x1 = xs[0]; P.y0 = P.y1 = ys[0];
  for (int i = 0; i < n; i++) {
    mx += xs[i]; my += ys[i];
    P.x0 = fminf(P.x0, xs[i]); P.x1 = fmaxf(P.x1, xs[i]);
    P.y0 = fminf(P.y0, ys[i]); P.y1 = fmaxf(P.y1, ys[i]);
  }
  mx /= n; my /= n;
  for (int i = 0; i < n; i++) {
    int j = (i + 1) % n;
    float ex = xs[j] - xs[i], ey = ys[j] - ys[i], l = sqrtf(ex * ex + ey * ey);
    if (l < 1e-3f) l = 1e-3f;
    float nx = ey / l, ny = -ex / l;
    if (nx * (mx - xs[i]) + ny * (my - ys[i]) > 0) { nx = -nx; ny = -ny; }   // назовні
    P.nx[i] = (int32_t)(nx * 4096); P.ny[i] = (int32_t)(ny * 4096);
    P.c[i] = (P.nx[i] * Q(xs[i]) + P.ny[i] * Q(ys[i])) >> 12;
  }
}

// дві найбільші відстані до площин ребер (без коренів)
static inline void polyPlanes(const Poly& P, int32_t px, int32_t py, int32_t& d1, int32_t& d2) {
  d1 = -0x7fffffff; d2 = -0x7fffffff;
  for (int i = 0; i < P.n; i++) {
    int32_t v = ((P.nx[i] * px + P.ny[i] * py) >> 12) - P.c[i];
    if (v > d1) { d2 = d1; d1 = v; } else if (v > d2) d2 = v;
  }
}
static inline int32_t cornerFix(int32_t d1, int32_t d2) {   // біля кута — відстань до вершини, а не до площини
  return (d2 > 0 && d1 < LUT_N * 16) ? len2(d1, d2) : d1;
}
static inline int32_t polyD(const Poly& P, int32_t px, int32_t py) {
  int32_t d1, d2;
  polyPlanes(P, px, py, d1, d2);
  return cornerFix(d1, d2);
}

static void polyFill(const float* xs, const float* ys, int n, uint8_t peak = 15) {
  Poly P;
  polyMake(P, xs, ys, n);
  raster(P.x0, P.y0, P.x1, P.y1, peak, [&](int32_t px, int32_t py) { return polyD(P, px, py); });
}

static void polyCut(const float* xs, const float* ys, int n) {
  Poly P;
  polyMake(P, xs, ys, n);
  rasterCut(P.x0, P.y0, P.x1, P.y1, [&](int32_t px, int32_t py) { return polyD(P, px, py); });
}

// зірка: 5 шпилів-трикутників + пʼятикутник усередині
static void starFill(float cx, float cy, float R, uint8_t peak = 15, float k = 0.45f) {
  float vx[10], vy[10];
  for (int i = 0; i < 10; i++) {
    float r = (i % 2) ? R * k : R, a = (-90 + i * 36) * (float)M_PI / 180;
    vx[i] = cx + r * cosf(a); vy[i] = cy + r * sinf(a);
  }
  static Poly parts[6];
  for (int s = 0; s < 5; s++) {
    float tx[3] = {vx[(2 * s + 9) % 10], vx[2 * s], vx[2 * s + 1]};
    float ty[3] = {vy[(2 * s + 9) % 10], vy[2 * s], vy[2 * s + 1]};
    polyMake(parts[s], tx, ty, 3);
  }
  float px5[5], py5[5];
  for (int s = 0; s < 5; s++) { px5[s] = vx[2 * s + 1]; py5[s] = vy[2 * s + 1]; }
  polyMake(parts[5], px5, py5, 5);
  raster(cx - R, cy - R, cx + R, cy + R, peak, [&](int32_t px, int32_t py) {
    int32_t b1, b2;                                       // найближча частина — точно, решта — лише площинами
    polyPlanes(parts[5], px, py, b1, b2);
    b1 -= 24; b2 -= 24;                                   // серединку трохи розширено — без швів між частинами
    for (int s = 0; s < 5; s++) {
      int32_t d1, d2;
      polyPlanes(parts[s], px, py, d1, d2);
      if (d1 < b1) { b1 = d1; b2 = d2; }
    }
    return cornerFix(b1, b2);
  });
}

// сердечко: два кола + трикутник (як _heart у faces.py)
static void heartFill(float cx, float cy, float s, uint8_t peak = 15) {
  float r = s * 0.29f;
  int32_t C1X = Q(cx - s * 0.24f), C2X = Q(cx + s * 0.24f), CY = Q(cy - s * 0.12f), R = Q(r);
  float tx[3] = {cx - s * 0.515f, cx + s * 0.515f, cx}, ty[3] = {cy - s * 0.04f, cy - s * 0.04f, cy + s * 0.5f};
  Poly P;
  polyMake(P, tx, ty, 3);
  raster(cx - s * 0.55f, cy - s * 0.45f, cx + s * 0.55f, cy + s * 0.55f, peak, [&](int32_t px, int32_t py) {
    int32_t d = imin(len2(px - C1X, py - CY), len2(px - C2X, py - CY)) - R;
    return imin(d, polyD(P, px, py));
  });
}

// кут у «обертах» (65536 = повний оберт), швидке ціле наближення atan2
static inline int32_t iatan2(int32_t y, int32_t x) {
  int32_t ax = iabs32(x), ay = iabs32(y);
  if (!ax && !ay) return 0;
  bool swap = ay > ax;
  int32_t t = swap ? (ax << 15) / ay : (ay << 15) / ax;        // Q15, 0..1 (координати малі — 32 біти досить)
  int32_t a = (t * 8192) >> 15;                                // π/4·t
  int32_t corr = ((((t * (32768 - t)) >> 15)) * (2552 + ((691 * t) >> 15))) >> 15;
  a += corr;
  if (swap) a = 16384 - a;
  if (x < 0) a = 32768 - a;
  if (y < 0) a = 65536 - a;
  return a & 0xFFFF;
}

// спіраль (очі «запаморочення»): r = 2 + 22·θ/2.4, θ — 0..2.4 оберту, обертається з часом
static void spiral(float cx, float cy, int side, uint32_t now) {
  int32_t CX = Q(cx), CY = Q(cy), HW = Q(3);
  int32_t rot = (int32_t)((now % 480) * 65536 / 480) * side;
  raster(cx - 27, cy - 27, cx + 27, cy + 27, 15, [=](int32_t px, int32_t py) {
    int32_t vx = px - CX, vy = py - CY, rho = len2(vx, vy);
    int32_t phi = (iatan2(vy, vx) + rot) & 0xFFFF;
    int32_t best = 0x7fffffff;
    for (int k = 0; k < 3; k++) {
      int32_t th = phi + k * 65536;
      if (th > 157286) break;
      int32_t rk = 32 + ((th * 2347) >> 20);              // 2 + 22·θ/2.4 оберту, у 1/16 px
      best = imin(best, iabs32(rho - rk));
    }
    return best - HW;
  });
}

// хвиляста лінія (рот «запаморочення»)
static void wave(float cx, float cy, uint32_t now, float dx, float dy) {
  float ph = 2 * (float)M_PI * (float)(now % 480) / 480.0f;
  cx += dx; cy += dy;
  static int32_t fy[53], nrm[53];                       // для кожного стовпчика: висота кривої й 1/√(1+нахил²)
  for (int i = 0; i <= 52; i++) {
    float u = i / 52.0f, a = u * 3 * (float)M_PI + ph;
    float slope = 4.5f * cosf(a) * 3 * (float)M_PI / 52;
    fy[i] = Q(cy + 4.5f * sinf(a));
    nrm[i] = (int32_t)(4096 / sqrtf(1 + slope * slope));
  }
  int32_t X0 = Q(cx - 26), X1 = Q(cx + 26), HW = Q(3);
  raster(cx - 29, cy - 8, cx + 29, cy + 8, 15, [=](int32_t px, int32_t py) {
    if (px < X0) return len2(px - X0, py - fy[0]) - HW;
    if (px > X1) return len2(px - X1, py - fy[52]) - HW;
    int i = (px - X0) / 16;
    if (i > 52) i = 52;
    return ((iabs32(py - fy[i]) * nrm[i]) >> 12) - HW;
  });
}

static void note(float x, float y, bool dbl, uint8_t peak) {
  int heads = dbl ? 2 : 1;
  for (int k = 0; k < heads; k++) {
    float ox = k * 14.0f;
    ellipseFill(x + ox - 0.5f, y, 5.5f, 4.5f, peak);
    capsule(x + ox + 4, y, x + ox + 4, y - 22, 3, peak);
  }
  if (dbl) capsule(x + 4, y - 22, x + 18, y - 26, 4, peak);
  else capsule(x + 4, y - 22, x + 11, y - 14, 3, peak);
}

static void letterZ(float x, float y, float s, uint8_t peak) {   // «z» трьома рисками
  float w = s * 0.55f, top = y - s * 0.62f;
  capsule(x, top, x + w, top, 2.4f, peak);
  capsule(x + w, top, x, y, 2.4f, peak);
  capsule(x, y, x + w, y, 2.4f, peak);
}

static void diamond(float x, float y, float r, float k, uint8_t peak) {
  float xs[4] = {x, x + r * k, x, x - r * k}, ys[4] = {y - r, y, y + r, y};
  polyFill(xs, ys, 4, peak);
}

// ---------------------------------------------------------------------------
// Вигляд облич
// ---------------------------------------------------------------------------
enum Eyes : uint8_t { E_OPEN, E_HAPPY, E_SLEEP, E_HEART, E_SHADES, E_STAR, E_SPIRAL, E_SAD, E_ANGRY, E_NONE };
enum Mouth : uint8_t { M_SMILE, M_TALK, M_RING, M_LINE, M_TINY, M_GRIN, M_SLANT, M_SMIRK, M_FROWN, M_LAUGH,
                       M_WAVE, M_GRIT, M_OOH, M_NONEM };
enum Extra : uint8_t { X_NONE, X_DOTS, X_Z, X_NOTES, X_BANG, X_TEAR, X_BLUSH, X_VEIN, X_SPARKLE, X_ORBIT, X_HUM };

struct MoodLook { const char* name; int8_t eyes; int16_t lh, rh, ey, ew; int8_t extra; int8_t mouth; };
// -1 = не змінювати. Як MOOD_LOOK / MOUTH на сторінці.
static const MoodLook MOODS[] = {
    {"happy", E_HAPPY, -1, -1, -1, -1, -1, M_GRIN},
    {"laugh", E_HAPPY, -1, -1, -1, -1, -1, M_LAUGH},
    {"love", E_HEART, -1, -1, -1, -1, -1, M_SMILE},
    {"cool", E_SHADES, -1, -1, 98, -1, -1, M_SMIRK},
    {"sad", E_SAD, 66, 66, 104, -1, X_TEAR, M_FROWN},
    {"angry", E_ANGRY, 62, 62, 102, -1, X_VEIN, M_GRIT},
    {"shy", E_HAPPY, -1, -1, -1, -1, X_BLUSH, M_TINY},
    {"star", E_STAR, -1, -1, -1, -1, X_SPARKLE, M_GRIN},
    {"dizzy", E_SPIRAL, -1, -1, -1, -1, X_ORBIT, M_WAVE},
    {"sus", -1, 26, 60, -1, -1, -1, M_LINE},
    {"wow", -1, 84, 84, 96, 50, -1, M_OOH},
    {"confused", -1, 40, 76, -1, -1, -1, M_SLANT},
};
static const MoodLook* findMood(const String& s) {
  for (auto& m : MOODS) if (s == m.name) return &m;
  return nullptr;
}

// ---------------------------------------------------------------------------
// Стан анімації
// ---------------------------------------------------------------------------
static String st = "idle", talkMood = "";
static uint8_t level = 0;
static uint32_t levelAt = 0, lastActivity = 0, danceT0 = 0, lastTick = 0;
struct Params { float lx = 80, rx = 160, ey = 100, ew = 46, lh = 72, rh = 72, mo = 0, ring = 0; } P;
struct LookS { float x = 0, y = 0, tx = 0, ty = 0; uint32_t next = 0, extAt = 0; } lk;
struct BlinkS { uint32_t next = 2500, t0 = 0; } bl;
struct LipS { float v = 0, target = 0; uint32_t next = 0; } lip;
struct QuirkS { uint8_t kind = 0; int8_t dir = 1; uint32_t until = 0, next = 9000, lastFace = 0; String face; } qk;
enum Mode : uint8_t { MD_FACE, MD_COLLAPSE, MD_COLLAPSED, MD_EXPAND };
static Mode mode = MD_FACE;
static uint32_t modeT0 = 0;

// усе, що визначає кадр (у цілих), окремо для очей, рота й додатків — що не змінилось, не перемальовуємо
struct EyeP { uint8_t eyes, leye; int16_t lx, rx, ey, ew, lh, rh, dx, dy, fx, fy, pulse; uint32_t t; };
struct MouthP { uint8_t mouth; int16_t mo, ring, slant, laugh, fx, fy; uint32_t t; };
struct ExtraP { uint8_t extra; int16_t lx, rx, fx; uint32_t t; };
struct Pose {
  uint8_t mode;
  int16_t lx, rx, ew, lh, alpha, ms;       // лише для згортання/появи
  EyeP e; MouthP m; ExtraP x;
};
static Pose last;
static bool lastValid = false;
static BoxList prevBox[3];                  // де були очі, рот, додатки на попередньому кадрі

void setState(const String& s) {
  if (s == st) return;
  st = s;
  if (s == "dance") danceT0 = millis();
  activity();
}
const String& state() { return st; }
void setTalkMood(const String& s) { talkMood = s; }
void setLevel(uint8_t v) { level = v > 100 ? 100 : v; levelAt = millis(); }
void look(int x, int y) { lk.tx = constrain(x, -12, 12); lk.ty = constrain(y, -8, 8); lk.extAt = millis(); }
void activity() { lastActivity = millis(); qk.until = 0; qk.face = ""; }
void collapse() { if (mode == MD_FACE || mode == MD_EXPAND) { mode = MD_COLLAPSE; modeT0 = millis(); } }
bool collapsed() { return mode == MD_COLLAPSED; }
static void fullDirty() {                    // наступний кадр перемалює весь буфер
  for (auto& b : prevBox) b.n = 0;
  Box all; all.add(0, Y0, W - 1, Y0 + H - 1);
  prevBox[0].add(all);
  lastValid = false;
}
void expand() {
  if (fb) memset(fb, 0, FB_BYTES);
  fullDirty();                               // там була картка
  mode = MD_EXPAND; modeT0 = millis();
}

static float stepK(float k60, float dtms) { return 1.0f - powf(1.0f - k60, dtms / 16.7f); }

// ---------------------------------------------------------------------------
// Малювання пози
// ---------------------------------------------------------------------------
static void drawEye(uint8_t kind, float cx, float cy, float w, float h, int side, uint32_t now, float pulse, uint8_t peak) {
  switch (kind) {
    case E_HAPPY: arcStroke(cx, cy + 12, w / 2, 24, 200, 340, 9, peak); return;
    case E_SLEEP: arcStroke(cx, cy - 6, w / 2 - 2, 16, 20, 160, 7, peak); return;
    case E_HEART: heartFill(cx, cy + 2, 54 * pulse, peak); return;
    case E_STAR: starFill(cx, cy, 31 * pulse, peak); return;
    case E_SPIRAL: spiral(cx, cy, side, now); return;
    case E_NONE: return;
    default: break;
  }
  h = fmaxf(h, 7);
  pill(cx, cy, w, h, peak);
  if (kind == E_SAD || kind == E_ANGRY) {
    float top = cy - h / 2 - 3, drop = h * 0.46f;
    float xin = cx - side * (w / 2 + 3), xout = cx + side * (w / 2 + 3);
    float xs[3] = {xout, xin, kind == E_ANGRY ? xin : xout}, ys[3] = {top, top, top + drop};
    polyCut(xs, ys, 3);
  }
}

static void drawShades(float lx, float rx, float cy, uint32_t now) {
  for (int i = 0; i < 2; i++) {
    float cx = i ? rx : lx;
    roundBox(cx, cy + 1, 30, 19, 12);
    int32_t CX = Q(cx), CY = Q(cy + 1), AX = Q(24 - 8), AY = Q(13 - 8), R = Q(8);
    rasterCut(cx - 24, cy - 12, cx + 24, cy + 14,
              [=](int32_t px, int32_t py) { return sdBox(px, py, CX, CY, AX, AY, R); });
    float p = (float)(now % 2000) / 2000.0f, gx = cx - 40 + 300 * p;
    if (gx > cx - 30 && gx < cx + 34) {           // відблиск пробігає скельцем
      float xs[4] = {gx, gx + 8, gx - 6, gx - 14}, ys[4] = {cy - 12, cy - 12, cy + 14, cy + 14};
      Poly G;
      polyMake(G, xs, ys, 4);
      raster(cx - 24, cy - 12, cx + 24, cy + 14, 12, [&](int32_t px, int32_t py) {
        return imax(polyD(G, px, py), sdBox(px, py, CX, CY, AX, AY, R));
      });
    }
  }
  roundBox((lx + rx) / 2, cy - 7, (rx - lx - 56) / 2, 3, 3);   // перенісся
}

static void drawMouth(uint8_t kind, float mo, float ring, float slant, float laugh, float ms, float dx, float dy, uint32_t now, uint8_t peak) {
  float cx = 120 + dx, cy = 168 + dy;
  switch (kind) {
    case M_SMILE:
      if (ms >= 0.15f) arcStroke(cx, cy - 20 * ms, 28 * ms + 3.5f * (1 - ms), 24 * ms + 3.5f * (1 - ms), 30, 150, 7, peak);
      break;
    case M_TALK: pill(cx, cy, 34 + 8 * mo, 7 + 22 * mo, peak); break;
    case M_RING: { float r = 9 + 3 * ring; ringStroke(cx, cy, r, r, 5, peak); } break;
    case M_LINE: pill(cx + 8, cy, 22, 7, peak); break;
    case M_TINY: pill(cx, cy, 14 + 2 * mo, 6, peak); break;
    case M_GRIN: halfEllipseDown(cx, cy - 8, 28, 24, peak); break;
    case M_SLANT: capsule(cx - 13, cy + 4 + 2 * slant, cx + 13, cy - 4 - 2 * slant, 7, peak); break;
    case M_SMIRK: arcStroke(cx + 8, cy - 18, 24, 20, 20, 115, 7, peak); break;
    case M_FROWN: arcStroke(cx, cy + 16, 24, 18, 212, 328, 7, peak); break;
    case M_LAUGH: {
      float ry = 24 + 10 * laugh, top = cy - 16;
      halfEllipseDown(cx, top, 31, ry, peak);
      int32_t CX = Q(cx), CY = Q(top + ry - 7), RX = Q(14), KI = (int32_t)(4096.0f * 14 / 6);
      rasterSet(cx - 14, top + ry - 13, cx + 14, top + ry - 1, 6, [=](int32_t px, int32_t py) {
        return len2(px - CX, ((py - CY) * KI) >> 12) - RX;
      });
    } break;
    case M_WAVE: wave(120, 168, now, dx, dy); break;
    case M_GRIT:
      roundBoxStroke(cx, cy, 25, 10, 9, 5, peak);
      capsule(cx - 21, cy, cx + 21, cy, 3, peak);
      for (int x : {-9, 0, 9}) capsule(cx + x, cy - 7, cx + x, cy + 7, 3, peak);
      break;
    case M_OOH: ringStroke(cx, cy, 11 + 1.5f * ring, 15 + 2.5f * ring, 6, peak); break;
    default: break;
  }
}

static void drawExtra(uint8_t kind, uint32_t t, float lx, float rx) {
  switch (kind) {
    case X_DOTS: {                    // «думаю»: три крапки по черзі
      int ph = (t / 180) % 4;
      for (int i = 0; i < 3; i++) { bool on = i < ph; circleFill(176 + i * 13, 52, on ? 3.5f : 2.5f, on ? 15 : 4); }
    } break;
    case X_Z:
      for (int i = 0; i < 3; i++) {
        float p = fmodf(t / 2000.0f + i / 3.0f, 1.0f);
        letterZ(168 + p * 26, 66 - p * 42, 13 + p * 11, (uint8_t)(15 * 0.9f * sinf(p * (float)M_PI)));
      }
      break;
    case X_NOTES:
      for (int i = 0; i < 2; i++) {
        float p = fmodf(t / 1000.0f + i * 0.5f, 1.0f), x = i ? 196 : 22;
        note(x + 6 * sinf(p * (float)M_PI * 2), 200 - 150 * p, i == 1, (uint8_t)(15 * sinf(p * (float)M_PI)));
      }
      break;
    case X_BANG:
      if ((t / 125) % 2 == 0)
        for (float x : {22.0f, 218.0f}) { pill(x, 89, 8, 46); circleFill(x, 125, 5); }
      break;
    case X_TEAR: {
      float p = fmodf(t / 1600.0f, 1.0f), x = lx - 16, y = 130 + 62 * easef(p);
      uint8_t a = (uint8_t)(15 * fminf(1, 4 * (1 - p)));
      circleFill(x, y, 6, a);
      float xs[3] = {x - 5.5f, x + 5.5f, x}, ys[3] = {y - 2, y - 2, y - 15};
      polyFill(xs, ys, 3, a);
    } break;
    case X_BLUSH: {
      uint8_t a = (uint8_t)(15 * (0.32f + 0.1f * sinf(t / 320.0f)));
      for (float cx : {lx - 8, rx + 8}) {
        ellipseFill(cx, 140, 17, 7, a);
        for (int k : {-8, 0, 8}) capsule(cx + k - 3, 144, cx + k + 3, 136, 2.5f, 10);
      }
    } break;
    case X_VEIN: {                    // 💢
      float k = 1 + 0.18f * fmaxf(0, sinf(2 * (float)M_PI * t / 500.0f)), x0 = 204, y0 = 42;
      const int Q4[4][2] = {{-1, -1}, {1, -1}, {1, 1}, {-1, 1}};
      for (auto& q : Q4) {
        float ang = atan2f(-q[1], -q[0]) * 180 / (float)M_PI;
        arcStroke(x0 + q[0] * 8 * k, y0 + q[1] * 8 * k, 7 * k, 7 * k, ang - 50, ang + 50, 4);
      }
    } break;
    case X_SPARKLE: {
      const float S[4][2] = {{30, 46}, {212, 58}, {208, 196}, {34, 186}};
      for (int i = 0; i < 4; i++) {
        float k = fmaxf(0, sinf(2 * (float)M_PI * (t / 600.0f + (i % 2) / 2.0f)));
        if (k < 0.05f) continue;
        float r = 3 + 8 * k;
        diamond(S[i][0], S[i][1], r, 0.28f, 15);
        float xs[4] = {S[i][0] - r, S[i][0], S[i][0] + r, S[i][0]}, ys[4] = {S[i][1], S[i][1] + r * 0.28f, S[i][1], S[i][1] - r * 0.28f};
        polyFill(xs, ys, 4, 15);
      }
    } break;
    case X_ORBIT:
      for (int i = 0; i < 3; i++) {
        float a = 2 * (float)M_PI * (t / 1440.0f + i / 3.0f);
        starFill(120 + 78 * cosf(a), 34 + 12 * sinf(a), 7 + 2 * sinf(a), (uint8_t)(15 * (0.6f + 0.4f * (sinf(a) + 1) / 2)));
      }
      break;
    case X_HUM: {
      float p = fmodf(t / 1400.0f, 1.0f);
      note(186 + 6 * sinf(p * 6), 140 - 90 * p, p > 0.5f, (uint8_t)(15 * sinf(p * (float)M_PI)));
    } break;
    default: break;
  }
}

static bool transitional(const Pose& s) { return s.mode == MD_COLLAPSE || s.mode == MD_EXPAND || s.mode == MD_COLLAPSED; }

// c: 0 — очі (або вся анімація згортання), 1 — рот, 2 — додатки
static void drawComp(int c, const Pose& s, uint32_t now) {
  const float k = 1.0f / 16;
  if (transitional(s)) {                     // очі зливаються в крапку / розходяться з неї
    if (c != 0 || !s.alpha) return;
    uint8_t peak = (uint8_t)s.alpha;
    float ew = s.ew * k, h = s.lh * k;
    pill(s.lx * k, 100, ew, h, peak);
    if (s.rx != s.lx) pill(s.rx * k, 100, ew, h, peak);
    drawMouth(M_SMILE, 0, 0, 0, 0, s.ms / 100.0f, 0, 0, now, peak);
    return;
  }
  if (c == 0) {
    const EyeP& e = s.e;
    float dx = e.dx * k, fx = e.fx * k, ey = e.ey * k + e.dy * k + e.fy * k;
    if (e.eyes == E_SHADES) drawShades(e.lx * k + dx + fx, e.rx * k + dx + fx, ey, now);
    else {
      drawEye(e.leye != E_NONE ? e.leye : e.eyes, e.lx * k + dx + fx, ey, e.ew * k, e.lh * k, -1, now, e.pulse / 1000.0f, 15);
      drawEye(e.eyes, e.rx * k + dx + fx, ey, e.ew * k, e.rh * k, 1, now, e.pulse / 1000.0f, 15);
    }
  } else if (c == 1) {
    const MouthP& m = s.m;
    drawMouth(m.mouth, m.mo / 1000.0f, m.ring / 1000.0f, m.slant / 1000.0f, m.laugh / 1000.0f, 1, m.fx * k, m.fy * k, now, 15);
  } else {
    drawExtra(s.x.extra, now, s.x.lx * k + s.x.fx * k, s.x.rx * k + s.x.fx * k);
  }
}

static bool compChanged(int c, const Pose& a, const Pose& b) {
  if (transitional(a) || transitional(b)) return c == 0;
  if (c == 0) return memcmp(&a.e, &b.e, sizeof(EyeP)) != 0;
  if (c == 1) return memcmp(&a.m, &b.m, sizeof(MouthP)) != 0;
  return memcmp(&a.x, &b.x, sizeof(ExtraP)) != 0;
}

// ключові кадри згортання (як COLLAPSE на сторінці): lx, rx, ew, h, blink, усмішка
struct CK { float lx, rx, ew, h, b, ms, d; };
static const CK COL[] = {{80, 160, 46, 72, 0, 1, 0}, {80, 160, 46, 72, 1, 0.5f, 0.12f},
                         {120, 120, 64, 72, 1, 0, 0.22f}, {120, 120, 16, 16, 0, 0, 0.18f}};
static const float COL_FADE = 0.16f;

static bool collapsePose(float t, Pose& p) {          // false — анімація скінчилась
  float acc = 0;
  for (int i = 1; i < 4; i++) {
    if (t <= acc + COL[i].d) {
      float u = easef(clamp01((t - acc) / COL[i].d));
      const CK &a = COL[i - 1], &b = COL[i];
      float lx = a.lx + (b.lx - a.lx) * u, rx = a.rx + (b.rx - a.rx) * u, ew = a.ew + (b.ew - a.ew) * u;
      float h = a.h + (b.h - a.h) * u, bb = a.b + (b.b - a.b) * u, ms = a.ms + (b.ms - a.ms) * u;
      p.lx = Q(lx); p.rx = Q(rx); p.ew = Q(ew); p.lh = Q(fmaxf(h * (1 - 0.92f * bb), fminf(6, ew)));
      p.ms = (int16_t)(ms * 100); p.alpha = 15;
      return true;
    }
    acc += COL[i].d;
  }
  float u = (t - acc) / COL_FADE;                    // крапка гасне
  if (u >= 1) return false;
  p.lx = p.rx = Q(120); p.ew = p.lh = Q(16); p.ms = 0; p.alpha = (int16_t)(15 * (1 - u));
  return true;
}

static void computePose(uint32_t now, float dt, Pose& p) {
  memset(&p, 0, sizeof(p));
  p.mode = mode;
  if (mode == MD_COLLAPSE || mode == MD_EXPAND) {
    float t = (now - modeT0) / 1000.0f;
    float total = COL[1].d + COL[2].d + COL[3].d + COL_FADE;
    if (!collapsePose(mode == MD_COLLAPSE ? t : total - t, p)) {   // крапка вже погасла / ще не засвітилась
      p.lx = p.rx = Q(120); p.ew = p.lh = Q(16); p.ms = 0; p.alpha = 0;
    }
    if (t >= total) {
      if (mode == MD_COLLAPSE) { mode = MD_COLLAPSED; p.mode = mode; p.alpha = 0; }
      else { mode = MD_FACE; P = Params(); }
    }
    return;
  }

  // що саме показувати: команда з ПК, «витівка» від нудьги чи автосон
  String f = st;
  uint32_t quiet = now - lastActivity;
  if (f == "idle" && quiet > 300000) f = "sleep";
  if (f == "idle" && qk.face.length() && now < qk.until) f = qk.face;

  float lx = 80, rx = 160, ey = 100, ew = 46, lh = 72, rh = 72, edy = 0;
  uint8_t eyes = E_OPEN, mouth = M_SMILE, extra = X_NONE, leye = E_NONE;
  float lvl = (now - levelAt < 400) ? level / 100.0f : 0;
  auto apply = [&](const MoodLook* m, bool withExtra) {
    if (!m) return;
    if (m->eyes >= 0) eyes = m->eyes;
    if (m->lh >= 0) lh = m->lh;
    if (m->rh >= 0) rh = m->rh;
    if (m->ey >= 0) ey = m->ey;
    if (m->ew >= 0) ew = m->ew;
    if (withExtra && m->extra >= 0) extra = m->extra;
  };
  if (f == "listen") { ew = 48; lh = rh = 78 + lvl * 8; mouth = M_RING; }
  else if (f == "think") { lx = 88; rx = 168; ey = 92; lh = rh = 50; mouth = M_LINE; extra = X_DOTS; }
  else if (f == "talk") { mouth = M_TALK; }
  else if (f == "sleep" || f == "night") { eyes = E_SLEEP; mouth = M_TINY; extra = X_Z; }
  else if (f == "wink") { uint32_t ph = now % 2000; bool w = ph > 700 && ph < 1600; leye = w ? E_HAPPY : E_NONE; mouth = w ? M_GRIN : M_SMILE; }
  else if (f == "alarm") { ew = 54; lh = rh = 56; mouth = M_TALK; extra = X_BANG; }
  else if (f == "dance") { eyes = E_HAPPY; mouth = M_GRIN; extra = X_NOTES; }
  else if (const MoodLook* m = findMood(f)) { apply(m, true); mouth = m->mouth; }
  if (f == "happy") edy = -1.5f + sinf(now / 120.0f) * 1.5f;
  if (f == "laugh") edy = -3 * fabsf(sinf((float)M_PI * now / 400.0f));
  if (f == "talk" && talkMood.length()) {
    const MoodLook* m = findMood(talkMood);
    bool ex = talkMood == "sad" || talkMood == "angry" || talkMood == "shy" || talkMood == "star";
    apply(m, ex);
  }
  // дрібні витівки, коли нудьгує
  bool quirkOn = st == "idle" && !qk.face.length() && now < qk.until;
  if (quirkOn) {
    switch (qk.kind) {
      case 1: extra = X_HUM; mouth = M_TINY; break;                                   // наспівує
      case 2: eyes = E_SLEEP; mouth = M_OOH; break;                                   // позіхає
      case 3: lk.tx = qk.dir * 11; lk.ty = -2; break;                                 // роззирається
      case 4: lh = 26; rh = 60; mouth = M_LINE; break;                                // мружиться
      case 5: eyes = E_HAPPY; mouth = M_GRIN; break;                                  // усміхається
    }
  }
  if (st == "idle" && now >= qk.next && quiet > 6000 && now >= qk.until) {
    if (now - qk.lastFace > 150000 && quiet > 20000 && random(2)) {
      static const char* QF[] = {"wink", "happy", "sus", "shy", "star", "wow"};
      qk.face = QF[random(6)]; qk.until = now + 2600; qk.lastFace = now;
    } else {
      qk.face = "";
      uint8_t pool[7] = {3, 3, 1, 5, 4, 2, 2};
      qk.kind = pool[random(quiet > 90000 ? 7 : 5)];
      qk.dir = random(2) ? 1 : -1;
      qk.until = now + (qk.kind == 1 ? 2800 : qk.kind == 2 ? 1600 : qk.kind == 3 ? 1300 : 1500);
    }
    qk.next = now + 12000 + random(22000);
  }
  if (st != "idle") qk.next = max(qk.next, now + 6000);

  // погляд
  bool ext = now - lk.extAt < 2500;
  if (f == "shy" && !ext) { lk.tx = -5; lk.ty = 5; }
  else if (f == "sus" && !ext) { lk.tx = sinf(now / 900.0f) >= 0 ? 9 : -9; lk.ty = 0; }
  else if (!ext && !quirkOn && now > lk.next) {
    bool idle = f == "idle", talk = f == "talk";
    lk.tx = (idle || talk) ? (frand() * 2 - 1) * (idle ? 8 : 4) : 0;
    lk.ty = idle ? (frand() * 2 - 1) * 3 : 0;
    lk.next = now + (talk ? 900 : 1500) + random(2500);
  }
  float kl = stepK(0.2f, dt);
  lk.x += (lk.tx - lk.x) * kl;
  lk.y += (lk.ty - lk.y) * kl;
  float lookX = lk.x + (f == "angry" ? 1.2f * sinf(2 * (float)M_PI * now / 250.0f) : 0);

  // кліпання
  float bk = 1;
  if ((eyes == E_OPEN || eyes == E_SAD || eyes == E_ANGRY) && f != "think") {
    if (now > bl.next) { bl.t0 = now; bl.next = now + 2200 + random(3800) - (random(100) < 15 ? 1800 : 0); }
    float pb = (now - bl.t0) / 120.0f;
    if (pb >= 0 && pb < 1) bk = fmaxf(0.08f, fabsf(cosf(pb * (float)M_PI)));
  }

  // рот під час промови: справжня гучність із ПК, інакше — «псевдомовлення»
  if (f == "talk" && now - levelAt < 300) {
    float t = lvl;
    lip.v += (t - lip.v) * (t > lip.v ? 0.55f : 0.22f);
  } else {
    if (f != "talk") lip.target = 0;
    else if (now > lip.next) { lip.target = random(100) < 16 ? 0.04f : 0.22f + frand() * 0.78f; lip.next = now + 65 + random(95); }
    lip.v += (lip.target - lip.v) * 0.38f;
  }
  float mo = (f == "alarm") ? 0.7f + 0.3f * sinf(now / 1000.0f * 8 * (float)M_PI) : lip.v;
  float ringT = fminf(1.6f, lvl * 3 + (sinf(now / 200.0f) + 1) * 0.25f);
  P.ring += (ringT - P.ring) * stepK(0.4f, dt);
  if (f == "wow") P.ring = (sinf(2 * (float)M_PI * now / 700.0f) + 1) / 2;

  // плавний перехід до цілей
  P.lx += (lx - P.lx) * stepK(0.32f, dt);
  P.rx += (rx - P.rx) * stepK(0.32f, dt);
  P.ey += (ey + edy - P.ey) * stepK(0.38f, dt);
  P.ew += (ew - P.ew) * stepK(0.32f, dt);
  P.lh += (lh - P.lh) * stepK(0.35f, dt);
  P.rh += (rh - P.rh) * stepK(0.35f, dt);

  // танець у такт 120 уд/хв: підскок на кожну долю, погойдування за дві
  float fxv = 0, fyv = 0;
  if (f == "dance") {
    float beatT = (now - danceT0) / 500.0f, pp = fmodf(beatT, 1.0f);
    fyv = -10 * powf(sinf((float)M_PI * pp), 2);
    fxv = 10 * sinf((float)M_PI * beatT);
  }

  p.alpha = 15; p.ms = 100;
  EyeP& e = p.e;
  e.eyes = eyes; e.leye = leye;
  e.lx = Q(P.lx); e.rx = Q(P.rx); e.ey = Q(P.ey); e.ew = Q(P.ew);
  e.lh = Q(P.lh * bk); e.rh = Q(P.rh * bk);
  e.dx = Q(lookX); e.dy = Q(lk.y); e.fx = Q(fxv); e.fy = Q(fyv);
  e.pulse = (int16_t)(1000 * (eyes == E_HEART ? 1 + 0.12f * powf(fmaxf(0, sinf(now / 1000.0f * 4 * (float)M_PI)), 2)
                               : 1));   // зірки без пульсу — їх малюємо раз, мерехтять лише іскорки
  e.t = (eyes == E_SPIRAL || eyes == E_SHADES) ? now / 20 : 0;
  MouthP& m = p.m;
  m.mouth = mouth;
  m.mo = (int16_t)(mo * 1000); m.ring = (int16_t)(P.ring * 1000);
  m.slant = (int16_t)((sinf(now / 220.0f) + 1) / 2 * 1000) * (mouth == M_SLANT);
  m.laugh = (int16_t)(1000 * fabsf(sinf((float)M_PI * now / 400.0f))) * (mouth == M_LAUGH);
  m.fx = e.fx; m.fy = e.fy;
  m.t = mouth == M_WAVE ? now / 20 : 0;
  ExtraP& x = p.x;
  x.extra = extra;
  x.lx = extra == X_TEAR || extra == X_BLUSH ? e.lx : 0;
  x.rx = extra == X_BLUSH ? e.rx : 0;
  x.fx = extra == X_TEAR || extra == X_BLUSH ? e.fx : 0;
  x.t = extra != X_NONE ? now / 20 : 0;
}

// ---------------------------------------------------------------------------
// прямокутник буфера → RGB565 → екран
static void pushRect(const Box& b) {
  if (b.empty()) return;
  T->setSwapBytes(true);
  T->startWrite();
  T->setAddrWindow(b.x0, b.y0, b.x1 - b.x0 + 1, b.y1 - b.y0 + 1);
  for (int y = b.y0; y <= b.y1; y++) {
    const uint8_t* row = fb + (y - Y0) * (W / 2);
    int n = 0;
    for (int x = b.x0; x <= b.x1; x++) {
      uint8_t v = row[x >> 1];
      line[n++] = PAL[(x & 1) ? (v & 15) : (v >> 4)];
    }
    T->pushPixels(line, n);
    if ((y & 15) == 0) yield();
  }
  T->endWrite();
  T->setSwapBytes(false);
}

static void clearRect(const Box& b) {      // x0 парний, x1 непарний — цілі байти
  for (int y = b.y0; y <= b.y1; y++) memset(fb + (y - Y0) * (W / 2) + (b.x0 >> 1), 0, (b.x1 - b.x0 + 1) >> 1);
}

bool begin(TFT_eSPI* tft) {
  T = tft;
  if (!fb) fb = (uint8_t*)malloc(FB_BYTES);
  if (!fb) return false;
  memset(fb, 0, FB_BYTES);
  for (int i = 0; i < 16; i++) {
    uint8_t v = (uint8_t)(i * 255 / 15);
    PAL[i] = ((v & 0xF8) << 8) | ((v & 0xFC) << 3) | (v >> 3);
  }
  for (int i = 0; i < LUT_N; i++) {
    float d = (i - LUT_OFS) / 16.0f;
    float cov = clamp01(0.5f - d);
    float glow = d > 0 ? 0.38f * 0.5f * erfcf(d / (4.0f * 1.41421356f)) : 0.19f;   // як GaussianBlur(4)·0.38
    LUT[i] = (uint8_t)lroundf(15 * fmaxf(cov, glow));
    COV[i] = (uint8_t)lroundf(15 * cov);
  }
  fullDirty();
  lastActivity = millis();
  return true;
}

void end() {
  if (fb) { free(fb); fb = nullptr; }
}
bool ready() { return fb != nullptr; }

bool tick(uint32_t now) {
  if (!fb) return false;
  if (mode == MD_COLLAPSED && lastValid && last.mode == MD_COLLAPSED) return false;
  float dt = lastTick ? (float)(now - lastTick) : 16.7f;
  if (dt > 100) dt = 100;
  lastTick = now;
  Pose p;
  computePose(now, dt, p);
  bool changed[3];
  bool any = false;
  for (int c = 0; c < 3; c++) {
    changed[c] = !lastValid || compChanged(c, p, last);
    any |= changed[c];
  }
  if (!any) return false;
  uint32_t t0 = micros();
  // де будуть змінені частини тепер
  BoxList nb[3];
  for (int c = 0; c < 3; c++) {
    if (!changed[c]) { nb[c] = prevBox[c]; continue; }
    measuring = true; measured.n = 0;
    drawComp(c, p, now);
    measuring = false;
    nb[c] = measured;
  }
  // перехід «обличчя ↔ крапка» малюється як одна частина — старі межі рота й додатків теж чистимо
  if (transitional(p) || (lastValid && transitional(last)) || !lastValid)
    for (int c = 1; c < 3; c++) changed[c] = true;
  BoxList dirty;
  for (int c = 0; c < 3; c++) if (changed[c]) { dirty.add(prevBox[c]); dirty.add(nb[c]); }
  uint32_t tp = 0;
  for (int i = 0; i < dirty.n; i++) {
    Box d = dirty.b[i];
    d.x0 &= ~1; d.x1 |= 1;
    if (d.x1 > W - 1) d.x1 = W - 1;
    clearRect(d);
    clipR = d;
    for (int c = 0; c < 3; c++) drawComp(c, p, now);   // усе, що потрапляє в прямокутник, — з обрізанням
    uint32_t tp0 = micros();
    pushRect(d);
    tp += micros() - tp0;
  }
  for (int c = 0; c < 3; c++) prevBox[c] = nb[c];
  last = p; lastValid = true;
  uint32_t t1 = micros() - tp;
  tDraw = t1 - t0; tPush = tp; nFrames++;
  return true;
}

const uint8_t* buffer() { return fb; }
size_t bufferSize() { return FB_BYTES; }
uint32_t drawUs() { return tDraw; }
uint32_t pushUs() { return tPush; }
uint32_t frames() { return nFrames; }

}  // namespace face
