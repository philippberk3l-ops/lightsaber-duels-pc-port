/* menu.c - the start menu for Lightsaber Duels PC.
   A plain Windows program: it writes the game's settings files and starts the existing
   launcher (LightsaberDuelsPC.exe --native / --auto). It lives in the same folder.
   Build: zig cc -target x86_64-windows-gnu -O2 -municode -Wl,--subsystem,windows menu.c
          -lgdi32 -luser32 -lshell32 -ladvapi32 -o LightsaberDuelsMenu.exe */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windowsx.h>

#define W0 920
#define H0 560
#define SIDE 230                          /* the width of the menu at the left */

static wchar_t dir[1024];                 /* the folder this program is in */
static HWND wnd;
static int dpi = 96;
static HANDLE game;                       /* the started launcher, while it runs */
static int hover = -1;
static int page;                          /* 0 play, 1 settings, 2 updates, 3 controls */
static int tab;                           /* controls: 0 moves, 1 strikes, 2 saber lock, 3 menus */

static int gpu_sel;                       /* 0 processor, 1 Intel chip, 2 other card (set by hand) */
static int gpu_crashed;                   /* the game switched the card off after a bad run */
static int full_sel, shape_sel, unlock_sel;
static wchar_t last_when[64], last_why[200], cpu_name[128], built_when[64];
static int has_avx2, built, update_waiting;

enum { B_NAV0, B_NAV1, B_NAV2, B_NAV3, B_PLAY, B_REPORT, B_FOLDER, B_AUTO,
       B_GPU0, B_GPU1, B_WIN, B_FULL, B_SH0, B_SH1, B_SH2, B_UN1, B_UN0, B_TAB0, B_TAB1, B_TAB2, B_TAB3, B_RESET, B_N };
/* left, top, width, height at 96 dpi; and the page each one is on (-1: all) */
static const struct { int x, y, w, h, page; } box[B_N] = {
    {0, 140, SIDE, 48, -1}, {0, 188, SIDE, 48, -1}, {0, 236, SIDE, 48, -1}, {0, 284, SIDE, 48, -1},
    {266, 140, 618, 92, 0}, {266, 390, 150, 42, 0}, {428, 390, 150, 42, 0},
    {266, 300, 300, 46, 2},
    {266, 138, 210, 38, 1}, {488, 138, 210, 38, 1},
    {266, 228, 210, 38, 1}, {488, 228, 210, 38, 1},
    {266, 318, 136, 38, 1}, {414, 318, 136, 38, 1}, {562, 318, 136, 38, 1},
    {266, 408, 210, 38, 1}, {488, 408, 210, 38, 1},
    {266, 76, 150, 34, 3}, {422, 76, 150, 34, 3}, {578, 76, 150, 34, 3}, {734, 76, 150, 34, 3}, {266, 470, 210, 34, 3},
};

static int S(int v) { return MulDiv(v, dpi, 96); }

/* ---- your own picture in the side bar: menu_cover.png or menu_cover.jpg next to this program ---- */
static void *cover;                       /* a GDI+ picture, NULL: none */
static int (WINAPI *gp_load)(const wchar_t *, void **);
static int (WINAPI *gp_from)(HDC, void **);
static int (WINAPI *gp_mode)(void *, int);
static int (WINAPI *gp_draw)(void *, void *, int, int, int, int);
static int (WINAPI *gp_end)(void *);
static int (WINAPI *gp_width)(void *, UINT *);
static int (WINAPI *gp_height)(void *, UINT *);
static int (WINAPI *gp_free)(void *);

static void in_dir(wchar_t *out, size_t n, const wchar_t *name) { _snwprintf(out, n, L"%ls\\%ls", dir, name); out[n - 1] = 0; }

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
    if (!f) { MessageBoxW(wnd, L"Couldn't save the setting. Is the folder write-protected?", L"Lightsaber Duels PC", MB_ICONWARNING); return 0; }
    fputs(text, f);
    fclose(f);
    return 1;
}

/* ---- your own controls: native_controls.txt, lines "action key key2 button button2" ----
   Keys are Windows key numbers; buttons 1..16 are the bits of XInput's button word, 17 LT, 18 RT, 0 nothing.
   The defaults here are the game's (dol2c.py, bind_default). */
enum { C_UP, C_DOWN, C_LEFT, C_RIGHT, C_OK, C_BACK, C_ONE, C_TWO, C_PLUS, C_MINUS, C_HOME,
       C_STRIKE, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST, C_BLOCK, C_FSTRIKE, C_PUSH, C_GRAB, C_FORCE,
       C_Q_UP, C_Q_DOWN, C_Q_LEFT, C_Q_RIGHT, C_Q_SHAKE, C_N };
