/* menu.c - the start menu for the native PC ports: TFU2 PC and Lightsaber Duels PC.
   A plain Windows program, laid out like the Battlefront III PC launcher by xbenjames (no code from it):
   a side bar with Play, Settings, Controls and Releases, a big LAUNCH button, and a controller hint bar.
   In a release this IS the exe you download (TFU2PC.exe, LightsaberDuelsPC.exe): make_release.py appends the
   builder (launcher.py packed with PyInstaller) to it. It puts that in the update folder as <prefix>_launcher.exe
   and runs it with --play when you press LAUNCH. "<exe> --play" (the game uses it when it learned code) launches
   without showing the window and comes back when the game is closed; "<exe> --build" only builds. It writes the game's settings files.
   Nothing goes to the internet: "Releases" only opens the project's GitHub page in your own browser.
   Build (make_release.py does it):
     zig cc -target x86_64-windows-gnu -O2 -municode -Wl,--subsystem,windows [-DGAME_TFU2] menu.c
            -lgdi32 -luser32 -lshell32 -ladvapi32 -o <prefix>.exe
   Your own pictures, if you like: menu_cover.png/.jpg (side bar) and menu_background.png/.jpg (behind the page),
   next to this program. None come with it: the port carries no game art. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windowsx.h>

#ifdef GAME_TFU2
#define G_NAME L"Star Wars The Force Unleashed II"
#define G_LOGO1 L"THE FORCE"
#define G_LOGO2 L"UNLEASHED II"
#define G_SHORT L"TFU2 PC"
#define G_TITLE L"TFU2 PC"
#define G_BUILDER L"TFU2PC_launcher.exe"
#define G_NATIVE L"TFU2Native.exe"
#define G_UPDATE L"TFU2PC_update"
#define G_CLASS L"TFU2Menu"
#define G_RELEASES L"https://github.com/philippberk3l-ops/tfu2-wii-pc-port/releases"
#define HAS_CONTROLS 0
#define RIM 230, 140, 80                  /* the planet's rim light */
#else
#define G_NAME L"Star Wars The Clone Wars: Lightsaber Duels"
#define G_LOGO1 L"LIGHTSABER"
#define G_LOGO2 L"DUELS"
#define G_SHORT L"LIGHTSABER DUELS PC"
#define G_TITLE L"Lightsaber Duels PC"
#define G_BUILDER L"LightsaberDuelsPC_launcher.exe"
#define G_NATIVE L"LightsaberDuelsNative.exe"
#define G_UPDATE L"LightsaberDuelsPC_update"
#define G_CLASS L"LightsaberDuelsMenu"
#define G_RELEASES L"https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases"
#define HAS_CONTROLS 1
#define RIM 120, 175, 235
#endif

#define W0 1040
#define H0 680
#define SIDE 240                          /* the width of the side bar */
#define MX 282                            /* where the page starts */

static wchar_t dir[1024];                 /* the folder this program is in (the launcher is here too) */
static wchar_t base[1100];                /* the game folder (sys\main.dol): here, or DATA beside it */
static HWND wnd;
static int dpi = 96;
static HANDLE game;                       /* the started launcher, while it runs */
static DWORD game_code;                   /* how it ended */
static int hover = -1;
static int page;                          /* 0 play, 1 settings, 2 controls */
static int tab;                           /* controls: 0 moves, 1 strikes, 2 saber lock, 3 menus */
static int focus = -1, pad_mode;          /* the button a controller or the arrow keys are on */

static int gpu_sel;                       /* 0 processor, 1 Intel chip, 2 other card (set by hand) */
static int gpu_crashed;                   /* the game switched the card off after a bad run */
static int full_sel, shape_sel, unlock_sel, log_sel = 1, bots_sel = 1;
static wchar_t last_when[64], last_why[200], cpu_name[128], built_when[64], version[32];
static int has_avx2, built, update_waiting;

enum { B_NPLAY, B_NSET, B_NCTL, B_NREL, B_MIN, B_CLOSE,
       B_PLAY, B_LOG, B_FULLCHK, B_UNLCHK, B_REPORT, B_FOLDER,
       B_GPU0, B_GPU1, B_WIN, B_FULL, B_SH0, B_SH1, B_SH2, B_UN1, B_UN0, B_BOT0, B_BOT1, B_BOT2, B_BOT3,
       B_TAB0, B_TAB1, B_TAB2, B_TAB3, B_RESET, B_N };
#define LSD 1
#define TFU 2
/* left, top, width, height at 96 dpi; the page each one is on (-1: all); only for one game (0: both) */
static const struct { int x, y, w, h, page, only; } box[B_N] = {
    {22, 166, 196, 40, -1, 0}, {22, 214, 196, 40, -1, 0}, {22, 262, 196, 40, -1, LSD},
#if HAS_CONTROLS
    {22, 310, 196, 40, -1, 0},
#else
    {22, 262, 196, 40, -1, 0},
#endif
    {W0 - 92, 6, 42, 32, -1, 0}, {W0 - 48, 6, 42, 32, -1, 0},
    {MX, 150, 340, 62, 0, 0}, {MX, 232, 104, 24, 0, 0}, {MX + 120, 232, 118, 24, 0, 0}, {MX + 254, 232, 200, 24, 0, LSD},
    {MX, 276, 156, 36, 0, 0}, {MX + 168, 276, 156, 36, 0, 0},
    {MX, 154, 214, 40, 1, 0}, {MX + 226, 154, 214, 40, 1, 0},
    {MX, 240, 214, 40, 1, 0}, {MX + 226, 240, 214, 40, 1, 0},
    {MX, 326, 138, 40, 1, 0}, {MX + 150, 326, 138, 40, 1, 0}, {MX + 300, 326, 138, 40, 1, 0},
    {MX, 412, 214, 40, 1, LSD}, {MX + 226, 412, 214, 40, 1, LSD},
    {MX, 412, 100, 40, 1, TFU}, {MX + 112, 412, 100, 40, 1, TFU}, {MX + 224, 412, 100, 40, 1, TFU}, {MX + 336, 412, 100, 40, 1, TFU},
    {MX, 100, 160, 34, 2, LSD}, {MX + 168, 100, 160, 34, 2, LSD}, {MX + 336, 100, 160, 34, 2, LSD}, {MX + 504, 100, 160, 34, 2, LSD},
    {MX, 510, 210, 34, 2, LSD},
};
#ifdef GAME_TFU2
#define THIS_GAME TFU
#else
#define THIS_GAME LSD
#endif
static int shown(int i) { return (box[i].page < 0 || box[i].page == page) && (!box[i].only || box[i].only == THIS_GAME); }

static int S(int v) { return MulDiv(v, dpi, 96); }

static void in_dir(wchar_t *out, size_t n, const wchar_t *name) { _snwprintf(out, n, L"%ls\\%ls", base, name); out[n - 1] = 0; }
static void in_own(wchar_t *out, size_t n, const wchar_t *name) { _snwprintf(out, n, L"%ls\\%ls", dir, name); out[n - 1] = 0; }

static int read_text(const wchar_t *name, char *buf, size_t n)
{
    wchar_t p[1200];
    in_dir(p, 1200, name);
    FILE *f = _wfopen(p, L"rb");
    buf[0] = 0;
    if (!f) return 0;
    size_t got = fread(buf, 1, n - 1, f);
    buf[got] = 0;
    fclose(f);
    return 1;
}

static int write_text(const wchar_t *name, const char *text)
{
    wchar_t p[1200];
    in_dir(p, 1200, name);
    FILE *f = _wfopen(p, L"w");
    if (!f) { MessageBoxW(wnd, L"Couldn't save the setting. Is the folder write-protected?", G_TITLE, MB_ICONWARNING); return 0; }
    fputs(text, f);
    fclose(f);
    return 1;
}

/* ---- your own controls (Lightsaber Duels): native_controls.txt, lines "action key key2 button button2" ----
   Keys are Windows key numbers; buttons 1..16 are the bits of XInput's button word, 17 LT, 18 RT, 0 nothing.
   The defaults here are the game's (dol2c.py, bind_default). */
enum { C_UP, C_DOWN, C_LEFT, C_RIGHT, C_OK, C_BACK, C_ONE, C_TWO, C_PLUS, C_MINUS, C_HOME,
       C_STRIKE, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST, C_BLOCK, C_FSTRIKE, C_PUSH, C_GRAB, C_FORCE, C_DODGE,
       C_Q_UP, C_Q_DOWN, C_Q_LEFT, C_Q_RIGHT, C_Q_SHAKE, C_N };
enum { P_LT = 17, P_RT, P_N };
static const struct { const char *id; BYTE def[4]; } acts[C_N] = {
    {"move_up", {'W', 0, 0, 0}}, {"move_down", {'S', 0, 0, 0}}, {"move_left", {'A', 0, 0, 0}}, {"move_right", {'D', 0, 0, 0}},
    {"ok", {0x0D, 0x20, 13, 0}}, {"back", {0x1B, 0x08, 14, 0}}, {"one", {'1', 0, 15, 0}}, {"two", {'4', 0, 16, 0}},
    {"plus", {0xBB, 0x6B, 5, 0}}, {"minus", {0xBD, 0x6D, 6, 0}}, {"home", {'H', 0, 11, 0}},
    {"strike", {0, 0, 15, 0}}, {"swing_left", {'X', 0, 0, 0}}, {"swing_right", {'C', 0, 0, 0}}, {"swing_up", {'T', 0, 0, 0}},
    {"swing_down", {'G', 0, 0, 0}}, {"thrust", {'R', 0, 8, 0}}, {"block", {'Z', 0, P_LT, 0}}, {"force_strike", {'F', 0, 16, 0}},
    {"force_push", {'2', 'Q', 14, 0}}, {"grab", {'3', 'E', P_RT, 0}}, {"force_hold", {0x11, 0, 10, 0}}, {"dodge", {0, 0, 9, 0}},
    {"qte_up", {'W', 0x26, 16, 0}}, {"qte_down", {'S', 0x28, 13, 0}}, {"qte_left", {'A', 0x25, 15, 0}}, {"qte_right", {'D', 0x27, 14, 0}},
    {"qte_shake", {0x20, 0, P_RT, 0}}};