enum { P_LT = 17, P_RT, P_N };
static const struct { const char *id; BYTE def[4]; } acts[C_N] = {
    {"move_up", {'W', 0, 0, 0}}, {"move_down", {'S', 0, 0, 0}}, {"move_left", {'A', 0, 0, 0}}, {"move_right", {'D', 0, 0, 0}},
    {"ok", {0x0D, 0x20, 13, 0}}, {"back", {0x1B, 0x08, 14, 0}}, {"one", {'1', 0, 15, 0}}, {"two", {'4', 0, 16, 0}},
    {"plus", {0xBB, 0x6B, 5, 0}}, {"minus", {0xBD, 0x6D, 6, 0}}, {"home", {'H', 0, 11, 0}},
    {"strike", {0, 0, 15, 0}}, {"swing_left", {'X', 0, 0, 0}}, {"swing_right", {'C', 0, 0, 0}}, {"swing_up", {'T', 0, 0, 0}},
    {"swing_down", {'G', 0, 0, 0}}, {"thrust", {'R', 0, 8, 0}}, {"block", {'Z', 0, 9, 0}}, {"force_strike", {'F', 0, 16, 0}},
    {"force_push", {'2', 'Q', P_RT, 0}}, {"grab", {'3', 'E', P_LT, 0}}, {"force_hold", {0x11, 0, 10, 0}},
    {"qte_up", {'W', 0x26, 16, 0}}, {"qte_down", {'S', 0x28, 13, 0}}, {"qte_left", {'A', 0x25, 15, 0}}, {"qte_right", {'D', 0x27, 14, 0}},
    {"qte_shake", {0x20, 0, P_RT, 0}}};
typedef struct { int act; const wchar_t *label; } Row;
static const Row rows[4][11] = {
    {{C_UP, L"Move forward"}, {C_DOWN, L"Move back"}, {C_LEFT, L"Move left"}, {C_RIGHT, L"Move right"}, {C_OK, L"Dodge (with a direction)"},
     {C_BLOCK, L"Block"}, {C_FSTRIKE, L"Force strike"}, {C_PUSH, L"Force push"}, {C_GRAB, L"Grab and throw"}, {C_FORCE, L"Hold the Force"}, {-1, NULL}},
    {{C_STRIKE, L"Strike"}, {C_SW_L, L"Swing left"}, {C_SW_R, L"Swing right"}, {C_SW_U, L"Swing up"}, {C_SW_D, L"Swing down"}, {C_THRUST, L"Thrust / stab"}, {-1, NULL}},
    {{C_Q_UP, L"Lock: up"}, {C_Q_DOWN, L"Lock: down"}, {C_Q_LEFT, L"Lock: left"}, {C_Q_RIGHT, L"Lock: right"}, {C_Q_SHAKE, L"Lock: shake / Force"}, {C_THRUST, L"Lock: stab"}, {-1, NULL}},
    {{C_OK, L"OK / confirm"}, {C_BACK, L"Back"}, {C_PLUS, L"Pause  (+)"}, {C_MINUS, L"Minus  (-)"}, {C_ONE, L"Button 1"}, {C_TWO, L"Button 2"}, {C_HOME, L"Home"}, {-1, NULL}},
};
static BYTE cur[C_N][4];
static int cap_act = -1, cap_col;         /* the box that waits for a press */
static int cell_hover = -1;               /* row * 4 + column */
static WORD cap_held[4];                  /* controller buttons already down when the wait began */
static const int cell_x[4] = {440, 547, 668, 778}, cell_w[4] = {103, 103, 106, 106};
#define ROW_Y 140
#define ROW_H 30