typedef struct { int act; const wchar_t *label; } Row;
static const Row rows[4][12] = {
    {{C_UP, L"Move forward"}, {C_DOWN, L"Move back"}, {C_LEFT, L"Move left"}, {C_RIGHT, L"Move right"}, {C_OK, L"Dodge (and OK in menus)"},
     {C_DODGE, L"Dodge (fights only)"}, {C_BLOCK, L"Block"}, {C_FSTRIKE, L"Force strike"}, {C_PUSH, L"Force push"}, {C_GRAB, L"Grab and throw"}, {C_FORCE, L"Hold the Force"}, {-1, NULL}},
    {{C_STRIKE, L"Strike"}, {C_SW_L, L"Swing left"}, {C_SW_R, L"Swing right"}, {C_SW_U, L"Swing up"}, {C_SW_D, L"Swing down"}, {C_THRUST, L"Thrust / stab"}, {-1, NULL}},
    {{C_Q_UP, L"Lock: up"}, {C_Q_DOWN, L"Lock: down"}, {C_Q_LEFT, L"Lock: left"}, {C_Q_RIGHT, L"Lock: right"}, {C_Q_SHAKE, L"Lock: shake / Force"}, {C_THRUST, L"Lock: stab"}, {-1, NULL}},
    {{C_OK, L"OK / confirm"}, {C_BACK, L"Back"}, {C_PLUS, L"Pause  (+)"}, {C_MINUS, L"Minus  (-)"}, {C_ONE, L"Button 1"}, {C_TWO, L"Button 2"}, {C_HOME, L"Home"}, {-1, NULL}},
};
static BYTE cur[C_N][4];
static int cap_act = -1, cap_col;         /* the box that waits for a press */
static int cell_hover = -1;               /* row * 4 + column */
static const int cell_x[4] = {MX + 180, MX + 290, MX + 400, MX + 514}, cell_w[4] = {104, 104, 108, 108};
#define ROW_Y 168
#define ROW_H 30

static void load_controls(void)
{
    static char b[4000];
    for (int a = 0; a < C_N; a++) memcpy(cur[a], acts[a].def, 4);
    if (!HAS_CONTROLS || !read_text(L"native_controls.txt", b, sizeof b)) return;
    if (strstr(b, "block ") && !strstr(b, "dodge ")) cur[C_DODGE][2] = 0;   /* saved before there was a dodge button: LB may be block there */
    for (char *l = b; l && *l; l = strchr(l, '\n') ? strchr(l, '\n') + 1 : NULL) {
        char id[32];
        unsigned v[4];
        if (sscanf(l, "%31s %u %u %u %u", id, &v[0], &v[1], &v[2], &v[3]) != 5 || v[0] > 255 || v[1] > 255 || v[2] >= P_N || v[3] >= P_N) continue;
        for (int a = 0; a < C_N; a++)
            if (!strcmp(id, acts[a].id)) for (int i = 0; i < 4; i++) cur[a][i] = (BYTE)v[i];
    }
}

static void save_controls(void)
{
    static char b[2000];
    int n = 0;
    for (int a = 0; a < C_N; a++) n += snprintf(b + n, sizeof b - n, "%s %u %u %u %u\n", acts[a].id, cur[a][0], cur[a][1], cur[a][2], cur[a][3]);
    write_text(L"native_controls.txt", b);
}

static const wchar_t *key_word(int vk, wchar_t *o)
{
    static const struct { int vk; const wchar_t *n; } sp[] = {{0x20, L"Space"}, {0x0D, L"Enter"}, {0x1B, L"Esc"}, {0x08, L"Backspace"}, {0x10, L"Shift"},
        {0x11, L"Ctrl"}, {0x12, L"Alt"}, {0x09, L"Tab"}, {0x25, L"Left arrow"}, {0x26, L"Up arrow"}, {0x27, L"Right arrow"}, {0x28, L"Down arrow"},
        {0x6B, L"Num +"}, {0x6D, L"Num -"}, {0x04, L"Middle mouse"}, {0x05, L"Mouse 4"}, {0x06, L"Mouse 5"}, {0xBB, L"+"}, {0xBD, L"-"}, {0xBC, L","}, {0xBE, L"."}};
    for (size_t i = 0; i < sizeof sp / sizeof *sp; i++) if (sp[i].vk == vk) return sp[i].n;
    if (!vk) return L"";
    if (vk >= 0x60 && vk <= 0x69) { _snwprintf(o, 15, L"Num %d", vk - 0x60); return o; }
    UINT c = MapVirtualKeyW((UINT)vk, 2);                  /* the letter printed on your keyboard */
    if ((c & 0xFFFF) > 32) { o[0] = (wchar_t)(c & 0xFFFF); o[1] = 0; CharUpperW(o); return o; }
    _snwprintf(o, 15, L"Key %d", vk);
    return o;
}

static const wchar_t *pad_word(int p)
{
    static const wchar_t *const n[P_N] = {L"", L"D-pad up", L"D-pad down", L"D-pad left", L"D-pad right", L"Start", L"Back", L"Left stick", L"Right stick",
                                          L"LB", L"RB", L"Guide", L"Touchpad", L"A", L"B", L"X", L"Y", L"LT", L"RT"};
    return p > 0 && p < P_N ? n[p] : L"";
}

/* ---- controllers (XInput): the menu itself, and waiting for a button on the Controls page ---- */
typedef struct { WORD buttons; BYTE lt, rt; SHORT lx, ly, rx, ry; } XPad;
typedef struct { DWORD packet; XPad pad; } XState;
static DWORD (WINAPI *xget)(DWORD, XState *);

static void load_xinput(void)
{
    if (xget) return;
    HMODULE m = LoadLibraryW(L"xinput1_4.dll");
    if (!m) m = LoadLibraryW(L"xinput9_1_0.dll");
    if (m) *(void **)&xget = (void *)GetProcAddress(m, "XInputGetState");
}

static DWORD pad_bits(int i)              /* bit p-1: code p is held */
{
    XState st = {0};
    if (!xget || xget((DWORD)i, &st) != 0) return 0;
    return st.pad.buttons | (st.pad.lt > 60 ? 1u << (P_LT - 1) : 0) | (st.pad.rt > 100 ? 1u << (P_RT - 1) : 0);
}

static DWORD cap_base[4];
static void cap_begin(int act, int col)
{
    load_xinput();
    cap_act = act; cap_col = col;
    for (int i = 0; i < 4; i++) cap_base[i] = pad_bits(i);
}

static void cap_end(void) { cap_act = -1; InvalidateRect(wnd, NULL, FALSE); }

static void cap_set(int v)
{
    if (cap_act < 0) return;
    cur[cap_act][cap_col] = (BYTE)v;
    save_controls();
    cap_end();
}

static int cap_poll(void)                 /* 1: a button was taken */
{
    if (cap_act < 0 || cap_col < 2) return 0;
    for (int i = 0; i < 4; i++) {
        const DWORD now = pad_bits(i), fresh = now & ~cap_base[i];
        cap_base[i] &= now;
        for (int p = 1; p < P_N; p++)
            if (fresh >> (p - 1) & 1) { cap_set(p); return 1; }
    }
    return 0;
}

/* the box under the mouse on the Controls page: row * 4 + column, or -1 */
static int cell_at(int x, int y)
{
    if (page != 2) return -1;
    for (int r = 0; r < 11 && rows[tab][r].act >= 0; r++)
        for (int c = 0; c < 4; c++)
            if (x >= S(cell_x[c]) && x < S(cell_x[c] + cell_w[c]) && y >= S(ROW_Y + r * ROW_H) && y < S(ROW_Y + r * ROW_H + 26)) return r * 4 + c;
    return -1;
}

/* ---- the settings files: the same words the game itself writes ---- */
static void write_gpu(const char *word)
{
    char t[600];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: it says whether your graphics card draws the game.\noff = the processor draws.\nintel = the Intel graphics chip draws, in twice the size each way. The NVIDIA or AMD card is not used.\non = the NVIDIA or AMD card draws, in four times the size: only for a PC whose graphics driver is stable.\n", word, G_TITLE);
    write_text(L"native_gpu.txt", t);
}

static void write_unlock(int on)
{
    char t[300];
    snprintf(t, sizeof t, "%s\n\nThe first word switches it: on = everything is unlocked for testing, off = your save from before comes back.\n", on ? "on" : "off");
    write_text(L"native_unlock.txt", t);
}

static void write_bots(int n)             /* the first line only: the character: line and the rest stay */
{
    static char b[4096], t[4200];
    const char *rest = "\ncharacter: random\n";
    if (read_text(L"native_bots.txt", b, sizeof b) && b[0]) { char *nl = strchr(b, '\n'); rest = nl ? nl : "\n"; }
    snprintf(t, sizeof t, "%d%s", n, rest);
    write_text(L"native_bots.txt", t);
}

static void save_menu(void)
{
    char t[100];
    snprintf(t, sizeof t, "full=%d\nshape=%d\nlog=%d\n", full_sel, shape_sel, log_sel);
    write_text(L"native_menu.txt", t);
}

static void load_settings(void)
{
    char b[600];
    read_text(L"native_gpu.txt", b, sizeof b);
    gpu_sel = !strncmp(b, "intel", 5) ? 1 : !strncmp(b, "on", 2) ? 2 : 0;
    gpu_crashed = !strncmp(b, "off (", 5);
    unlock_sel = read_text(L"native_unlock.txt", b, sizeof b) ? !(b[0] && (b[0] | 32) == 'o' && (b[1] | 32) == 'f') : 1;
    bots_sel = read_text(L"native_bots.txt", b, sizeof b) && b[0] >= '0' && b[0] <= '3' ? b[0] - '0' : 1;
    if (read_text(L"native_menu.txt", b, sizeof b)) {
        const char *p = strstr(b, "full=");
        if (p) full_sel = p[5] == '1';
        p = strstr(b, "shape=");
        if (p && p[6] >= '0' && p[6] <= '2') shape_sel = p[6] - '0';
        p = strstr(b, "log=");
        if (p) log_sel = p[4] == '1';
    }
}

static void file_time_text(const FILETIME *ft, wchar_t *out, size_t n)
{
    FILETIME local;
    SYSTEMTIME st;
    FileTimeToLocalFileTime(ft, &local);
    FileTimeToSystemTime(&local, &st);
    _snwprintf(out, n - 1, L"%02d.%02d.%04d %02d:%02d", st.wDay, st.wMonth, st.wYear, st.wHour, st.wMinute);
    out[n - 1] = 0;
}

static void load_report(void)
{
    static char b[4096];
    wchar_t p[1200];
    WIN32_FILE_ATTRIBUTE_DATA a;
    last_when[0] = last_why[0] = 0;
    in_dir(p, 1200, L"native_report.txt");
    if (!GetFileAttributesExW(p, GetFileExInfoStandard, &a) || !read_text(L"native_report.txt", b, sizeof b)) return;
    file_time_text(&a.ftLastWriteTime, last_when, 64);
    char *w = strstr(b, "Why: ");
    if (!w) return;
    w += 5;
    w[strcspn(w, "\r\n")] = 0;
    MultiByteToWideChar(CP_ACP, 0, w, -1, last_why, 199);
    last_why[199] = 0;
}

/* Is there a newer translator than the last build? And which version is it? */
static void load_build(void)
{
    wchar_t p[1200];
    char v[40];
    WIN32_FILE_ATTRIBUTE_DATA exe, up;
    in_dir(p, 1200, G_NATIVE);
    built = GetFileAttributesExW(p, GetFileExInfoStandard, &exe) != 0;
    built_when[0] = 0;
    if (built) file_time_text(&exe.ftLastWriteTime, built_when, 64);
    in_dir(p, 1200, G_UPDATE L"\\dol2c.py");
    update_waiting = GetFileAttributesExW(p, GetFileExInfoStandard, &up) && (!built || CompareFileTime(&up.ftLastWriteTime, &exe.ftLastWriteTime) > 0);
    version[0] = 0;
    if (read_text(G_UPDATE L"\\VERSION.txt", v, sizeof v)) {
        v[strcspn(v, "\r\n ")] = 0;
        MultiByteToWideChar(CP_ACP, 0, v, -1, version, 31);
        version[31] = 0;
    }
}

/* ---- pictures (GDI+, from Windows itself) ---- */
static void *cover, *backdrop;            /* your own pictures, NULL: none */
static int gp_ok;
static int (WINAPI *gp_load)(const wchar_t *, void **);
static int (WINAPI *gp_from)(HDC, void **);
static int (WINAPI *gp_mode)(void *, int);
static int (WINAPI *gp_smooth)(void *, int);
static int (WINAPI *gp_draw)(void *, void *, int, int, int, int);
static int (WINAPI *gp_drawr)(void *, void *, int, int, int, int, int, int, int, int, int, void *, void *, void *);
static int (WINAPI *gp_end)(void *);
static int (WINAPI *gp_width)(void *, UINT *);
static int (WINAPI *gp_height)(void *, UINT *);
static int (WINAPI *gp_free)(void *);
static int (WINAPI *gp_solid)(DWORD, void **);
static int (WINAPI *gp_line)(const POINT *, const POINT *, DWORD, DWORD, int, void **);
static int (WINAPI *gp_brush_free)(void *);
static int (WINAPI *gp_rect)(void *, void *, int, int, int, int);
static int (WINAPI *gp_ellipse)(void *, void *, int, int, int, int);
static int (WINAPI *gp_pen)(DWORD, float, int, void **);
static int (WINAPI *gp_pen_free)(void *);
static int (WINAPI *gp_ring)(void *, void *, int, int, int, int);

static void start_gdiplus(void)
{
    HMODULE m = LoadLibraryW(L"gdiplus.dll");
    if (!m) return;
#define GP(var, name) *(void **)&var = (void *)GetProcAddress(m, name)
    int (WINAPI *startup)(ULONG_PTR *, const void *, void *);
    struct { UINT32 version; void *callback; BOOL no_thread, no_codecs; } in = {1, NULL, FALSE, FALSE};
    ULONG_PTR token;
    GP(startup, "GdiplusStartup");
    GP(gp_load, "GdipLoadImageFromFile"); GP(gp_from, "GdipCreateFromHDC"); GP(gp_mode, "GdipSetInterpolationMode");
    GP(gp_smooth, "GdipSetSmoothingMode"); GP(gp_draw, "GdipDrawImageRectI"); GP(gp_drawr, "GdipDrawImageRectRectI");
    GP(gp_end, "GdipDeleteGraphics"); GP(gp_width, "GdipGetImageWidth"); GP(gp_height, "GdipGetImageHeight");
    GP(gp_free, "GdipDisposeImage"); GP(gp_solid, "GdipCreateSolidFill"); GP(gp_line, "GdipCreateLineBrushI");
    GP(gp_brush_free, "GdipDeleteBrush"); GP(gp_rect, "GdipFillRectangleI"); GP(gp_ellipse, "GdipFillEllipseI");
    GP(gp_pen, "GdipCreatePen1"); GP(gp_pen_free, "GdipDeletePen"); GP(gp_ring, "GdipDrawEllipseI");
#undef GP
    gp_ok = startup && gp_load && gp_from && gp_mode && gp_smooth && gp_draw && gp_drawr && gp_end && gp_width && gp_height && gp_free &&
            gp_solid && gp_line && gp_brush_free && gp_rect && gp_ellipse && gp_pen && gp_pen_free && gp_ring && !startup(&token, &in, NULL);
}

static void *load_picture(const wchar_t *png, const wchar_t *jpg)    /* both there: the one saved last */
{
    const wchar_t *names[2] = {png, jpg}, *pick = NULL;
    FILETIME newest = {0, 0};
    wchar_t path[1200];
    void *img = NULL;
    if (!gp_ok) return NULL;
    for (int i = 0; i < 2; i++) {
        WIN32_FILE_ATTRIBUTE_DATA a;
        in_own(path, 1200, names[i]);
        if (GetFileAttributesExW(path, GetFileExInfoStandard, &a) && (!pick || CompareFileTime(&a.ftLastWriteTime, &newest) > 0)) { pick = names[i]; newest = a.ftLastWriteTime; }
    }
    if (!pick) return NULL;
    in_own(path, 1200, pick);
    return gp_load(path, &img) ? NULL : img;
}

/* the picture fills the box; what sticks out is cut off (at the bottom only, if top) */
static void draw_filled(void *g, void *img, int x, int y, int w, int h, int top)
{
    UINT iw = 0, ih = 0;
    if (gp_width(img, &iw) || gp_height(img, &ih) || !iw || !ih) return;
    int sw = (int)iw, sh = MulDiv(sw, h, w);
    if (sh > (int)ih) { sh = (int)ih; sw = MulDiv(sh, w, h); }
    gp_mode(g, 7);                                        /* 7: high quality */
    gp_drawr(g, img, x, y, w, h, ((int)iw - sw) / 2, top ? 0 : ((int)ih - sh) / 2, sw, sh, 2, NULL, NULL, NULL);
}

static void gfill(void *g, DWORD argb, int x, int y, int w, int h, int round)
{
    void *b = NULL;
    if (gp_solid(argb, &b)) return;
    if (round) gp_ellipse(g, b, x, y, w, h); else gp_rect(g, b, x, y, w, h);
    gp_brush_free(b);
}

static void gring(void *g, DWORD argb, float width, int x, int y, int w, int h)
{
    void *p = NULL;
    if (gp_pen(argb, width, 2, &p)) return;
    gp_ring(g, p, x, y, w, h);
    gp_pen_free(p);
}

#define ARGB(a, r, g, b) ((DWORD)(a) << 24 | (DWORD)(r) << 16 | (DWORD)(g) << 8 | (DWORD)(b))
#define ARGB_(a, r, g, b) ARGB(a, r, g, b)
#define ARGBX(a, c) ARGB_(a, c)            /* a colour given as one macro (RIM) */