static void load_controls(void)
{
    static char b[4000];
    for (int a = 0; a < C_N; a++) memcpy(cur[a], acts[a].def, 4);
    if (!read_text(L"native_controls.txt", b, sizeof b)) return;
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

/* ---- waiting for a controller button (XInput) ---- */
typedef struct { WORD buttons; BYTE lt, rt; SHORT lx, ly, rx, ry; } XPad;
typedef struct { DWORD packet; XPad pad; } XState;
static DWORD (WINAPI *xget)(DWORD, XState *);

static WORD pad_word_now(int i, int *here)
{
    XState st = {0};
    *here = xget && xget((DWORD)i, &st) == 0;
    return *here ? st.pad.buttons : 0;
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
    if (!xget) {
        HMODULE m = LoadLibraryW(L"xinput1_4.dll");
        if (!m) m = LoadLibraryW(L"xinput9_1_0.dll");
        if (m) *(void **)&xget = (void *)GetProcAddress(m, "XInputGetState");
    }
    cap_act = act; cap_col = col;
    for (int i = 0; i < 4; i++) cap_base[i] = pad_bits(i);
    SetTimer(wnd, 2, 30, NULL);
}

static void cap_end(void) { cap_act = -1; KillTimer(wnd, 2); InvalidateRect(wnd, NULL, FALSE); }

static void cap_set(int v)
{
    if (cap_act < 0) return;
    cur[cap_act][cap_col] = (BYTE)v;
    save_controls();
    cap_end();
}

static void cap_poll(void)
{
    if (cap_act < 0 || cap_col < 2) return;
    for (int i = 0; i < 4; i++) {
        const DWORD now = pad_bits(i), fresh = now & ~cap_base[i];
        cap_base[i] &= now;
        for (int p = 1; p < P_N; p++)
            if (fresh >> (p - 1) & 1) { cap_set(p); return; }
    }
}

/* the box under the mouse on the Controls page: row * 4 + column, or -1 */
static int cell_at(int x, int y)
{
    if (page != 3) return -1;
    for (int r = 0; r < 11 && rows[tab][r].act >= 0; r++)
        for (int c = 0; c < 4; c++)
            if (x >= S(cell_x[c]) && x < S(cell_x[c] + cell_w[c]) && y >= S(ROW_Y + r * ROW_H) && y < S(ROW_Y + r * ROW_H + 26)) return r * 4 + c;
    return -1;
}

/* the same words the game itself writes into this file */
static void write_gpu(const char *word)
{
    char t[600];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to Lightsaber Duels PC: it says whether your graphics card draws the game.\noff = the processor draws.\nintel = the Intel graphics chip draws, in twice the size each way. The NVIDIA or AMD card is not used.\non = the NVIDIA or AMD card draws, in four times the size: only for a PC whose graphics driver is stable.\n", word);
    write_text(L"native_gpu.txt", t);
}

static void write_unlock(int on)
{
    char t[300];
    snprintf(t, sizeof t, "%s\n\nThe first word switches it: on = everything is unlocked for testing, off = your save from before comes back.\n", on ? "on" : "off");
    write_text(L"native_unlock.txt", t);
}

static void save_menu(void)
{
    char t[100];
    snprintf(t, sizeof t, "full=%d\nshape=%d\n", full_sel, shape_sel);
    write_text(L"native_menu.txt", t);
}

static void load_settings(void)
{
    char b[600];
    read_text(L"native_gpu.txt", b, sizeof b);
    gpu_sel = !strncmp(b, "intel", 5) ? 1 : !strncmp(b, "on", 2) ? 2 : 0;
    gpu_crashed = !strncmp(b, "off (", 5);
    unlock_sel = read_text(L"native_unlock.txt", b, sizeof b) ? !(b[0] && (b[0] | 32) == 'o' && (b[1] | 32) == 'f') : 1;
    if (read_text(L"native_menu.txt", b, sizeof b)) {
        const char *p = strstr(b, "full=");
        if (p) full_sel = p[5] == '1';
        p = strstr(b, "shape=");
        if (p && p[6] >= '0' && p[6] <= '2') shape_sel = p[6] - '0';
    }
}

static void file_time_text(const FILETIME *ft, wchar_t *out, size_t n);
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

static void file_time_text(const FILETIME *ft, wchar_t *out, size_t n)
{
    FILETIME local;
    SYSTEMTIME st;
    FileTimeToLocalFileTime(ft, &local);
    FileTimeToSystemTime(&local, &st);
    _snwprintf(out, n - 1, L"%02d.%02d.%04d %02d:%02d", st.wDay, st.wMonth, st.wYear, st.wHour, st.wMinute);
    out[n - 1] = 0;
}

/* Is there a newer translator than the last build? */
static void load_build(void)
{
    wchar_t p[1200];
    WIN32_FILE_ATTRIBUTE_DATA exe, up;
    in_dir(p, 1200, L"LightsaberDuelsNative.exe");
    built = GetFileAttributesExW(p, GetFileExInfoStandard, &exe) != 0;
    built_when[0] = 0;
    if (built) file_time_text(&exe.ftLastWriteTime, built_when, 64);
    in_dir(p, 1200, L"LightsaberDuelsPC_update\\dol2c.py");
    update_waiting = GetFileAttributesExW(p, GetFileExInfoStandard, &up) && (!built || CompareFileTime(&up.ftLastWriteTime, &exe.ftLastWriteTime) > 0);
}

static void load_cover(void)
{
    static int started;
    HMODULE m = LoadLibraryW(L"gdiplus.dll");
    if (!m) return;
#define GP(var, name) *(void **)&var = (void *)GetProcAddress(m, name)
    if (!started) {
        int (WINAPI *startup)(ULONG_PTR *, const void *, void *);
        struct { UINT32 version; void *callback; BOOL no_thread, no_codecs; } in = {1, NULL, FALSE, FALSE};
        ULONG_PTR token;
        GP(startup, "GdiplusStartup");
        GP(gp_load, "GdipLoadImageFromFile"); GP(gp_from, "GdipCreateFromHDC"); GP(gp_mode, "GdipSetInterpolationMode");
        GP(gp_draw, "GdipDrawImageRectI"); GP(gp_end, "GdipDeleteGraphics"); GP(gp_width, "GdipGetImageWidth");
        GP(gp_height, "GdipGetImageHeight"); GP(gp_free, "GdipDisposeImage");
        if (!startup || !gp_load || !gp_from || !gp_mode || !gp_draw || !gp_end || !gp_width || !gp_height || !gp_free || startup(&token, &in, NULL)) return;
        started = 1;
    }
#undef GP
    if (cover) { gp_free(cover); cover = NULL; }
    const wchar_t *names[2] = {L"menu_cover.png", L"menu_cover.jpg"};
    FILETIME newest = {0, 0};
    const wchar_t *pick = NULL;
    static wchar_t path[1200];
    for (int i = 0; i < 2; i++) {                          /* both there: the one saved last */
        WIN32_FILE_ATTRIBUTE_DATA a;
        in_dir(path, 1200, names[i]);
        if (GetFileAttributesExW(path, GetFileExInfoStandard, &a) && (!pick || CompareFileTime(&a.ftLastWriteTime, &newest) > 0)) { pick = names[i]; newest = a.ftLastWriteTime; }
    }
    if (!pick) return;
    in_dir(path, 1200, pick);
    if (gp_load(path, &cover)) cover = NULL;
}

/* fitted into the box, shape kept */
static int draw_cover(HDC dc, int x, int y, int w, int h)
{
    UINT iw = 0, ih = 0;
    void *g = NULL;
    if (!cover || gp_width(cover, &iw) || gp_height(cover, &ih) || !iw || !ih || gp_from(dc, &g)) return 0;
    int dw = S(w), dh = MulDiv(dw, (int)ih, (int)iw);
    if (dh > S(h)) { dh = S(h); dw = MulDiv(dh, (int)iw, (int)ih); }
    gp_mode(g, 7);                                        /* 7: high quality */
    gp_draw(g, cover, S(x) + (S(w) - dw) / 2, S(y) + (S(h) - dh) / 2, dw, dh);
    gp_end(g);
    return 1;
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

static void reload(void) { load_settings(); load_controls(); load_report(); load_build(); load_cover(); InvalidateRect(wnd, NULL, FALSE); }

static int game_running(void)
{
    if (game && WaitForSingleObject(game, 0) != WAIT_TIMEOUT) { CloseHandle(game); game = NULL; }
    return game != NULL;
}

static void start(const wchar_t *mode)
{
    if (game_running()) return;
    wchar_t exe[1200], cmd[1400], num[4];
    in_dir(exe, 1200, L"LightsaberDuelsPC.exe");
    if (GetFileAttributesW(exe) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(wnd, L"LightsaberDuelsPC.exe is not in this folder. Put this menu next to it.", L"Lightsaber Duels PC", MB_ICONWARNING);
        return;
    }
    /* the game reads these two when it starts */
    SetEnvironmentVariableW(L"LSD_FULL", full_sel ? L"1" : NULL);
    _snwprintf(num, 4, L"%d", shape_sel);
    SetEnvironmentVariableW(L"LSD_SHAPE", num);
    _snwprintf(cmd, 1400, L"\"%ls\" %ls", exe, mode);
    cmd[1399] = 0;
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi = {0};
    si.cb = sizeof si;
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, CREATE_NEW_CONSOLE, NULL, dir, &si, &pi)) {
        MessageBoxW(wnd, L"Windows couldn't start LightsaberDuelsPC.exe.", L"Lightsaber Duels PC", MB_ICONWARNING);
        return;
    }
    CloseHandle(pi.hThread);
    game = pi.hProcess;
}

static void click(int b)
{
    wchar_t p[1200];
    switch (b) {
    case B_PLAY: start(L"--native"); break;
    case B_AUTO: start(L"--auto"); break;
    case B_REPORT:
        in_dir(p, 1200, L"native_report.txt");
        if ((INT_PTR)ShellExecuteW(wnd, L"open", p, NULL, dir, SW_SHOWNORMAL) <= 32)
            MessageBoxW(wnd, L"There is no report yet. Play once first.", L"Lightsaber Duels PC", MB_ICONINFORMATION);
        break;
    case B_FOLDER: ShellExecuteW(wnd, L"open", dir, NULL, NULL, SW_SHOWNORMAL); break;
    case B_NAV0: case B_NAV1: case B_NAV2: case B_NAV3: page = b - B_NAV0; cap_end(); reload(); break;
    case B_TAB0: case B_TAB1: case B_TAB2: case B_TAB3: tab = b - B_TAB0; cap_end(); break;
    case B_RESET:
        if (MessageBoxW(wnd, L"Put all keys and controller buttons back to how they came?", L"Lightsaber Duels PC", MB_YESNO | MB_ICONQUESTION) == IDYES) {
            wchar_t q[1200];
            in_dir(q, 1200, L"native_controls.txt");
            DeleteFileW(q);
            load_controls();
        }
        break;
    case B_GPU0: gpu_sel = 0; gpu_crashed = 0; write_gpu("off"); break;
    case B_GPU1: gpu_sel = 1; gpu_crashed = 0; write_gpu("intel"); break;
    case B_WIN: full_sel = 0; save_menu(); break;
    case B_FULL: full_sel = 1; save_menu(); break;
    case B_SH0: case B_SH1: case B_SH2: shape_sel = b - B_SH0; save_menu(); break;
    case B_UN1: unlock_sel = 1; write_unlock(1); break;
    case B_UN0: unlock_sel = 0; write_unlock(0); break;
    }
    InvalidateRect(wnd, NULL, FALSE);
}