/* The page's backdrop, drawn once: your own picture, or deep space with a planet. */
static HBITMAP back_bm;
static void make_backdrop(HDC like)
{
    const int w = S(W0 - SIDE), h = S(H0);
    if (back_bm) DeleteObject(back_bm);
    back_bm = CreateCompatibleBitmap(like, w, h);
    HDC dc = CreateCompatibleDC(like);
    HGDIOBJ old = SelectObject(dc, back_bm);
    RECT r = {0, 0, w, h};
    HBRUSH bb = CreateSolidBrush(RGB(9, 12, 20));
    FillRect(dc, &r, bb);
    DeleteObject(bb);
    void *g = NULL;
    if (gp_ok && !gp_from(dc, &g)) {
        gp_smooth(g, 4);                                  /* 4: smooth edges */
        if (backdrop) {
            draw_filled(g, backdrop, 0, 0, w, h, 0);
            gfill(g, ARGB(120, 6, 8, 14), 0, 0, w, h, 0);
        } else {
            void *lb = NULL;
            POINT a = {0, 0}, z = {0, h};
            if (!gp_line(&a, &z, ARGB(255, 14, 20, 34), ARGB(255, 5, 7, 12), 0, &lb)) { gp_rect(g, lb, 0, 0, w, h); gp_brush_free(lb); }
            unsigned s = 12345;                           /* the same sky every time */
#define RND(n) ((s = s * 1103515245u + 12345u) >> 8) % (unsigned)(n)
            for (int i = 0; i < 46; i++) {                /* faint gas clouds, top right */
                const int cx = w / 2 + (int)RND(w / 2 + 200) - 100, cy = (int)RND(h * 2 / 3) - 60, rr = S(90 + (int)RND(220));
                gfill(g, i & 1 ? ARGB(7, 40, 110, 140) : ARGB(6, 90, 50, 130), cx - rr, cy - rr, 2 * rr, 2 * rr, 1);
            }
            for (int i = 0; i < 260; i++) {               /* stars */
                const int x = (int)RND(w), y = (int)RND(h), big = RND(9) == 0 ? 2 : 1, al = 50 + (int)RND(190);
                gfill(g, ARGB(al, 220, 230, 255), x, y, S(big), S(big), 1);
            }
#undef RND
            const int pr = S(520), px = S(150) - pr, py = S(330) - pr / 3;   /* the planet, low on the left */
            for (int i = 14; i >= 1; i--) gring(g, ARGBX(5 + (14 - i), RIM), (float)S(4 * i), px, py, 2 * pr, 2 * pr);   /* glow */
            gfill(g, ARGB(255, 13, 17, 26), px, py, 2 * pr, 2 * pr, 1);
            for (int i = 0; i < 10; i++)                  /* light from the top right */
                gfill(g, ARGB(9, 120, 140, 170), px + S(40 + 14 * i), py - S(10 - 6 * i), 2 * pr - S(40 + 14 * i), 2 * pr - S(40 + 14 * i), 1);
            gfill(g, ARGB(255, 13, 17, 26), px - S(60), py + S(70), 2 * pr, 2 * pr, 1);   /* the night side */
            gring(g, ARGBX(150, RIM), (float)S(2), px, py, 2 * pr, 2 * pr);
        }
        void *lb = NULL;                                  /* darker on the left, where the words are */
        POINT a = {-2, 0}, z = {w * 3 / 4 + 2, 0};      /* (a little wider: no seam where it ends) */
        if (!gp_line(&a, &z, ARGB(150, 6, 8, 14), ARGB(0, 6, 8, 14), 0, &lb)) { gp_rect(g, lb, 0, 0, w * 3 / 4, h); gp_brush_free(lb); }
        gp_end(g);
    }
    SelectObject(dc, old);
    DeleteDC(dc);
}

static void load_cpu(void)
{
    HKEY k;
    DWORD n = sizeof cpu_name - sizeof *cpu_name, type = 0;
    wcscpy(cpu_name, L"unknown");
    if (!RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0", 0, KEY_READ, &k)) {
        wchar_t b[128] = {0};
        if (!RegQueryValueExW(k, L"ProcessorNameString", NULL, &type, (BYTE *)b, &n) && type == REG_SZ && b[0]) wcscpy(cpu_name, b);
        RegCloseKey(k);
    }
    has_avx2 = IsProcessorFeaturePresent(40) != 0;          /* 40: AVX2 */
}

static void reload(void) { load_settings(); load_controls(); load_report(); load_build(); InvalidateRect(wnd, NULL, FALSE); }

static int game_running(void)
{
    if (game && WaitForSingleObject(game, 0) != WAIT_TIMEOUT) {
        if (!GetExitCodeProcess(game, &game_code)) game_code = 0;
        CloseHandle(game);
        game = NULL;
    }
    return game != NULL;
}

/* What rides at the end of this exe, last first: [zig.zip][size]["NATIVEZG"][builder][size]["NATIVELA"].
   Each block ends in its 8-byte size and an 8-byte name. */
static int block_at(FILE *f, long long end, const char *magic, long long *start, unsigned long long *size)
{
    char m[8] = {0};
    if (end < 16 || _fseeki64(f, end - 16, SEEK_SET) || fread(size, 8, 1, f) != 1 || fread(m, 1, 8, f) != 8 || memcmp(m, magic, 8) ||
        !*size || (long long)*size > end - 16) return 0;
    *start = end - 16 - (long long)*size;
    return 1;
}

/* copies a block into a file, through name.new, so a half-written file never counts */
static void block_out(FILE *f, long long start, unsigned long long size, const wchar_t *p)
{
    wchar_t q[1200];
    static char buf[1 << 16];
    _snwprintf(q, 1200, L"%ls.new", p); q[1199] = 0;
    FILE *o = _wfopen(q, L"wb");
    if (!o) return;
    int ok = !_fseeki64(f, start, SEEK_SET);
    for (unsigned long long left = size; ok && left; ) {
        const size_t n = left < sizeof buf ? (size_t)left : sizeof buf;
        ok = fread(buf, 1, n, f) == n && fwrite(buf, 1, n, o) == n;
        left -= n;
    }
    fclose(o);
    if (!ok || !MoveFileExW(q, p, MOVEFILE_REPLACE_EXISTING)) DeleteFileW(q);   /* (in use: next time) */
}

/* The builder goes into the update folder, and again whenever this exe carries a different one.
   Zig goes there as zig.zip until it is unpacked (the builder does that: update\zig). */
static void unpack_builder(void)
{
    wchar_t me[1100], p[1200];
    if (!GetModuleFileNameW(NULL, me, 1100)) return;
    FILE *f = _wfopen(me, L"rb");
    if (!f) return;
    long long bs, zs, end;
    unsigned long long bn, zn;
    if (_fseeki64(f, 0, SEEK_END) || (end = _ftelli64(f)) <= 0 || !block_at(f, end, "NATIVELA", &bs, &bn) || bn > (1ull << 30)) { fclose(f); return; }
    in_dir(p, 1200, G_UPDATE);
    CreateDirectoryW(p, NULL);
    in_dir(p, 1200, G_UPDATE L"\\" G_BUILDER);
    int same = 0;
    FILE *o = _wfopen(p, L"rb");
    if (o) {                                              /* the same one already there: nothing to do */
        char *a = malloc((size_t)bn), *c = malloc((size_t)bn + 1);
        same = a && c && !_fseeki64(f, bs, SEEK_SET) && fread(a, 1, (size_t)bn, f) == bn && fread(c, 1, (size_t)bn + 1, o) == bn && !memcmp(a, c, (size_t)bn);
        free(a); free(c);
        fclose(o);
    }
    if (!same) block_out(f, bs, bn, p);
    if (block_at(f, bs, "NATIVEZG", &zs, &zn)) {
        wchar_t z[1200];
        in_dir(z, 1200, G_UPDATE L"\\zig\\zig.exe");
        in_dir(p, 1200, G_UPDATE L"\\zig.zip");
        WIN32_FILE_ATTRIBUTE_DATA a;
        const int have_zip = GetFileAttributesExW(p, GetFileExInfoStandard, &a) && ((unsigned long long)a.nFileSizeHigh << 32 | a.nFileSizeLow) == zn;
        if (GetFileAttributesW(z) == INVALID_FILE_ATTRIBUTES && !have_zip) block_out(f, zs, zn, p);
    }
    fclose(f);
}

static void start(void)
{
    if (game_running()) return;
    wchar_t exe[1200], cmd[1400], num[4];
    unpack_builder();
    in_dir(exe, 1200, G_UPDATE L"\\" G_BUILDER);
    if (GetFileAttributesW(exe) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(wnd, L"The builder (" G_UPDATE L"\\" G_BUILDER L") is missing. Download the exe again from the Releases page.", G_TITLE, MB_ICONWARNING);
        return;
    }
    /* the game reads these two when it starts */
    SetEnvironmentVariableW(L"LSD_FULL", full_sel ? L"1" : NULL);
    _snwprintf(num, 4, L"%d", shape_sel);
    SetEnvironmentVariableW(L"LSD_SHAPE", num);
    _snwprintf(cmd, 1400, L"\"%ls\" --play", exe);
    cmd[1399] = 0;
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi = {0};
    si.cb = sizeof si;
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, log_sel ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW, NULL, base, &si, &pi)) {
        MessageBoxW(wnd, L"Windows couldn't start " G_BUILDER L".", G_TITLE, MB_ICONWARNING);
        return;
    }
    CloseHandle(pi.hThread);
    game = pi.hProcess;
    game_code = 0;
}

/* For other launchers and front ends: runs the builder without the window, waits until it is done, and gives its exit
   code. --build only builds (its text goes to whoever started this exe); --play builds, plays, and comes back when the
   game is closed. If this exe is stopped, the builder and the game stop with it. */