static int hit(int x, int y)
{
    for (int i = 0; i < B_N; i++)
        if ((box[i].page < 0 || box[i].page == page) && x >= S(box[i].x) && x < S(box[i].x + box[i].w) && y >= S(box[i].y) && y < S(box[i].y + box[i].h)) return i;
    return -1;
}

/* ---- drawing ---- */

static HFONT font(int px, int weight)
{
    return CreateFontW(-S(px), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");
}

static void text(HDC dc, int x, int y, int w, int h, const wchar_t *s, int px, int weight, COLORREF c, UINT flags)
{
    HFONT f = font(px, weight), old = SelectObject(dc, f);
    RECT r = {S(x), S(y), S(x + w), S(y + h)};
    SetTextColor(dc, c);
    DrawTextW(dc, s, -1, &r, flags | DT_NOPREFIX);
    SelectObject(dc, old);
    DeleteObject(f);
}

static void panel(HDC dc, int x, int y, int w, int h, COLORREF fill, COLORREF edge)
{
    HBRUSH b = CreateSolidBrush(fill);
    HPEN p = CreatePen(PS_SOLID, S(1) > 0 ? S(1) : 1, edge);
    HGDIOBJ ob = SelectObject(dc, b), op = SelectObject(dc, p);
    {
        const int r = h > 60 ? 28 : h > 30 ? 18 : 12;
        RoundRect(dc, S(x), S(y), S(x + w), S(y + h), S(r), S(r));
    }
    SelectObject(dc, ob);
    SelectObject(dc, op);
    DeleteObject(b);
    DeleteObject(p);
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

static void fill(HDC dc, int x, int y, int w, int h, COLORREF c);
static void saber(HDC dc, int x, int y, int len)
{
    line(dc, x + 36, y, x + len, y, 11, RGB(16, 34, 68));
    line(dc, x + 36, y, x + len, y, 7, RGB(24, 82, 176));
    line(dc, x + 36, y, x + len, y, 4, RGB(64, 160, 255));
    line(dc, x + 36, y, x + len, y, 2, RGB(232, 244, 255));
    fill(dc, x, y - 5, 34, 10, RGB(150, 156, 170));
    fill(dc, x, y - 5, 34, 2, RGB(208, 214, 226));
    for (int i = 0; i < 4; i++) fill(dc, x + 6 + 5 * i, y - 3, 2, 8, RGB(36, 40, 50));
    fill(dc, x + 30, y - 7, 4, 14, RGB(190, 196, 210));
}

static void choice(HDC dc, int b, const wchar_t *label, int on)
{
    if (on) panel(dc, box[b].x - 2, box[b].y - 2, box[b].w + 4, box[b].h + 4, RGB(14, 17, 26), RGB(30, 84, 170));   /* the glow */
    panel(dc, box[b].x, box[b].y, box[b].w, box[b].h, on ? RGB(22, 52, 104) : hover == b ? RGB(36, 43, 62) : RGB(22, 26, 36),
          on ? RGB(150, 206, 255) : RGB(96, 104, 122));
    text(dc, box[b].x, box[b].y, box[b].w, box[b].h, label, 15, on ? 600 : 400, on ? RGB(255, 255, 255) : RGB(186, 196, 218), DT_CENTER | DT_VCENTER | DT_SINGLELINE);
}

static void fill(HDC dc, int x, int y, int w, int h, COLORREF c)
{
    RECT r = {S(x), S(y), S(x + w), S(y + h)};
    HBRUSH b = CreateSolidBrush(c);
    FillRect(dc, &r, b);
    DeleteObject(b);
}

#define ACCENT RGB(70, 150, 255)          /* 501st blue */
#define DIM RGB(130, 144, 172)
#define MID RGB(200, 208, 226)
#define ONE(x, y, s, px, weight, colour) text(dc, x, y, W0 - (x) - 30, (px) + 12, s, px, weight, colour, DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS)

static void page_play(HDC dc)
{
    wchar_t s[1400];
    const int running = game_running();
    ONE(266, 92, built ? L"Ready to play" : L"Not built yet", 26, 600, RGB(238, 242, 250));
    panel(dc, box[B_PLAY].x, box[B_PLAY].y, box[B_PLAY].w, box[B_PLAY].h,
          running ? RGB(30, 34, 46) : hover == B_PLAY ? RGB(30, 62, 120) : RGB(20, 40, 82), running ? RGB(80, 86, 102) : RGB(150, 206, 255));
    if (!running) saber(dc, 292, 222, hover == B_PLAY ? 566 : 540);
    text(dc, 266, 146, 618, 42, running ? L"RUNNING" : L"LAUNCH LIGHTSABER DUELS", 30, 700, RGB(255, 255, 255), DT_CENTER | DT_SINGLELINE);
    text(dc, 266, 190, 618, 22, running ? L"close its windows to start again" : update_waiting || !built ? L"builds first, this can take a few minutes" : L"press Enter",
         14, 400, running ? RGB(150, 160, 182) : RGB(214, 232, 255), DT_CENTER | DT_SINGLELINE);
    _snwprintf(s, 1399, L"Installed in %ls", dir); s[1399] = 0;
    ONE(266, 252, s, 14, 400, MID);
    _snwprintf(s, 1399, L"CPU: %ls", cpu_name); s[1399] = 0;
    ONE(266, 276, s, 14, 400, DIM);
    ONE(266, 298, has_avx2 ? L"AVX2: yes" : L"AVX2: no  (the game may draw slowly)", 14, 400, DIM);
    if (gpu_crashed) _snwprintf(s, 1399, L"The last run stopped while the graphics chip was drawing. The processor draws now.");
    else if (last_when[0]) _snwprintf(s, 1399, L"Last run %ls: %ls", last_when, last_why[0] ? last_why : L"see Report");
    else _snwprintf(s, 1399, L"No run yet.");
    s[1399] = 0;
    ONE(266, 346, s, 14, 400, MID);
    choice(dc, B_REPORT, L"Open report", 0);
    choice(dc, B_FOLDER, L"Open folder", 0);
}

static void page_settings(HDC dc)
{
    ONE(266, 80, L"Used at the next start", 14, 400, DIM);
    ONE(266, 112, gpu_sel == 2 ? L"Drawn by: graphics card (set by hand in native_gpu.txt)" : L"Drawn by", 14, 400, MID);
    choice(dc, B_GPU0, L"Processor", gpu_sel == 0);
    choice(dc, B_GPU1, L"Intel graphics", gpu_sel == 1);
    ONE(266, 202, L"Screen", 14, 400, MID);
    choice(dc, B_WIN, L"Window", !full_sel);
    choice(dc, B_FULL, L"Full screen", full_sel);
    ONE(266, 292, L"Picture shape", 14, 400, MID);
    choice(dc, B_SH0, L"As the game", shape_sel == 0);
    choice(dc, B_SH1, L"4:3", shape_sel == 1);
    choice(dc, B_SH2, L"16:9", shape_sel == 2);
    ONE(266, 382, L"Everything unlocked  (off = your own save)", 14, 400, MID);
    choice(dc, B_UN1, L"On", unlock_sel);
    choice(dc, B_UN0, L"Off", !unlock_sel);
}

static void page_updates(HDC dc)
{
    wchar_t s[300];
    ONE(266, 92, update_waiting ? L"Update waiting" : L"Up to date", 26, 600, update_waiting ? RGB(255, 200, 90) : RGB(238, 242, 250));
    ONE(266, 140, update_waiting ? L"A newer version is in LightsaberDuelsPC_update. It is built at the next launch." : L"No newer version than your last build is waiting.", 15, 400, MID);
    _snwprintf(s, 299, L"Last build: %ls", built ? built_when : L"none"); s[299] = 0;
    ONE(266, 172, s, 14, 400, DIM);
    ONE(266, 262, L"Keep testing: runs the game and restarts it by itself after every update.", 14, 400, MID);
    choice(dc, B_AUTO, game_running() ? L"Running" : L"Start keep testing", 0);
}

static void page_controls(HDC dc)
{
    static const wchar_t *tabs[4] = {L"Move and defend", L"Strikes", L"Saber lock (QTE)", L"Menus"};
    static const wchar_t *col[4] = {L"KEY", L"KEY 2", L"CONTROLLER", L"CONTROLLER 2"};
    for (int i = 0; i < 4; i++) choice(dc, B_TAB0 + i, tabs[i], tab == i);
    for (int c = 0; c < 4; c++) text(dc, cell_x[c], 118, cell_w[c], 18, col[c], 11, 700, ACCENT, DT_CENTER | DT_SINGLELINE);
    int r = 0;
    for (; r < 11 && rows[tab][r].act >= 0; r++) {
        const int a = rows[tab][r].act, y = ROW_Y + r * ROW_H;
        if (r & 1) fill(dc, 260, y - 2, 630, ROW_H, RGB(22, 26, 36));
        SetBkMode(dc, TRANSPARENT);
        text(dc, 270, y, 170, 26, rows[tab][r].label, 14, 400, MID, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        for (int c = 0; c < 4; c++) {
            const int wait = cap_act == a && cap_col == c, over = cell_hover == r * 4 + c;
            wchar_t tmp[16];
            const wchar_t *word = wait ? (c < 2 ? L"press a key" : L"press a button") : c < 2 ? key_word(cur[a][c], tmp) : pad_word(cur[a][c]);
            panel(dc, cell_x[c], y, cell_w[c], 26, wait ? RGB(236, 240, 248) : over ? RGB(40, 50, 74) : RGB(26, 31, 44), wait || over ? ACCENT : RGB(52, 60, 82));
            text(dc, cell_x[c], y, cell_w[c], 26, word[0] ? word : L"\x2013", wait ? 12 : 13, word[0] ? 600 : 400,
                 wait ? RGB(16, 40, 96) : word[0] ? RGB(238, 242, 250) : RGB(90, 100, 126), DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
        }
    }
    if (tab == 0) ONE(266, ROW_Y + r * ROW_H + 4, L"The left stick always moves.", 13, 400, DIM);
    if (tab == 1) ONE(266, ROW_Y + r * ROW_H + 8, L"The right stick always strikes the way you push it; the left mouse button strikes too.", 13, 400, DIM);
    if (tab == 2) ONE(266, ROW_Y + r * ROW_H + 8, L"During a saber lock the game shows these keys or buttons itself. D-pad and both sticks work too.", 13, 400, DIM);
    choice(dc, B_RESET, L"Reset all to defaults", 0);
    const int pad_wait = cap_act >= 0 && cap_col >= 2;
    ONE(490, 472, pad_wait ? L"PlayStation pad: turn the mouse wheel to pick the button." : L"Click a box, then press. Right-click empties it.", 13, 400, MID);
    ONE(490, 492, cap_act >= 0 ? L"Esc: cancel    Del: empty" : L"Used from the next start, or within seconds in a running game.", 13, 400, DIM);
    ONE(266, 526, L"In the game:  F1 all keys   F7 picture shape   F9 sharpness   F11 full screen   F6 MagnaGuard test", 12, 400, DIM);
}

static void paint(HDC dc)
{
    static const wchar_t *nav[4] = {L"01    Play", L"02    Settings", L"03    Updates", L"04    Controls"};
    fill(dc, 0, 0, W0, H0, RGB(14, 17, 26));
    fill(dc, 0, 0, SIDE, H0, RGB(10, 12, 19));
    SetBkMode(dc, TRANSPARENT);
    text(dc, 24, 26, 200, 34, L"LIGHTSABER", 25, 700, RGB(238, 242, 250), DT_LEFT | DT_SINGLELINE);
    text(dc, 24, 56, 200, 34, L"DUELS PC", 25, 700, RGB(238, 242, 250), DT_LEFT | DT_SINGLELINE);
    text(dc, 25, 92, 200, 22, L"native port", 14, 400, DIM, DT_LEFT | DT_SINGLELINE);
    for (int i = 0; i < 4; i++) {
        if (page == i || hover == i) fill(dc, 0, box[i].y, SIDE, box[i].h, page == i ? RGB(26, 34, 54) : RGB(18, 22, 34));
        if (page == i) {
            line(dc, 4, box[i].y + 8, 4, box[i].y + box[i].h - 8, 8, RGB(24, 82, 176));
            line(dc, 4, box[i].y + 8, 4, box[i].y + box[i].h - 8, 5, RGB(64, 160, 255));
            line(dc, 4, box[i].y + 8, 4, box[i].y + box[i].h - 8, 2, RGB(232, 244, 255));
        }
        text(dc, 26, box[i].y, 196, box[i].h, nav[i], 17, page == i ? 700 : 400, page == i ? RGB(255, 255, 255) : MID, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    }
    if (!draw_cover(dc, 20, 340, SIDE - 40, 208)) {
        blade(dc, 34, 520, 150, 420, 40, 150, 255);
        blade(dc, 190, 522, 82, 418, 255, 60, 60);
    }
    static const wchar_t *head[4] = {L"PLAY", L"SETTINGS", L"UPDATES", L"CONTROLS"};
    ONE(266, 34, head[page], 14, 700, DIM);
    saber(dc, 266, 62, 618);
    if (page == 0) page_play(dc);
    else if (page == 1) page_settings(dc);
    else if (page == 2) page_updates(dc);
    else page_controls(dc);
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
    case WM_MOUSEMOVE: {
        int b = hit((short)LOWORD(lp), (short)HIWORD(lp)), c = cell_at((short)LOWORD(lp), (short)HIWORD(lp));
        if (b != hover || c != cell_hover) { hover = b; cell_hover = c; InvalidateRect(h, NULL, FALSE); }
        return 0;
    }
    case WM_SETCURSOR:
        if (LOWORD(lp) == HTCLIENT && (hover >= 0 || cell_hover >= 0)) { SetCursor(LoadCursorW(NULL, (LPCWSTR)IDC_HAND)); return TRUE; }
        break;
    case WM_LBUTTONUP: {
        int b = hit((short)LOWORD(lp), (short)HIWORD(lp)), c = cell_at((short)LOWORD(lp), (short)HIWORD(lp));
        if (b >= 0) click(b);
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
        if (wp == VK_RETURN && page == 0) click(B_PLAY);
        if (wp >= '1' && wp <= '4') click(B_NAV0 + (int)(wp - '1'));
        if (wp == VK_ESCAPE) DestroyWindow(h);
        return 0;
    case WM_TIMER: {
        if (wp == 2) { cap_poll(); return 0; }
        static int was;
        int now = game_running();
        if (was && !now) reload();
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
    load_cover();
    if (args && args[0] >= L'1' && args[0] <= L'4') page = args[0] - L'1';   /* open on a page */
    if (args && args[0] == L'4' && args[1] >= L'1' && args[1] <= L'4') tab = args[1] - L'1';

    WNDCLASSW wc = {0};
    wc.lpfnWndProc = proc;
    wc.hInstance = inst;
    wc.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
    wc.lpszClassName = L"LightsaberDuelsMenu";
    RegisterClassW(&wc);
    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX;
    RECT r = {0, 0, S(W0), S(H0)};
    AdjustWindowRect(&r, style, FALSE);
    wnd = CreateWindowExW(0, wc.lpszClassName, L"Lightsaber Duels PC", style, CW_USEDEFAULT, CW_USEDEFAULT,
                          r.right - r.left, r.bottom - r.top, NULL, NULL, inst, NULL);
    if (!wnd) return 1;
    HMODULE dwm = LoadLibraryW(L"dwmapi.dll");
    if (dwm) {
        HRESULT (WINAPI *attr)(HWND, DWORD, LPCVOID, DWORD) = (HRESULT (WINAPI *)(HWND, DWORD, LPCVOID, DWORD))(void *)GetProcAddress(dwm, "DwmSetWindowAttribute");
        BOOL dark = TRUE;
        if (attr) attr(wnd, 20, &dark, sizeof dark);
    }
    ShowWindow(wnd, show);
    SetTimer(wnd, 1, 500, NULL);
    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    return 0;
}