static int run_and_wait(const wchar_t *what)
{
    wchar_t exe[1200], cmd[1400], num[4];
    in_dir(exe, 1200, G_UPDATE L"\\" G_BUILDER);
    SetEnvironmentVariableW(L"LSD_FULL", full_sel ? L"1" : NULL);
    _snwprintf(num, 4, L"%d", shape_sel);
    SetEnvironmentVariableW(L"LSD_SHAPE", num);
    _snwprintf(cmd, 1400, L"\"%ls\" %ls", exe, what);
    cmd[1399] = 0;
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi = {0};
    si.cb = sizeof si;
    DWORD flags = log_sel ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW, code = 1;
    if (!wcscmp(what, L"--build")) {
        si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
        si.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
        si.hStdError = GetStdHandle(STD_ERROR_HANDLE);
        const int piped = si.hStdOutput && si.hStdOutput != INVALID_HANDLE_VALUE && GetFileType(si.hStdOutput) != FILE_TYPE_UNKNOWN;
        flags = CREATE_NO_WINDOW;
        if (piped) {
            si.dwFlags = STARTF_USESTDHANDLES;
            SetHandleInformation(si.hStdOutput, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
            if (si.hStdError && si.hStdError != INVALID_HANDLE_VALUE) SetHandleInformation(si.hStdError, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
            if (si.hStdInput && si.hStdInput != INVALID_HANDLE_VALUE) SetHandleInformation(si.hStdInput, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
        } else if (AttachConsole(ATTACH_PARENT_PROCESS)) flags = 0;       /* started in a command window: write there */
    }
    HANDLE job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION lim = {0};
    lim.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (job) SetInformationJobObject(job, JobObjectExtendedLimitInformation, &lim, sizeof lim);
    if (!CreateProcessW(exe, cmd, NULL, NULL, (si.dwFlags & STARTF_USESTDHANDLES) != 0, flags | CREATE_SUSPENDED, NULL, base, &si, &pi)) return 1;
    if (job) AssignProcessToJobObject(job, pi.hProcess);
    ResumeThread(pi.hThread);
    WaitForSingleObject(pi.hProcess, INFINITE);
    if (!GetExitCodeProcess(pi.hProcess, &code)) code = 1;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return (int)code;
}

static int pages(void) { return HAS_CONTROLS ? 3 : 2; }
static void go_page(int p) { page = p; cap_end(); reload(); if (focus >= 0 && !shown(focus)) focus = -1; }

static void click(int b)
{
    wchar_t p[1200];
    switch (b) {
    case B_PLAY: start(); break;
    case B_REPORT:
        in_dir(p, 1200, L"native_report.txt");
        if ((INT_PTR)ShellExecuteW(wnd, L"open", p, NULL, base, SW_SHOWNORMAL) <= 32)
            MessageBoxW(wnd, L"There is no report yet. Play once first.", G_TITLE, MB_ICONINFORMATION);
        break;
    case B_FOLDER: ShellExecuteW(wnd, L"open", base, NULL, NULL, SW_SHOWNORMAL); break;
    case B_NPLAY: go_page(0); break;
    case B_NSET: go_page(1); break;
    case B_NCTL: go_page(2); break;
    case B_NREL: ShellExecuteW(wnd, L"open", G_RELEASES, NULL, NULL, SW_SHOWNORMAL); break;   /* in your own browser */
    case B_MIN: ShowWindow(wnd, SW_MINIMIZE); break;
    case B_CLOSE: DestroyWindow(wnd); return;
    case B_TAB0: case B_TAB1: case B_TAB2: case B_TAB3: tab = b - B_TAB0; cap_end(); break;
    case B_RESET:
        if (MessageBoxW(wnd, L"Put all keys and controller buttons back to how they came?", G_TITLE, MB_YESNO | MB_ICONQUESTION) == IDYES) {
            wchar_t q[1200];
            in_dir(q, 1200, L"native_controls.txt");
            DeleteFileW(q);
            load_controls();
        }
        break;
    case B_LOG: log_sel = !log_sel; save_menu(); break;
    case B_FULLCHK: full_sel = !full_sel; save_menu(); break;
    case B_UNLCHK: unlock_sel = !unlock_sel; write_unlock(unlock_sel); break;
    case B_GPU0: gpu_sel = 0; gpu_crashed = 0; write_gpu("off"); break;
    case B_GPU1: gpu_sel = 1; gpu_crashed = 0; write_gpu("intel"); break;
    case B_WIN: full_sel = 0; save_menu(); break;
    case B_FULL: full_sel = 1; save_menu(); break;
    case B_SH0: case B_SH1: case B_SH2: shape_sel = b - B_SH0; save_menu(); break;
    case B_UN1: unlock_sel = 1; write_unlock(1); break;
    case B_UN0: unlock_sel = 0; write_unlock(0); break;
    case B_BOT0: case B_BOT1: case B_BOT2: case B_BOT3: bots_sel = b - B_BOT0; write_bots(bots_sel); break;
    }
    InvalidateRect(wnd, NULL, FALSE);
}

static int hit(int x, int y)
{
    for (int i = 0; i < B_N; i++)
        if (shown(i) && x >= S(box[i].x) && x < S(box[i].x + box[i].w) && y >= S(box[i].y) && y < S(box[i].y + box[i].h)) return i;
    return -1;
}

/* A controller or the arrow keys: go to the nearest button that way. */
static void move_focus(int dx, int dy)
{
    pad_mode = 1;
    if (focus < 0 || !shown(focus)) { focus = page == 0 ? B_PLAY : page == 1 ? B_GPU0 : B_TAB0; InvalidateRect(wnd, NULL, FALSE); return; }
    const int fx = box[focus].x + box[focus].w / 2, fy = box[focus].y + box[focus].h / 2;
    int best = -1, best_d = 1 << 30;
    for (int i = 0; i < B_N; i++) {
        if (i == focus || !shown(i) || i == B_MIN || i == B_CLOSE) continue;
        const int ix = box[i].x + box[i].w / 2, iy = box[i].y + box[i].h / 2;
        const int along = dx ? (ix - fx) * dx : (iy - fy) * dy, side = dx ? abs(iy - fy) : abs(ix - fx);
        if (along <= 4) continue;
        const int d = along + 3 * side;
        if (d < best_d) { best_d = d; best = i; }
    }
    if (best >= 0) focus = best;
    InvalidateRect(wnd, NULL, FALSE);
}

static void press_focus(void)
{
    pad_mode = 1;
    if (focus >= 0 && shown(focus)) click(focus);
    else if (page == 0) click(B_PLAY);
    else move_focus(0, 1);
}

/* ---- drawing ---- */
#define TEAL RGB(46, 132, 160)
#define TEAL_LIGHT RGB(120, 200, 226)
#define TEAL_DARK RGB(22, 62, 80)
#define TXT RGB(226, 232, 240)
#define DIM RGB(128, 140, 158)
#define MID RGB(184, 194, 210)

static HFONT font(int px, int weight, const wchar_t *face)
{
    return CreateFontW(-S(px), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, face ? face : L"Segoe UI");
}

static void text_f(HDC dc, int x, int y, int w, int h, const wchar_t *s, int px, int weight, const wchar_t *face, COLORREF c, UINT flags)
{
    HFONT f = font(px, weight, face), old = SelectObject(dc, f);
    RECT r = {S(x), S(y), S(x + w), S(y + h)};
    SetTextColor(dc, c);
    DrawTextW(dc, s, -1, &r, flags | DT_NOPREFIX);
    SelectObject(dc, old);
    DeleteObject(f);
}
#define text(dc, x, y, w, h, s, px, weight, c, flags) text_f(dc, x, y, w, h, s, px, weight, NULL, c, flags)

static int text_width(HDC dc, const wchar_t *s, int px, int weight)
{
    HFONT f = font(px, weight, NULL), old = SelectObject(dc, f);
    SIZE z = {0, 0};
    GetTextExtentPoint32W(dc, s, (int)wcslen(s), &z);
    SelectObject(dc, old);
    DeleteObject(f);
    return MulDiv(z.cx, 96, dpi);
}

static void panel(HDC dc, int x, int y, int w, int h, int r, COLORREF fill, COLORREF edge)
{
    HBRUSH b = fill == (COLORREF)-1 ? (HBRUSH)GetStockObject(NULL_BRUSH) : CreateSolidBrush(fill);
    HPEN p = CreatePen(PS_SOLID, S(1) > 0 ? S(1) : 1, edge);
    HGDIOBJ ob = SelectObject(dc, b), op = SelectObject(dc, p);
    RoundRect(dc, S(x), S(y), S(x + w), S(y + h), S(r), S(r));
    SelectObject(dc, ob);
    SelectObject(dc, op);
    if (fill != (COLORREF)-1) DeleteObject(b);
    DeleteObject(p);
}

static void fill(HDC dc, int x, int y, int w, int h, COLORREF c)
{
    RECT r = {S(x), S(y), S(x + w), S(y + h)};
    HBRUSH b = CreateSolidBrush(c);
    FillRect(dc, &r, b);
    DeleteObject(b);
}

static void line(HDC dc, int x0, int y0, int x1, int y1, int width, COLORREF c)
{
    LOGBRUSH lb = {BS_SOLID, c, 0};
    HPEN p = ExtCreatePen(PS_GEOMETRIC | PS_SOLID | PS_ENDCAP_ROUND, S(width), &lb, 0, NULL);
    HGDIOBJ op = SelectObject(dc, p);
    MoveToEx(dc, S(x0), S(y0), NULL);
    LineTo(dc, S(x1), S(y1));
    SelectObject(dc, op);
    DeleteObject(p);
}

/* a glowing blade: wide and dim first, narrow and bright last */
static void blade(HDC dc, int x0, int y0, int x1, int y1, int r, int g, int b)
{
    line(dc, x0, y0, x1, y1, 16, RGB(14 + r / 8, 17 + g / 8, 26 + b / 8));
    line(dc, x0, y0, x1, y1, 10, RGB(r / 2, g / 2, b / 2));
    line(dc, x0, y0, x1, y1, 6, RGB(r, g, b));
    line(dc, x0, y0, x1, y1, 2, RGB(240, 248, 255));
}

static void focus_ring(HDC dc, int b)
{
    if (pad_mode && focus == b) panel(dc, box[b].x - 4, box[b].y - 4, box[b].w + 8, box[b].h + 8, 12, (COLORREF)-1, RGB(240, 250, 255));
}

/* a framed button, like the side bar's */
static void button(HDC dc, int b, const wchar_t *label, int on, int px)
{
    const int over = hover == b;
    panel(dc, box[b].x, box[b].y, box[b].w, box[b].h, 6, on ? TEAL_DARK : over ? RGB(34, 44, 58) : RGB(20, 27, 37), on || over ? TEAL_LIGHT : RGB(58, 72, 90));
    text(dc, box[b].x, box[b].y, box[b].w, box[b].h, label, px, on ? 600 : 400, on ? RGB(255, 255, 255) : MID, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    focus_ring(dc, b);
}

static void checkbox(HDC dc, int b, const wchar_t *label, int on)
{
    const int x = box[b].x, y = box[b].y + (box[b].h - 14) / 2;
    panel(dc, x, y, 14, 14, 3, on ? TEAL : RGB(14, 18, 26), hover == b || on ? TEAL_LIGHT : RGB(120, 132, 150));
    if (on) { line(dc, x + 3, y + 7, x + 6, y + 10, 2, RGB(255, 255, 255)); line(dc, x + 6, y + 10, x + 11, y + 4, 2, RGB(255, 255, 255)); }
    text(dc, x + 20, box[b].y, box[b].w - 20, box[b].h, label, 13, 400, hover == b ? RGB(255, 255, 255) : TXT, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    focus_ring(dc, b);
}

#define ONE(x, y, s, px, weight, colour) text(dc, x, y, W0 - (x) - 30, (px) + 12, s, px, weight, colour, DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

static void page_play(HDC dc)
{
    wchar_t s[1400];
    const int running = game_running();
    text_f(dc, MX, 50, W0 - MX - 40, 56, G_NAME, 34, 300, L"Segoe UI Light", RGB(240, 244, 250), DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS);
    _snwprintf(s, 1399, L"Installed in %ls", base); s[1399] = 0;
    ONE(MX, 106, s, 15, 400, MID);
    /* the LAUNCH button */
    const int b = B_PLAY, over = hover == b;
    panel(dc, box[b].x, box[b].y, box[b].w, box[b].h, 6, running ? RGB(30, 38, 48) : over ? RGB(52, 150, 180) : RGB(36, 112, 140),
          running ? RGB(80, 92, 108) : RGB(130, 210, 232));
    if (!running) {                                       /* the play triangle */
        POINT t[3] = {{S(box[b].x + 104), S(box[b].y + 22)}, {S(box[b].x + 104), S(box[b].y + 40)}, {S(box[b].x + 118), S(box[b].y + 31)}};
        HBRUSH wb = CreateSolidBrush(RGB(255, 255, 255));
        HGDIOBJ ob = SelectObject(dc, wb), op = SelectObject(dc, GetStockObject(NULL_PEN));
        Polygon(dc, t, 3);
        SelectObject(dc, ob); SelectObject(dc, op);
        DeleteObject(wb);
    }
    text(dc, box[b].x + (running ? 0 : 136), box[b].y, box[b].w - (running ? 0 : 136), box[b].h, running ? L"RUNNING" : L"LAUNCH", 24, 600,
         RGB(255, 255, 255), (running ? DT_CENTER : DT_LEFT) | DT_VCENTER | DT_SINGLELINE);
    focus_ring(dc, b);
    checkbox(dc, B_LOG, L"Show log", log_sel);
    checkbox(dc, B_FULLCHK, L"Full screen", full_sel);
    if (HAS_CONTROLS) checkbox(dc, B_UNLCHK, L"Everything unlocked", unlock_sel);
    button(dc, B_REPORT, L"Open report", 0, 14);
    button(dc, B_FOLDER, L"Open folder", 0, 14);
    _snwprintf(s, 1399, L"Processor: %ls%ls", cpu_name, has_avx2 ? L"" : L"   (no AVX2: the game may run slowly)"); s[1399] = 0;
    ONE(MX, 346, s, 13, 400, DIM);
    _snwprintf(s, 1399, L"Last build: %ls", built ? built_when : L"none yet"); s[1399] = 0;
    ONE(MX, 368, s, 13, 400, DIM);
    if (gpu_crashed) _snwprintf(s, 1399, L"The last run stopped while the graphics chip was drawing. The processor draws now.");
    else if (last_when[0]) _snwprintf(s, 1399, L"Last run %ls: %ls", last_when, last_why[0] ? last_why : L"see the report");
    else _snwprintf(s, 1399, L"No run yet.");
    s[1399] = 0;
    ONE(MX, 390, s, 13, 400, DIM);
    if (running && !log_sel) ONE(MX, 420, L"Building or playing. Tick Show log next time to watch the build.", 13, 400, MID);
    else if (!built || update_waiting) ONE(MX, 420, !built ? L"The first launch builds the game from your disc: a few minutes." : L"A newer version is waiting: it is built at the next launch.", 13, 400, MID);
}

static void page_settings(HDC dc)
{
    text_f(dc, MX, 50, 600, 56, L"Settings", 34, 300, L"Segoe UI Light", RGB(240, 244, 250), DT_LEFT | DT_SINGLELINE);
    ONE(MX, 100, L"Used at the next start.", 13, 400, DIM);
    ONE(MX, 130, gpu_sel == 2 ? L"Drawn by: graphics card (set by hand in native_gpu.txt)" : L"Drawn by", 14, 600, MID);
    button(dc, B_GPU0, L"Processor", gpu_sel == 0, 15);
    button(dc, B_GPU1, L"Intel graphics", gpu_sel == 1, 15);
    ONE(MX, 216, L"Screen", 14, 600, MID);
    button(dc, B_WIN, L"Window", !full_sel, 15);
    button(dc, B_FULL, L"Full screen", full_sel, 15);
    ONE(MX, 302, L"Picture shape", 14, 600, MID);
    button(dc, B_SH0, L"As the game", shape_sel == 0, 15);
    button(dc, B_SH1, L"4:3", shape_sel == 1, 15);
    button(dc, B_SH2, L"16:9", shape_sel == 2, 15);
    if (HAS_CONTROLS) {
        ONE(MX, 388, L"Everything unlocked  (off = your own save)", 14, 600, MID);
        button(dc, B_UN1, L"On", unlock_sel, 15);
        button(dc, B_UN0, L"Off", !unlock_sel, 15);
    } else {
        ONE(MX, 388, L"Duel bots in multiplayer  (experimental: the PC plays Wii Remotes 2 to 4)", 14, 600, MID);
        static const wchar_t *n[4] = {L"None", L"1", L"2", L"3"};
        for (int i = 0; i < 4; i++) button(dc, B_BOT0 + i, n[i], bots_sel == i, 15);
    }
}

static void page_controls(HDC dc)
{
    static const wchar_t *tabs[4] = {L"Move and defend", L"Strikes", L"Saber lock (QTE)", L"Menus"};
    static const wchar_t *col[4] = {L"KEY", L"KEY 2", L"CONTROLLER", L"CONTROLLER 2"};
    text_f(dc, MX, 40, 600, 50, L"Controls", 30, 300, L"Segoe UI Light", RGB(240, 244, 250), DT_LEFT | DT_SINGLELINE);
    for (int i = 0; i < 4; i++) button(dc, B_TAB0 + i, tabs[i], tab == i, 14);
    for (int c = 0; c < 4; c++) text(dc, cell_x[c], 146, cell_w[c], 18, col[c], 11, 700, TEAL_LIGHT, DT_CENTER | DT_SINGLELINE);
    int r = 0;
    for (; r < 11 && rows[tab][r].act >= 0; r++) {
        const int a = rows[tab][r].act, y = ROW_Y + r * ROW_H;
        if (r & 1) fill(dc, MX - 6, y - 2, cell_x[3] + cell_w[3] - MX + 12, ROW_H, RGB(16, 22, 32));
        text(dc, MX + 4, y, 172, 26, rows[tab][r].label, 14, 400, MID, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        for (int c = 0; c < 4; c++) {
            const int wait = cap_act == a && cap_col == c, over = cell_hover == r * 4 + c;
            wchar_t tmp[16];
            const wchar_t *word = wait ? (c < 2 ? L"press a key" : L"press a button") : c < 2 ? key_word(cur[a][c], tmp) : pad_word(cur[a][c]);
            panel(dc, cell_x[c], y, cell_w[c], 26, 6, wait ? RGB(236, 242, 248) : over ? RGB(34, 48, 64) : RGB(20, 27, 37), wait || over ? TEAL_LIGHT : RGB(52, 64, 82));
            text(dc, cell_x[c], y, cell_w[c], 26, word[0] ? word : L"\x2013", wait ? 12 : 13, word[0] ? 600 : 400,
                 wait ? RGB(16, 50, 70) : word[0] ? TXT : RGB(90, 100, 120), DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        }
    }
    if (tab == 1) ONE(MX, ROW_Y + r * ROW_H + 8, L"The right stick always strikes the way you push it; the left mouse button strikes too.", 13, 400, DIM);
    if (tab == 2) ONE(MX, ROW_Y + r * ROW_H + 8, L"During a saber lock the game shows these keys or buttons itself. D-pad and both sticks work too.", 13, 400, DIM);
    button(dc, B_RESET, L"Reset all to defaults", 0, 14);
    const int pad_wait = cap_act >= 0 && cap_col >= 2;
    ONE(MX + 226, 508, pad_wait ? L"PlayStation pad: turn the mouse wheel to pick the button." : L"Click a box, then press. Right-click empties it.", 13, 400, MID);
    ONE(MX + 226, 528, cap_act >= 0 ? L"Esc: cancel    Del: empty" : tab == 0 ? L"The left stick always moves. In the game, F1 shows all keys and buttons." : L"In the game: F1 all keys, F7 picture shape, F9 sharpness, F11 full screen.", 13, 400, DIM);
}

/* the controller hints at the bottom: A Select  B Back  LB RB Page  START Launch */
static void hint_round(HDC dc, int x, int y, const wchar_t *l, COLORREF c)
{
    HBRUSH b = CreateSolidBrush(c);
    HGDIOBJ ob = SelectObject(dc, b), op = SelectObject(dc, GetStockObject(NULL_PEN));
    Ellipse(dc, S(x), S(y), S(x + 20), S(y + 20));
    SelectObject(dc, ob); SelectObject(dc, op);
    DeleteObject(b);
    text(dc, x, y, 20, 20, l, 12, 700, RGB(255, 255, 255), DT_CENTER | DT_VCENTER | DT_SINGLELINE);
}

static int hint_pill(HDC dc, int x, int y, const wchar_t *l)
{
    const int w = text_width(dc, l, 11, 700) + 14;
    panel(dc, x, y, w, 20, 6, RGB(70, 84, 104), RGB(70, 84, 104));
    text(dc, x, y, w, 20, l, 11, 700, RGB(235, 240, 248), DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    return w;
}

static int hint_word(HDC dc, int x, int y, const wchar_t *l)
{
    const int w = text_width(dc, l, 14, 400);
    text(dc, x, y - 2, w + 4, 24, l, 14, 400, TXT, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    return w;
}

static void hints(HDC dc)
{
    int x = MX;
    const int y = H0 - 44;
    hint_round(dc, x, y, L"A", RGB(84, 170, 70)); x += 26; x += hint_word(dc, x, y, L"Select") + 22;
    hint_round(dc, x, y, L"B", RGB(214, 60, 60)); x += 26; x += hint_word(dc, x, y, L"Back") + 22;
    x += hint_pill(dc, x, y, L"LB RB") + 6; x += hint_word(dc, x, y, L"Page") + 22;
    x += hint_pill(dc, x, y, L"START") + 6; hint_word(dc, x, y, L"Launch");
}

static void paint(HDC dc)
{
    static const wchar_t *nav[4] = {L"Play", L"Settings", L"Controls", L"Releases  \x2197"};
    wchar_t s[200];
    if (!back_bm) make_backdrop(dc);
    HDC bd = CreateCompatibleDC(dc);                      /* the page's backdrop */
    HGDIOBJ old = SelectObject(bd, back_bm);
    BitBlt(dc, S(SIDE), 0, S(W0 - SIDE), S(H0), bd, 0, 0, SRCCOPY);
    SelectObject(bd, old);
    DeleteDC(bd);
    SetBkMode(dc, TRANSPARENT);

    /* the side bar */
    fill(dc, 0, 0, SIDE, H0, RGB(15, 20, 28));
    fill(dc, SIDE - 1, 0, 1, H0, RGB(34, 44, 58));
    text_f(dc, 20, 24, SIDE - 40, 40, G_LOGO1, 28, 800, L"Segoe UI Black", RGB(236, 240, 246), DT_CENTER | DT_SINGLELINE);
    text_f(dc, 20, 58, SIDE - 40, 40, G_LOGO2, 28, 800, L"Segoe UI Black", RGB(236, 240, 246), DT_CENTER | DT_SINGLELINE);
#ifdef GAME_TFU2
    blade(dc, 44, 108, SIDE - 44, 108, 255, 60, 50);
#else
    blade(dc, 44, 108, SIDE / 2 - 6, 108, 40, 150, 255);
    blade(dc, SIDE / 2 + 6, 108, SIDE - 44, 108, 255, 60, 60);
#endif
    text(dc, 0, 124, SIDE, 26, G_SHORT, 16, 600, TEAL_LIGHT, DT_CENTER | DT_SINGLELINE);
    for (int i = 0; i < 4; i++) {
        if (!shown(B_NPLAY + i)) continue;
        const int b = B_NPLAY + i, on = i < 3 && page == i;
        panel(dc, box[b].x, box[b].y, box[b].w, box[b].h, 6, on ? RGB(26, 52, 66) : hover == b ? RGB(32, 42, 56) : RGB(22, 30, 41),
              on ? TEAL_LIGHT : hover == b ? RGB(100, 120, 140) : RGB(52, 66, 84));
        text(dc, box[b].x, box[b].y, box[b].w, box[b].h, nav[i], 16, on ? 600 : 400, on ? RGB(255, 255, 255) : MID, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
        focus_ring(dc, b);
    }
    const int art_y = box[B_NREL].y + box[B_NREL].h + 20, art_h = H0 - 74 - art_y;
    void *g = NULL;
    if (cover && !gp_from(dc, &g)) { draw_filled(g, cover, 0, S(art_y), S(SIDE - 1), S(art_h), 1); gp_end(g); }
    else {
        blade(dc, 50, art_y + art_h - 20, 150, art_y + 30, 40, 150, 255);
        blade(dc, 190, art_y + art_h - 18, 92, art_y + 28, 255, 60, 60);
    }
    text(dc, 0, H0 - 62, SIDE, 18, L"UNOFFICIAL FAN PORT", 11, 400, DIM, DT_CENTER | DT_SINGLELINE);
    text(dc, 0, H0 - 42, SIDE, 20, L"NO GAME FILES INCLUDED", 12, 600, TEAL_LIGHT, DT_CENTER | DT_SINGLELINE);

    /* minimize and close */
    text(dc, box[B_MIN].x, box[B_MIN].y, box[B_MIN].w, box[B_MIN].h, L"\x2013", 16, 400, hover == B_MIN ? RGB(255, 255, 255) : MID, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
    if (hover == B_CLOSE) fill(dc, box[B_CLOSE].x, box[B_CLOSE].y, box[B_CLOSE].w, box[B_CLOSE].h, RGB(196, 43, 28));
    text(dc, box[B_CLOSE].x, box[B_CLOSE].y, box[B_CLOSE].w, box[B_CLOSE].h, L"\x2715", 14, 400, hover == B_CLOSE ? RGB(255, 255, 255) : MID, DT_CENTER | DT_VCENTER | DT_SINGLELINE);

    if (page == 0) page_play(dc);
    else if (page == 1) page_settings(dc);
    else page_controls(dc);

    /* the state, the version, the controller hints */
    if (page != 2) {
        const int running = game_running();
        const wchar_t *state = running ? L"RUNNING" : !built ? L"NOT BUILT YET" : update_waiting ? L"UPDATE WAITING" : L"UP TO DATE";
        text(dc, MX, H0 - 84, (W0 - MX) / 2 + 60, 20, state, 14, 400, update_waiting && !running ? RGB(255, 200, 90) : TXT, DT_RIGHT | DT_SINGLELINE);
        _snwprintf(s, 199, L"Installed version %ls", version[0] ? version : L"?"); s[199] = 0;
        text(dc, MX, H0 - 84, W0 - MX - 40, 20, s, 13, 400, MID, DT_RIGHT | DT_SINGLELINE);
    }
    hints(dc);
    panel(dc, 0, 0, W0, H0, 0, (COLORREF)-1, RGB(44, 56, 72));     /* a thin frame */
}

/* ---- the controller: polled 25 times a second while this window is in front ---- */
static void pad_tick(void)
{
    static WORD was;
    static DWORD next_repeat;
    if (cap_act >= 0) { if (cap_poll()) InvalidateRect(wnd, NULL, FALSE); was = 0xFFFF; return; }
    if (GetForegroundWindow() != wnd) { was = 0xFFFF; return; }
    WORD now = 0;
    for (int i = 0; i < 4; i++) {
        XState st = {0};
        if (!xget || xget((DWORD)i, &st) != 0) continue;
        now |= st.pad.buttons;
        if (st.pad.ly > 20000) now |= 0x0001;              /* the left stick works as the D-pad */
        if (st.pad.ly < -20000) now |= 0x0002;
        if (st.pad.lx < -20000) now |= 0x0004;
        if (st.pad.lx > 20000) now |= 0x0008;
    }
    if (was == 0xFFFF) { was = now; return; }           /* held from before: wait until let go */
    const WORD fresh = now & ~was;
    const DWORD t = GetTickCount();
    WORD go = 0;
    if (fresh & 0x000F) { go = fresh & 0x000F; next_repeat = t + 380; }       /* held: again after a moment */
    else if ((now & 0x000F) && t >= next_repeat) { go = now & 0x000F; next_repeat = t + 130; }
    was = now;
    if (!go && !(fresh & 0x3310)) return;
    if (go & 0x0001) move_focus(0, -1);
    else if (go & 0x0002) move_focus(0, 1);
    else if (go & 0x0004) move_focus(-1, 0);
    else if (go & 0x0008) move_focus(1, 0);
    if (fresh & 0x1000) press_focus();                    /* A */
    if (fresh & 0x2000) { pad_mode = 1; if (page) go_page(0); }   /* B */
    if (fresh & 0x0100) { pad_mode = 1; go_page((page + pages() - 1) % pages()); }   /* LB */
    if (fresh & 0x0200) { pad_mode = 1; go_page((page + 1) % pages()); }             /* RB */
    if (fresh & 0x0010) click(B_PLAY);                    /* START */
    InvalidateRect(wnd, NULL, FALSE);
}

static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM wp, LPARAM lp)
{
    switch (m) {
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC dc = BeginPaint(h, &ps), mem = CreateCompatibleDC(dc);
        HBITMAP bm = CreateCompatibleBitmap(dc, S(W0), S(H0)), old = SelectObject(mem, bm);
        paint(mem);
        BitBlt(dc, 0, 0, S(W0), S(H0), mem, 0, 0, SRCCOPY);
        SelectObject(mem, old);
        DeleteObject(bm);
        DeleteDC(mem);
        EndPaint(h, &ps);
        return 0;
    }
    case WM_ERASEBKGND: return 1;
    case WM_NCHITTEST: {                                  /* no title bar: drag the window by its top or the logo */
        POINT p = {GET_X_LPARAM(lp), GET_Y_LPARAM(lp)};
        ScreenToClient(h, &p);
        if (hit(p.x, p.y) < 0 && cell_at(p.x, p.y) < 0 && (p.y < S(44) || (p.x < S(SIDE) && p.y < S(160)))) return HTCAPTION;
        return HTCLIENT;
    }
    case WM_MOUSEMOVE: {
        int b = hit((short)LOWORD(lp), (short)HIWORD(lp)), c = cell_at((short)LOWORD(lp), (short)HIWORD(lp));
        static LPARAM at;                                 /* (Windows also sends moves when nothing moved) */
        const int moved = lp != at;
        at = lp;
        if (b != hover || c != cell_hover || (pad_mode && moved)) { hover = b; cell_hover = c; if (moved) pad_mode = 0; InvalidateRect(h, NULL, FALSE); }
        TRACKMOUSEEVENT tme = {sizeof tme, TME_LEAVE, h, 0};
        TrackMouseEvent(&tme);
        return 0;
    }
    case WM_MOUSELEAVE: hover = cell_hover = -1; InvalidateRect(h, NULL, FALSE); return 0;
    case WM_SETCURSOR:
        if (LOWORD(lp) == HTCLIENT && (hover >= 0 || cell_hover >= 0)) { SetCursor(LoadCursorW(NULL, (LPCWSTR)IDC_HAND)); return TRUE; }
        break;
    case WM_LBUTTONUP: {
        int b = hit((short)LOWORD(lp), (short)HIWORD(lp)), c = cell_at((short)LOWORD(lp), (short)HIWORD(lp));
        if (b >= 0) { focus = b; click(b); }
        else if (c >= 0) { cap_end(); cap_begin(rows[tab][c / 4].act, c % 4); InvalidateRect(h, NULL, FALSE); }
        else if (cap_act >= 0) cap_end();
        return 0;
    }
    case WM_RBUTTONUP: {
        int c = cell_at((short)LOWORD(lp), (short)HIWORD(lp));
        if (c >= 0) { cap_act = rows[tab][c / 4].act; cap_col = c % 4; cap_set(0); }
        return 0;
    }
    case WM_MBUTTONUP:
        if (cap_act >= 0 && cap_col < 2) cap_set(0x04);
        return 0;
    case WM_XBUTTONUP:
        if (cap_act >= 0 && cap_col < 2) cap_set(HIWORD(wp) == XBUTTON1 ? 0x05 : 0x06);
        return TRUE;
    case WM_MOUSEWHEEL:
        if (cap_act >= 0 && cap_col >= 2) {                /* pads XInput can't see: pick by hand */
            int v = cur[cap_act][cap_col] + ((short)HIWORD(wp) < 0 ? 1 : -1);
            cur[cap_act][cap_col] = (BYTE)(v < 1 ? P_N - 1 : v >= P_N ? 1 : v);
            save_controls();
            InvalidateRect(h, NULL, FALSE);
        }
        return 0;
    case WM_SYSKEYDOWN:
    case WM_SYSKEYUP:
        if (cap_act >= 0 && cap_col < 2 && wp == VK_MENU) { if (m == WM_SYSKEYDOWN) cap_set(VK_MENU); return 0; }
        break;
    case WM_KEYDOWN:
        if (cap_act >= 0) {
            if (wp == VK_ESCAPE) cap_end();
            else if (wp == VK_DELETE) cap_set(0);
            else if (cap_col < 2 && !(wp >= VK_F1 && wp <= VK_F24) && wp < 255) cap_set((int)wp);
            return 0;
        }
        if (wp == VK_UP) move_focus(0, -1);
        else if (wp == VK_DOWN) move_focus(0, 1);
        else if (wp == VK_LEFT) move_focus(-1, 0);
        else if (wp == VK_RIGHT) move_focus(1, 0);
        else if (wp == VK_RETURN || wp == VK_SPACE) press_focus();
        else if (wp >= '1' && wp < '1' + (WPARAM)pages()) go_page((int)(wp - '1'));
        else if (wp == VK_ESCAPE) { if (page) go_page(0); else DestroyWindow(h); }
        InvalidateRect(h, NULL, FALSE);
        return 0;
    case WM_TIMER: {
        if (wp == 2) { pad_tick(); return 0; }
        static int was;
        int now = game_running();
        if (was && !now) {
            reload();
            if (game_code && game_code != 0xC000013A && !log_sel)
                MessageBoxW(h, L"The launcher stopped with an error. Tick Show log and press Launch again to see why.", G_TITLE, MB_ICONWARNING);
        }
        if (was != now) InvalidateRect(h, NULL, FALSE);
        was = now;
        return 0;
    }
    case WM_ACTIVATE:
        if (LOWORD(wp) != WA_INACTIVE && wnd) reload();
        break;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(h, m, wp, lp);
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show)
{
    (void)prev;
    DWORD n = GetModuleFileNameW(NULL, dir, 1024);
    if (!n || n >= 1024) return 1;
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;
    wchar_t probe[1200];                                  /* the game folder: here, or a DATA folder beside */
    wcscpy(base, dir);
    _snwprintf(probe, 1200, L"%ls\\sys\\main.dol", dir); probe[1199] = 0;
    if (GetFileAttributesW(probe) == INVALID_FILE_ATTRIBUTES) {
        _snwprintf(probe, 1200, L"%ls\\DATA\\sys\\main.dol", dir); probe[1199] = 0;
        if (GetFileAttributesW(probe) != INVALID_FILE_ATTRIBUTES) { _snwprintf(base, 1100, L"%ls\\DATA", dir); base[1099] = 0; }
    }

    HMODULE u = GetModuleHandleW(L"user32.dll");
    BOOL (WINAPI *aware)(void) = (BOOL (WINAPI *)(void))(void *)GetProcAddress(u, "SetProcessDPIAware");
    if (aware) aware();
    HDC screen = GetDC(NULL);
    dpi = GetDeviceCaps(screen, LOGPIXELSX);
    ReleaseDC(NULL, screen);

    load_cpu();
    load_settings();
    load_controls();
    load_report();
    load_build();
    unpack_builder();
    if (args && wcsstr(args, L"--build")) return run_and_wait(L"--build");
    if (args && wcsstr(args, L"--play")) return run_and_wait(L"--play");   /* (the game uses it too, when it learned code) */
    load_xinput();
    start_gdiplus();
    cover = load_picture(L"menu_cover.png", L"menu_cover.jpg");
    backdrop = load_picture(L"menu_background.png", L"menu_background.jpg");
    if (args && args[0] >= L'1' && args[0] < L'1' + pages()) page = args[0] - L'1';   /* open on a page */
    if (args && args[0] == L'3' && args[1] >= L'1' && args[1] <= L'4') tab = args[1] - L'1';

    WNDCLASSW wc = {0};
    wc.style = CS_DROPSHADOW;
    wc.lpfnWndProc = proc;
    wc.hInstance = inst;
    wc.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
    wc.lpszClassName = G_CLASS;
    RegisterClassW(&wc);
    const DWORD style = WS_POPUP | WS_SYSMENU | WS_MINIMIZEBOX;
    const int sw = GetSystemMetrics(SM_CXSCREEN), sh = GetSystemMetrics(SM_CYSCREEN);
    wnd = CreateWindowExW(WS_EX_APPWINDOW, wc.lpszClassName, G_TITLE, style, (sw - S(W0)) / 2, (sh - S(H0)) / 2, S(W0), S(H0), NULL, NULL, inst, NULL);
    if (!wnd) return 1;
    HMODULE dwm = LoadLibraryW(L"dwmapi.dll");
    if (dwm) {
        HRESULT (WINAPI *attr)(HWND, DWORD, LPCVOID, DWORD) = (HRESULT (WINAPI *)(HWND, DWORD, LPCVOID, DWORD))(void *)GetProcAddress(dwm, "DwmSetWindowAttribute");
        BOOL dark = TRUE;
        int corners = 2;                                  /* rounded corners on Windows 11 */
        if (attr) { attr(wnd, 20, &dark, sizeof dark); attr(wnd, 33, &corners, sizeof corners); }
    }
    ShowWindow(wnd, show);
    SetTimer(wnd, 1, 500, NULL);
    SetTimer(wnd, 2, 40, NULL);
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    return 0;
}
