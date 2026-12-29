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
            -lgdi32 -luser32 -lshell32 -ladvapi32 -lole32 -o <prefix>.exe
   Your own pictures, if you like: menu_cover.png/.jpg (side bar) and menu_background.png/.jpg (behind the page),
   next to this program. None come with it: the port carries no game art. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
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
static int stab;                          /* settings: 0 General, 1 Graphics, 2 Debug, 3 Experimental, 4 Cheats (both shown before Debug) */
static int ov_fps = 1, ov_cpu = 1, ov_gpu = 1;   /* Debug: what F3 shows in the game (native_overlay.txt) */
static int autopress_sel;
static int ptrhide_sel;                         /* General (TFU2): no Wii Remote pointer in play (native_pointer.txt) */
static int icons_sel;                           /* General (Lightsaber Duels): the button symbols, 0 automatic, 1 Xbox, 2 PlayStation, 3 Wii (native_icons.txt) */
static int aa_sel, aniso_sel = 2;                /* Graphics: anti-aliasing (0 none, 1 FXAA, 2 SMAA, 3-5 MSAA 2x 4x 8x, 6 TAA); anisotropic 4x 8x 16x
                                                    (native_graphics.txt) */
static int kbcam_off, padcam_off;                /* Experimental (TFU2): the game's own story camera instead of the port's (native_camera.txt) */
static int caminv_sel;                          /* General (TFU2): the story camera's up / down inverted (native_camera.txt) */                       /* Debug: the presser that tries buttons by itself (native_autopress.txt) */
/* Render Resolution: the size the game is drawn in (the graphics card draws in steps of 640 x 480 at least as big,
   and the window opens at this size). 16:9 ones first, then 4:3, up to 4K. */
static const struct { short w, h; } RES[] = {
    {854, 480}, {1024, 576}, {1280, 720}, {1366, 768}, {1600, 900}, {1920, 1080}, {2560, 1440}, {3200, 1800}, {3840, 2160},
    {640, 480}, {800, 600}, {1024, 768}, {1152, 864}, {1280, 960}, {1400, 1050}, {1600, 1200}, {1920, 1440}, {2048, 1536}, {2560, 1920}, {2880, 2160},
};
#define RES_N ((int)(sizeof RES / sizeof RES[0]))
#define RES_WIDE 9                                       /* the first RES_WIDE are 16:9 */
static int res_sel = 5;                                  /* 1920 x 1080 */
static int dd_open, dd_hot = -1;                         /* the Render Resolution list is open; the item under the mouse or the controller */
static int focus = -1, pad_mode;          /* the button a controller or the arrow keys are on */

static int gpu_sel;                       /* 0 the processor, 1 the Intel chip, 2 the NVIDIA or AMD card */
static int gpu_crashed;                   /* the game switched the card off after a bad run */
static int full_sel, shape_sel, unlock_sel, log_sel = 1, bots_sel = 1, logos_sel, help_sel, debug_sel, menu_sel = 1, fps60_sel, strap_sel;   /* strap_sel (TFU2): 1 = the Wii strap screen is passed */   /* logos_sel (TFU2): 1 = skip the company videos;
                                                                                          help_sel: 1 = the help bar in the game hidden;
                                                                                          debug_sel (TFU2): 1 = the developer menus, Back + Start;
                                                                                          menu_sel: 1 = this window at every start, 0 = straight into the game */
static wchar_t last_when[64], last_why[200], cpu_name[128], built_when[64], version[32];
static int has_avx2, built, update_waiting;

#define OPT_MAX 48                                       /* room for this many drop-down lists in the settings */
enum { B_NPLAY, B_NSET, B_NCTL, B_NREL, B_MIN, B_CLOSE,
       B_PLAY, B_LOG, B_FULLCHK, B_UNLCHK, B_REPORT, B_FOLDER,
       B_GPU0, B_GPU1, B_GPU2, B_WIN, B_FULL, B_SH0, B_SH1, B_SH2, B_UN1, B_UN0, B_BOT0, B_BOT1, B_BOT2, B_BOT3,
       B_LOGO0, B_LOGO1, B_HELP0, B_HELP1, B_DBG0, B_DBG1,
       B_STAB0, B_STAB1, B_LOC, B_RES, B_MENU0, B_MENU1, B_FPS30, B_FPS60, B_STRAP0, B_STRAP1,
       B_STAB2, B_OFPS0, B_OFPS1, B_OCPU0, B_OCPU1, B_OGPU0, B_OGPU1, B_AUTO0, B_AUTO1,
       B_CAM0, B_CAM1, B_PTR0, B_PTR1,
       B_TAB0, B_TAB1, B_TAB2, B_TAB3, B_RESET, B_STAB3, B_STAB4, B_O0, B_N = B_O0 + OPT_MAX };   /* B_O0...: the settings' drop-down lists (opts) */
#define LSD 1
#define TFU 2
/* left, top, width, height at 96 dpi; the page each one is on (-1: all); only for one game (0: both);
   on the settings page, the tab (0: all, 1 General, 2 Graphics, 3 Debug) */
static struct { int x, y, w, h, page, only, st; } box[B_N] = {
    {22, 166, 196, 40, -1, 0}, {22, 214, 196, 40, -1, 0}, {22, 262, 196, 40, -1, LSD},
#if HAS_CONTROLS
    {22, 310, 196, 40, -1, 0},
#else
    {22, 262, 196, 40, -1, 0},
#endif
    {W0 - 92, 6, 42, 32, -1, 0}, {W0 - 48, 6, 42, 32, -1, 0},
    {MX, 150, 340, 62, 0, 0}, {MX, 232, 104, 24, 0, 0}, {MX + 120, 232, 118, 24, 0, 0}, {MX + 254, 232, 200, 24, 0, LSD},
    {MX, 276, 156, 36, 0, 0}, {MX + 168, 276, 156, 36, 0, 0},
    {MX, 174, 138, 40, 1, 0, 2}, {MX + 151, 174, 138, 40, 1, 0, 2}, {MX + 302, 174, 138, 40, 1, 0, 2},   /* Graphics: drawn by CPU / Intel / NVIDIA or AMD */
    {MX, 346, 214, 40, 1, 0, 2}, {MX + 226, 346, 214, 40, 1, 0, 2},                /* window / full screen */
    {MX, 432, 214, 40, 1, 4, 2}, {MX, 432, 214, 40, 1, 0, 2}, {MX + 226, 432, 214, 40, 1, 0, 2},   /* aspect ratio ("as the game": gone) */
    {MX, 260, 100, 40, 1, LSD, 1}, {MX + 112, 260, 100, 40, 1, LSD, 1},            /* General: everything unlocked */
    {MX, 518, 100, 40, 1, TFU, 1}, {MX + 112, 518, 100, 40, 1, TFU, 1}, {MX + 224, 518, 100, 40, 1, TFU, 1}, {MX + 336, 518, 100, 40, 1, TFU, 1},   /* duel bots */
    {MX, 260, 100, 40, 1, TFU, 1}, {MX + 112, 260, 100, 40, 1, TFU, 1},            /* company logos: play / skip */
    {MX, 346, 100, 40, 1, 0, 1}, {MX + 112, 346, 100, 40, 1, 0, 1},                /* the help bar in the game: show / hide */
    {MX + 330, 260, 100, 40, 1, TFU, 1}, {MX + 442, 260, 100, 40, 1, TFU, 1},      /* the developer (debug) menu: on / off */
    {MX, 100, 160, 34, 1, 0}, {MX + 168, 100, 160, 34, 1, 0},                      /* the tabs */
    {MX + 600, 104, 100, 28, 0, 0},                                                /* Play: change the game's folder (page_play puts it after the path) */
    {MX, 260, 440, 40, 1, 0, 2},                                                   /* Graphics: Render Resolution (a list opens below) */
    {MX + 330, 346, 100, 40, 1, 0, 1}, {MX + 442, 346, 100, 40, 1, 0, 1},          /* General: this window at every start: show / skip */
    {MX, 518, 214, 40, 1, 0, 2}, {MX + 226, 518, 214, 40, 1, 0, 2},                /* Graphics: frame rate 30 / 60 */
    {MX, 432, 100, 40, 1, TFU, 1}, {MX + 112, 432, 100, 40, 1, TFU, 1},            /* General: the Wii strap screen: show / skip */
    {MX + 336, 100, 160, 34, 1, 0},                                                /* the third tab: Debug */
    {MX, 260, 100, 40, 1, 0, 3}, {MX + 112, 260, 100, 40, 1, 0, 3},                /* Debug (F3 in the game): frame rate show / hide */
    {MX, 346, 100, 40, 1, 0, 3}, {MX + 112, 346, 100, 40, 1, 0, 3},                /*   CPU use */
    {MX, 432, 100, 40, 1, 0, 3}, {MX + 112, 432, 100, 40, 1, 0, 3},                /*   GPU use */
    {MX + 330, 260, 100, 40, 1, TFU, 3}, {MX + 442, 260, 100, 40, 1, TFU, 3},      /* Debug: auto press on / off */
    {MX + 330, 432, 100, 40, 1, TFU, 1}, {MX + 442, 432, 100, 40, 1, TFU, 1},      /* General: the story camera's up / down: normal / inverted */
    {MX + 500, 518, 100, 40, 1, TFU, 1}, {MX + 612, 518, 100, 40, 1, TFU, 1},      /* General: the Wii Remote's pointer in play: show / hide */
    {MX, 100, 160, 34, 2, LSD}, {MX + 168, 100, 160, 34, 2, LSD}, {MX + 336, 100, 160, 34, 2, LSD}, {MX + 504, 100, 160, 34, 2, LSD},
    {MX, 510, 210, 34, 2, LSD},
    {MX + 336, 100, 160, 34, 1, TFU},                                              /* the Experimental tab (between Graphics and Debug) */
    {MX + 420, 100, 132, 34, 1},                                                   /* the Cheats tab (after Experimental) */
};
#ifdef GAME_TFU2
#define THIS_GAME TFU
#else
#define THIS_GAME LSD
#endif
static int shown(int i) { return (box[i].page < 0 || box[i].page == page) && (!box[i].only || box[i].only == THIS_GAME) && (!box[i].st || box[i].st == stab + 1); }
static void write_unlock(int on);
static void write_bots(int n);
static void write_gpu(const char *word);
static void write_logos(int skip);
static void write_debug(int on);
static void write_strap(int skip);
static void write_pointer(int hide);
static void write_help(int hide);
static void write_icons(int v);
static void save_menu(void);
static void write_overlay(void);
static void write_autopress(int on);
static void write_camera(int inv);
static void set_shape(int sh);
static void write_graphics(void);

/* ---- the settings: each a drop-down list (General, Graphics, Experimental, Debug) ---- */
static int og_unlock(void) { return unlock_sel; }        static void os_unlock(int v) { write_unlock(v); }
static int og_logo(void) { return logos_sel; }           static void os_logo(int v) { logos_sel = v; write_logos(v); }
static int og_dbg(void) { return !debug_sel; }           static void os_dbg(int v) { debug_sel = !v; write_debug(debug_sel); }
static int og_strap(void) { return strap_sel; }          static void os_strap(int v) { strap_sel = v; write_strap(v); }
static int og_ptr(void) { return ptrhide_sel; }          static void os_ptr(int v) { ptrhide_sel = v; write_pointer(v); }
static int og_bots(void) { return bots_sel; }            static void os_bots(int v) { bots_sel = v; write_bots(v); }
static int og_help(void) { return help_sel; }            static void os_help(int v) { help_sel = v; write_help(v); }
static int og_icons(void) { return icons_sel; }          static void os_icons(int v) { icons_sel = v; write_icons(v); }
static int og_menu(void) { return !menu_sel; }           static void os_menu(int v) { menu_sel = !v; save_menu(); }
static int og_gpu(void) { return gpu_sel; }
static int card_sel;                      /* the card that drew last (1 Intel, 2 NVIDIA or AMD; 0 not known): kept for going back to Direct3D */
static void os_gpu(int v) { gpu_sel = v; gpu_crashed = 0; write_gpu(v == 0 ? "off" : v == 1 ? "intel" : "on"); if (v && v != card_sel) { card_sel = v; save_menu(); } }
/* Renderer: what draws the game - Direct3D 11 on a graphics card ("Drawn by" says which), or the port's own drawing on the
   CPU. The same setting as "Drawn by" (native_gpu.txt), so the two always agree. */
static int first_card(void)               /* none chosen before: the Intel chip if there is one (the careful choice), else the other */
{
    DISPLAY_DEVICEW d;
    for (DWORD i = 0; d.cb = sizeof d, EnumDisplayDevicesW(NULL, i, &d, 0); i++) if (wcsstr(d.DeviceString, L"Intel")) return 1;
    return 2;
}
static int vulkan_sel;                    /* TFU2: a card draws through Vulkan (an experiment), not Direct3D 11 (api= in native_graphics.txt) */
static int og_rend(void) { return gpu_sel == 0; }
static void os_rend(int v) { if (v != og_rend()) os_gpu(v ? 0 : card_sel ? card_sel : first_card()); }
static int og_rend3(void) { return gpu_sel == 0 ? 2 : vulkan_sel; }
static void os_rend3(int v) { if (v < 2 && v != vulkan_sel) { vulkan_sel = v; write_graphics(); } os_rend(v == 2); }
static int og_full(void) { return full_sel; }            static void os_full(int v) { full_sel = v; save_menu(); }
static int og_shape(void) { return shape_sel == 2; }     static void os_shape(int v) { set_shape(v ? 2 : 1); }
#define FPS_OF(sel) ((sel) == 3 ? 240 : (sel) == 2 ? 120 : (sel) == 1 ? 60 : 30)   /* fps60_sel: 0 30, 1 60, 2 120, 3 240 */
static int og_fps(void) { return fps60_sel; }            static void os_fps(int v) { fps60_sel = v; save_menu(); }
static int og_aa(void) { return aa_sel; }               static void os_aa(int v) { aa_sel = v; write_graphics(); }
static int og_aniso(void) { return aniso_sel; }         static void os_aniso(int v) { aniso_sel = v; write_graphics(); }
static int og_kbcam(void) { return kbcam_off; }          static void os_kbcam(int v) { kbcam_off = v; write_camera(caminv_sel); }
static int og_padcam(void) { return padcam_off; }        static void os_padcam(int v) { padcam_off = v; write_camera(caminv_sel); }
static int og_inv(void) { return caminv_sel; }           static void os_inv(int v) { caminv_sel = v; write_camera(v); }
static int og_ofps(void) { return !ov_fps; }             static void os_ofps(int v) { ov_fps = !v; write_overlay(); }
static int og_ocpu(void) { return !ov_cpu; }             static void os_ocpu(int v) { ov_cpu = !v; write_overlay(); }
static int og_ogpu(void) { return !ov_gpu; }             static void os_ogpu(int v) { ov_gpu = !v; write_overlay(); }
static int og_auto(void) { return !autopress_sel; }      static void os_auto(int v) { autopress_sel = !v; write_autopress(autopress_sel); }
/* TFU2, for finding faults: the processor cuts and turns away 3D triangles as before (TFU2_CPU_CUT), and the chip's
   thread works out every point alone (TFU2_ONE_DECODE) - both in native_menu.txt */
static int cpucut_sel, onedec_sel, cpulight_sel, nopose_sel, noshader_sel, nocin_sel;   /* nocin_sel: cutscene objects not smoothed (TFU2_NO_CINELEM) */   /* noshader_sel: the graphics card's general program for everything (TFU2_NO_SPEC, TFU2_NO_FASTPS) */   /* nopose_sel: characters' animation not smoothed (TFU2_NO_POSE) */           /* cpulight_sel: the processor lights every point (TFU2_CPU_LIGHT) */
static int og_cut(void) { return cpucut_sel; }           static void os_cut(int v) { cpucut_sel = v; save_menu(); }
static int og_dec(void) { return onedec_sel; }           static void os_dec(int v) { onedec_sel = v; save_menu(); }
static int og_lit(void) { return cpulight_sel; }         static void os_lit(int v) { cpulight_sel = v; save_menu(); }
static int og_pose(void) { return nopose_sel; }          static void os_pose(int v) { nopose_sel = v; save_menu(); }
static int og_shd(void) { return noshader_sel; }         static void os_shd(int v) { noshader_sel = v; save_menu(); }
static int og_cin(void) { return nocin_sel; }            static void os_cin(int v) { nocin_sel = v; save_menu(); }
static int motion_sel;                    /* TFU2, Vulkan: the picture shows how everything moves (TFU2_SHOW_MOTION) */
static int og_mot(void) { return motion_sel; }           static void os_mot(int v) { motion_sel = v; save_menu(); }
/* TFU2's cheats (native_cheats.txt): each opens something without earning it; all off by default */
enum { CH_N = 8 };
#ifdef GAME_TFU2
static const char *const ch_name[CH_N] = {"costumes", "crystals", "powers", "levels", "unleashed", "cheats", "help", "multiplayer"};
#else                                     /* Lightsaber Duels (native_unlock.txt): the groups of the game's own list of things to unlock */
static const char *const ch_name[CH_N] = {"characters", "costumes", "arenas", "story", "challenges", "movies", "extras", ""};
#endif
static int ch_sel[CH_N];
static void write_cheats(void);
#define CHEAT(i) static int og_ch##i(void) { return ch_sel[i]; } static void os_ch##i(int v) { ch_sel[i] = v; write_cheats(); }
CHEAT(0) CHEAT(1) CHEAT(2) CHEAT(3) CHEAT(4) CHEAT(5) CHEAT(6) CHEAT(7)
/* tab: 1 General, 2 Graphics, 3 Debug, 4 Experimental, 5 Cheats (stab + 1); only: one game (0: both); the lists' order is the order on the page */
static const struct { int tab, only; const wchar_t *label; int n; const wchar_t *ch[7]; int (*get)(void); void (*set)(int); } opts[] = {
    {5, LSD, L"Everything unlocked", 2, {L"Off", L"On"}, og_unlock, os_unlock},
    {5, LSD, L"All characters", 2, {L"Off", L"On"}, og_ch0, os_ch0},
    {5, LSD, L"All costumes", 2, {L"Off", L"On"}, og_ch1, os_ch1},
    {5, LSD, L"All arenas", 2, {L"Off", L"On"}, og_ch2, os_ch2},
    {5, LSD, L"All campaign chapters", 2, {L"Off", L"On"}, og_ch3, os_ch3},
    {5, LSD, L"All challenges and trials", 2, {L"Off", L"On"}, og_ch4, os_ch4},
    {5, LSD, L"All movies", 2, {L"Off", L"On"}, og_ch5, os_ch5},
    {5, LSD, L"All other extras  (concept art and more)", 2, {L"Off", L"On"}, og_ch6, os_ch6},
    {1, TFU, L"Company logos at the start", 2, {L"Play", L"Skip"}, og_logo, os_logo},
    {1, TFU, L"Debug menu  (Back + Start)", 2, {L"On", L"Off"}, og_dbg, os_dbg},
    {1, TFU, L"Wii strap screen at the start", 2, {L"Show", L"Skip"}, og_strap, os_strap},
    {1, TFU, L"Wii pointer while playing", 2, {L"Show", L"Hide"}, og_ptr, os_ptr},
    {1, 0, L"Help bar in the game", 2, {L"Show", L"Hide"}, og_help, os_help},
    {1, LSD, L"Button symbols", 4, {L"Automatic", L"Xbox", L"PlayStation", L"Wii (original)"}, og_icons, os_icons},
    {1, 0, L"This launcher at every start", 2, {L"Show", L"Skip"}, og_menu, os_menu},
    {2, 0, L"Renderer", 3, {L"Direct3D 11", L"Vulkan (Experimental)", L"Software (CPU)"}, og_rend3, os_rend3},
    {2, 0, L"Drawn by", 3, {L"CPU", L"Intel graphics", L"NVIDIA / AMD"}, og_gpu, os_gpu},
    {2, 0, L"Screen", 2, {L"Window", L"Full screen"}, og_full, os_full},
    {2, 0, L"Aspect Ratio", 2, {L"4:3", L"16:9"}, og_shape, os_shape},
    {2, TFU, L"Frame Rate", 4, {L"30 (Default)", L"60 FPS (Recommended)", L"120 (Experimental)", L"240 (Experimental)"}, og_fps, os_fps},
    {2, 0, L"Anti-Aliasing", 7, {L"None", L"FXAA", L"SMAA", L"MSAA 2x", L"MSAA 4x", L"MSAA 8x", L"TAA (Experimental)"}, og_aa, os_aa},
    {2, 0, L"Anisotropic filtering", 3, {L"4x", L"8x", L"16x"}, og_aniso, os_aniso},
    {4, TFU, L"Keyboard and mouse camera", 2, {L"New", L"Original"}, og_kbcam, os_kbcam},
    {4, TFU, L"Controller camera", 2, {L"New", L"Original"}, og_padcam, os_padcam},
    {4, TFU, L"Camera up / down  (new cameras)", 2, {L"Normal", L"Inverted"}, og_inv, os_inv},
    {4, TFU, L"Duel bots in multiplayer", 4, {L"None", L"1", L"2", L"3"}, og_bots, os_bots},
    {5, TFU, L"All costumes", 2, {L"Off", L"On"}, og_ch0, os_ch0},
    {5, TFU, L"All lightsaber crystals", 2, {L"Off", L"On"}, og_ch1, os_ch1},
    {5, TFU, L"All Force upgrades, and points for them", 2, {L"Off", L"On"}, og_ch2, os_ch2},
    {5, TFU, L"All levels in Replay Level", 2, {L"Off", L"On"}, og_ch3, os_ch3},
    {5, TFU, L"Unleashed difficulty", 2, {L"Off", L"On"}, og_ch4, os_ch4},
    {5, TFU, L"All cheats in the game's Cheats menu", 2, {L"Off", L"On"}, og_ch5, os_ch5},
    {5, TFU, L"All pages in Help", 2, {L"Off", L"On"}, og_ch6, os_ch6},
    {5, TFU, L"Multiplayer characters and arenas", 2, {L"Off", L"On"}, og_ch7, os_ch7},
    {3, 0, L"Overlay: frame rate", 2, {L"Show", L"Hide"}, og_ofps, os_ofps},
    {3, 0, L"Overlay: CPU utilisation", 2, {L"Show", L"Hide"}, og_ocpu, os_ocpu},
    {3, 0, L"Overlay: GPU utilisation", 2, {L"Show", L"Hide"}, og_ogpu, os_ogpu},
    {3, TFU, L"Auto press  (testing)", 2, {L"On", L"Off"}, og_auto, os_auto},
    {3, 0, L"3D triangles cut and culled by", 2, {L"Graphics card", L"CPU (old way)"}, og_cut, os_cut},
    {3, 0, L"Vertex helper threads", 2, {L"On", L"Off"}, og_dec, os_dec},
    {3, 0, L"Lighting worked out by", 2, {L"Graphics card", L"CPU (old way)"}, og_lit, os_lit},
    {3, TFU, L"Character animation smoothing", 2, {L"On", L"Off"}, og_pose, os_pose},
    {3, 0, L"Graphics card shader speed-ups", 2, {L"On", L"Off"}, og_shd, os_shd},
    {3, TFU, L"Cutscene object smoothing", 2, {L"On", L"Off"}, og_cin, os_cin},
    {3, 0, L"Motion vectors (Vulkan)", 2, {L"Hide", L"Show"}, og_mot, os_mot},
};
#define OPT_N ((int)(sizeof opts / sizeof opts[0]))
#define OPT_COLX 370                                     /* the second column, from MX */
#define OPT_W 330
#define OPT_ROW 72                                       /* a label, then its box under it */
#define OPT_Y0 150
#define OPT_ROWH 28                                      /* a row of an open list */
static int od_open = -1, od_hot = -1;                    /* the open list (an index in opts), the item under the mouse or the controller */
/* Where everything is on the settings page: the lists fill two columns, row by row, after what comes first on their tab
   (Graphics: Render Resolution). The old buttons for each choice aren't shown any more. */
static void layout(void)
{
    static const int old[] = {B_GPU0, B_GPU1, B_GPU2, B_WIN, B_FULL, B_SH0, B_SH1, B_SH2, B_UN1, B_UN0, B_BOT0, B_BOT1, B_BOT2, B_BOT3,
                              B_LOGO0, B_LOGO1, B_HELP0, B_HELP1, B_DBG0, B_DBG1, B_MENU0, B_MENU1, B_FPS30, B_FPS60, B_STRAP0, B_STRAP1,
                              B_OFPS0, B_OFPS1, B_OCPU0, B_OCPU1, B_OGPU0, B_OGPU1, B_AUTO0, B_AUTO1, B_CAM0, B_CAM1, B_PTR0, B_PTR1};
    for (unsigned i = 0; i < sizeof old / sizeof old[0]; i++) box[old[i]].page = 9;   /* (no such page) */
    if (THIS_GAME == TFU) {                               /* five tabs in a row */
        static const int row[5] = {B_STAB0, B_STAB1, B_STAB3, B_STAB4, B_STAB2};
        for (int i = 0; i < 5; i++) { box[row[i]].x = MX + 140 * i; box[row[i]].w = 132; }
    } else { box[B_STAB4].x = MX + 336; box[B_STAB4].w = 160; box[B_STAB2].x = MX + 504; }   /* four: General, Graphics, Cheats, Debug */
    int slot[6] = {0, 0, 1, 0, 0, 0};                   /* per tab (1..5): the first free place */
    box[B_RES].x = MX; box[B_RES].y = OPT_Y0 + 24; box[B_RES].w = OPT_W; box[B_RES].h = 36;
    for (int i = 0; i < OPT_N && i < OPT_MAX; i++) {
        const int b = B_O0 + i, k = slot[opts[i].tab];
        box[b].page = 1; box[b].only = opts[i].only; box[b].st = opts[i].tab;
        box[b].x = MX + (k & 1) * OPT_COLX; box[b].y = OPT_Y0 + (k / 2) * OPT_ROW + 24; box[b].w = OPT_W; box[b].h = 36;
        if (!opts[i].only || opts[i].only == THIS_GAME) slot[opts[i].tab]++;
    }
    for (int i = OPT_N; i < OPT_MAX; i++) box[B_O0 + i].page = 9;
}
static int opt_rows(int tab)                             /* how many rows of lists a tab has, for this game */
{
    int n = 0;
    for (int i = 0; i < OPT_N; i++) if (opts[i].tab == tab && (!opts[i].only || opts[i].only == THIS_GAME)) n++;
    return (n + 1) / 2;
}
static int stab_button(void) { return stab == 0 ? B_STAB0 : stab == 1 ? B_STAB1 : stab == 2 ? B_STAB2 : stab == 3 ? B_STAB3 : B_STAB4; }
/* the open list: under its box, or over it near the bottom of the window */
static void od_rect(int *x, int *y, int *w, int *h)
{
    const int b = B_O0 + od_open, n = opts[od_open].n;
    *x = box[b].x; *w = box[b].w; *h = n * OPT_ROWH + 8;
    *y = box[b].y + box[b].h + 2;
    if (*y + *h > H0 - 70) *y = box[b].y - 2 - *h;
}
static int od_item_at(int px, int py)                     /* (window pixels) */
{
    if (od_open < 0) return -1;
    int x, y, w, h;
    od_rect(&x, &y, &w, &h);
    const int lx = MulDiv(px, 96, dpi) - x, ly = MulDiv(py, 96, dpi) - y - 4;
    if (lx < 0 || lx >= w || ly < 0) return -1;
    const int i = ly / OPT_ROWH;
    return i < opts[od_open].n ? i : -1;
}
static void od_pick(int i)
{
    const int o = od_open;
    od_open = -1;
    if (o < 0) return;
    if (i >= 0 && i < opts[o].n) opts[o].set(i);
    focus = B_O0 + o;
}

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
   The defaults here are the game's (dol2c.py, bind_default). The controller's are laid out like a modern PlayStation action game:
   Square strike, Triangle Force strike, Circle (and Cross) dodge, L1 block, R1 hold the Force, L2 grab, R2 Force push, R3 thrust. */
enum { C_UP, C_DOWN, C_LEFT, C_RIGHT, C_OK, C_BACK, C_ONE, C_TWO, C_PLUS, C_MINUS, C_HOME,
       C_STRIKE, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST, C_BLOCK, C_FSTRIKE, C_PUSH, C_GRAB, C_FORCE, C_DODGE,
       C_Q_UP, C_Q_DOWN, C_Q_LEFT, C_Q_RIGHT, C_Q_SHAKE, C_N };
enum { P_LT = 17, P_RT, P_N };
static const struct { const char *id; BYTE def[4]; } acts[C_N] = {
    {"move_up", {'W', 0, 0, 0}}, {"move_down", {'S', 0, 0, 0}}, {"move_left", {'A', 0, 0, 0}}, {"move_right", {'D', 0, 0, 0}},
    {"ok", {0x0D, 0x20, 13, 0}}, {"back", {0x1B, 0x08, 14, 0}}, {"one", {'1', 0, 15, 0}}, {"two", {'4', 0, 16, 0}},
    {"plus", {0xBB, 0x6B, 5, 0}}, {"minus", {0xBD, 0x6D, 6, 0}}, {"home", {'H', 0, 11, 0}},
    {"strike", {0, 0, 15, 0}}, {"swing_left", {'X', 0, 0, 0}}, {"swing_right", {'C', 0, 0, 0}}, {"swing_up", {'T', 0, 0, 0}},
    {"swing_down", {'G', 0, 0, 0}}, {"thrust", {'R', 0, 8, 0}}, {"block", {'Z', 0, 9, 0}}, {"force_strike", {'F', 0, 16, 0}},
    {"force_push", {'2', 'Q', P_RT, 0}}, {"grab", {'3', 'E', P_LT, 0}}, {"force_hold", {0x11, 0, 10, 0}}, {"dodge", {0, 0, 14, 0}},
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
    static const wchar_t *const ps[P_N] = {L"", L"D-pad up", L"D-pad down", L"D-pad left", L"D-pad right", L"Options", L"Create", L"L3", L"R3",
                                           L"L1", L"R1", L"PS", L"Touchpad", L"Cross", L"Circle", L"Square", L"Triangle", L"L2", L"R2"};
    return p > 0 && p < P_N ? (icons_sel == 2 ? ps : n)[p] : L"";   /* (Button symbols: PlayStation) */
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
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: it says whether your graphics card draws the game.\noff = the processor draws.\nintel = the Intel graphics chip draws, in twice the size each way. The NVIDIA or AMD card is not used.\non = the NVIDIA or AMD card draws, in up to eight times the size: only for a PC whose graphics driver is stable.\n", word, G_TITLE);
    write_text(L"native_gpu.txt", t);
}

static void write_cheats(void)
{
    char t[900] = "";
#ifndef GAME_TFU2
    unlock_sel = 1;                                       /* the first word: any of them (an older version of the game reads only that) */
    int any = 0;
    for (int i = 0; i < CH_N; i++) if (ch_name[i][0]) { any |= ch_sel[i]; unlock_sel &= ch_sel[i]; }
    strcpy(t, any ? "on\n\n" : "off\n\n");
#endif
    for (int i = 0; i < CH_N; i++) if (ch_name[i][0]) { strcat(t, ch_name[i]); strcat(t, ch_sel[i] ? "=on\n" : "=off\n"); }
#ifdef GAME_TFU2
    strcat(t, "\nThis file belongs to TFU2 PC (the launcher's Settings, Cheats): on = open without earning it.\n");
    write_text(L"native_cheats.txt", t);
#else
    strcat(t, "\nThis file belongs to Lightsaber Duels PC (the launcher's Settings, Cheats): on = open without earning it.\n"
              "The first word: off = none of them, whatever the lines say.\n");
    write_text(L"native_unlock.txt", t);
#endif
}

static void write_unlock(int on)                          /* (Lightsaber Duels: all of them at once) */
{
    for (int i = 0; i < CH_N; i++) ch_sel[i] = on;
    write_cheats();
}

static void write_bots(int n)             /* the first line only: the character: line and the rest stay */
{
    static char b[4096], t[4200];
    const char *rest = "\ncharacter: random\n";
    if (read_text(L"native_bots.txt", b, sizeof b) && b[0]) { char *nl = strchr(b, '\n'); rest = nl ? nl : "\n"; }
    snprintf(t, sizeof t, "%d%s", n, rest);
    write_text(L"native_bots.txt", t);
}

static void write_debug(int on)
{
    char t[500];
    snprintf(t, sizeof t, "%s\n\nThe first word switches it: on = TFU2's developer menus (Tweak, Cheats, Select Level) are shown, off = the retail menus.\nWith a controller, Back + Start together open the developer menu (the Wii's 1 button).\n", on ? "on" : "off");
    write_text(L"native_debug.txt", t);
}

static void write_strap(int skip)
{
    char t[400];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: skip = the Wii Remote strap screen at the start is left out;\nshow = it stays until you press A.\n", skip ? "skip" : "show", G_TITLE);
    write_text(L"native_strap.txt", t);
}

static void write_overlay(void)
{
    char t[500];
    snprintf(t, sizeof t, "fps=%s\ncpu=%s\ngpu=%s\n\nThis file belongs to %ls: what F3 shows in the top left corner of the game:\n"
             "the frame rate, the CPU's use (all of it, and the game's share) and the graphics card's use. hide = left out.\n",
             ov_fps ? "show" : "hide", ov_cpu ? "show" : "hide", ov_gpu ? "show" : "hide", G_TITLE);
    write_text(L"native_overlay.txt", t);
}

static void write_pointer(int hide)
{
    char t[500];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: hide = while you play (not in menus), the Wii Remote's pointer isn't drawn,\n"
             "except while you grip something with the Force or aim Mind Trick; show = as the game draws it.\n", hide ? "hide" : "show", G_TITLE);
    write_text(L"native_pointer.txt", t);
}

static void write_camera(int inv)
{
    char t[700];
    snprintf(t, sizeof t, "invert=%s\nkbcam=%s\npadcam=%s\n\nThis file belongs to %ls: the story camera. invert: off = mouse up or the right stick up\n"
             "looks up; on = they look down (as a flight stick). kbcam / padcam: on = the port's own camera (up and down, collision) with\n"
             "the keyboard and mouse / a controller; off = the game's original camera.\n",
             inv ? "on" : "off", kbcam_off ? "off" : "on", padcam_off ? "off" : "on", G_TITLE);
    write_text(L"native_camera.txt", t);
}

static void write_graphics(void)
{
    static const char *aa[7] = {"none", "fxaa", "smaa", "msaa2", "msaa4", "msaa8", "taa"};
    char t[1000];
    snprintf(t, sizeof t, "aa=%s\naniso=%d\napi=%s\n\nThis file belongs to %ls (only with the graphics card drawing, not the CPU).\n"
             "aa: none, fxaa, smaa (smoothing of the finished picture), msaa2, msaa4, msaa8 (several samples per pixel: the\n"
             "smoothest edges, the most work for the card)%s. aniso: 4, 8 or 16 - how sharp textures stay when seen at an angle.\n"
             "api: d3d11, or vulkan (an experiment; Direct3D 11 draws if this PC can't do it).\n",
             aa[aa_sel < 0 || aa_sel > 6 ? 0 : aa_sel], aniso_sel == 0 ? 4 : aniso_sel == 1 ? 8 : 16, vulkan_sel ? "vulkan" : "d3d11", G_TITLE,
             ", taa (smoothed over several pictures)");
    write_text(L"native_graphics.txt", t);
}

static void write_autopress(int on)
{
    char t[600];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: on = when nobody has pressed anything for 3 seconds, the game presses buttons\n"
             "by itself (as player 1) and replays the way through the menus it learned - for testing; off = never (normal play).\n",
             on ? "on" : "off", G_TITLE);
    write_text(L"native_autopress.txt", t);
}

static void write_help(int hide)
{
    char t[400];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: hide = the help bar at the bottom of the game (which keys and buttons do what)\nis never shown; show = it comes up by itself as before. F1 in the game still switches it.\n", hide ? "hide" : "show", G_TITLE);
    write_text(L"native_help.txt", t);
}

static const char *const icon_word[4] = {"auto", "xbox", "playstation", "wii"};
static void write_icons(int v)
{
    char t[600];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: the button symbols the game shows.\nauto = they follow the controller you use; xbox = A, B, X, Y;\n"
             "playstation = Cross, Circle, Square, Triangle; wii = the game's own pictures of the Wii Remote and Nunchuk.\n", icon_word[v < 0 || v > 3 ? 0 : v], G_TITLE);
    write_text(L"native_icons.txt", t);
}

static void write_logos(int skip)
{
    char t[400];
    snprintf(t, sizeof t, "%s\n\nThis file belongs to %ls: skip = the LucasArts and Red Fly logo videos at the start are left out,\nplay = they play as on the Wii.\n", skip ? "skip" : "play", G_TITLE);
    write_text(L"native_logos.txt", t);
}

static void save_menu(void)
{
    char t[200];
    snprintf(t, sizeof t, "full=%d\nshape=%d\nlog=%d\nres=%dx%d\nmenu=%d\nfps=%d\ncpucut=%d\nonedecode=%d\ncpulight=%d\nnopose=%d\nnoshader=%d\nnocin=%d\nmotion=%d\ncard=%d\n", full_sel, shape_sel, log_sel, RES[res_sel].w, RES[res_sel].h,
             menu_sel, FPS_OF(fps60_sel), cpucut_sel, onedec_sel, cpulight_sel, nopose_sel, noshader_sel, nocin_sel, motion_sel, card_sel);
    write_text(L"native_menu.txt", t);
}

static void load_settings(void)
{
    char b[600];
    shape_sel = res_sel < RES_WIDE ? 2 : 1;
    read_text(L"native_gpu.txt", b, sizeof b);
    gpu_sel = !strncmp(b, "intel", 5) ? 1 : !strncmp(b, "on", 2) ? 2 : 0;
    gpu_crashed = !strncmp(b, "off (", 5);
#ifdef GAME_TFU2
    const int have = read_text(L"native_cheats.txt", b, sizeof b), dflt = 0;
#else                                                     /* no file yet, or "on" alone (before there were groups): everything */
    const int have = read_text(L"native_unlock.txt", b, sizeof b) && !((b[0] | 32) == 'o' && (b[1] | 32) == 'f'), dflt = have || !b[0];
    unlock_sel = 1;
#endif
    for (int i = 0; i < CH_N; i++) {                      /* (each at the start of a line) */
        char k[32]; const int l = snprintf(k, sizeof k, "%s=", ch_name[i]);
        const char *p = have && l > 1 ? b : NULL;
        while (p && (p = strstr(p, k)) && p != b && p[-1] != '\n') p += l;
        ch_sel[i] = p ? p[l] == 'o' && p[l + 1] == 'n' : dflt;
        if (l > 1) unlock_sel &= ch_sel[i];
    }
    bots_sel = read_text(L"native_bots.txt", b, sizeof b) && b[0] >= '0' && b[0] <= '3' ? b[0] - '0' : THIS_GAME == TFU ? 0 : 1;   /* TFU2: none
                                                                                              unless asked (a bot is Wii Remote 2, and the story listens to it) */
    logos_sel = !(read_text(L"native_logos.txt", b, sizeof b) && !strncmp(b, "play", 4));   /* skipped unless asked for */
    help_sel = read_text(L"native_help.txt", b, sizeof b) && !strncmp(b, "hide", 4);
    icons_sel = 0;                                        /* no file: automatic */
    if (THIS_GAME == LSD && read_text(L"native_icons.txt", b, sizeof b))
        for (int i = 1; i < 4; i++) if (!strncmp(b, icon_word[i], strlen(icon_word[i]))) icons_sel = i;
    strap_sel = read_text(L"native_strap.txt", b, sizeof b) && !strncmp(b, "skip", 4);
    debug_sel = read_text(L"native_debug.txt", b, sizeof b) && !strncmp(b, "on", 2);
    autopress_sel = read_text(L"native_autopress.txt", b, sizeof b) && !strncmp(b, "on", 2);
    caminv_sel = read_text(L"native_camera.txt", b, sizeof b) && strstr(b, "invert=on") != NULL;
    kbcam_off = strstr(b, "kbcam=off") != NULL;
    padcam_off = strstr(b, "padcam=off") != NULL;
    aa_sel = 0; aniso_sel = 2; vulkan_sel = 0;
    if (read_text(L"native_graphics.txt", b, sizeof b)) {
        static const char *aa[7] = {"none", "fxaa", "smaa", "msaa2", "msaa4", "msaa8", "taa"};
        const char *p = strstr(b, "aa=");
        if (p) for (int i = 0; i < 7; i++) if (!strncmp(p + 3, aa[i], strlen(aa[i]))) aa_sel = i;
        p = strstr(b, "aniso=");
        if (p) aniso_sel = atoi(p + 6) == 4 ? 0 : atoi(p + 6) == 8 ? 1 : 2;
        vulkan_sel = strstr(b, "api=vulkan") != NULL && strstr(b, "api=vulkan") < strstr(b, "This file");
    }
    ptrhide_sel = !(read_text(L"native_pointer.txt", b, sizeof b) && !strncmp(b, "show", 4));   /* hidden unless chosen otherwise */
    if (read_text(L"native_overlay.txt", b, sizeof b)) {
        ov_fps = !strstr(b, "fps=hide"); ov_cpu = !strstr(b, "cpu=hide"); ov_gpu = !strstr(b, "gpu=hide");
    }
    if (read_text(L"native_menu.txt", b, sizeof b)) {
        const char *p = strstr(b, "full=");
        if (p) full_sel = p[5] == '1';
        p = strstr(b, "shape=");
        if (p && p[6] >= '0' && p[6] <= '2') shape_sel = p[6] - '0';
        p = strstr(b, "log=");
        if (p) log_sel = p[4] == '1';
        p = strstr(b, "fps=");
        fps60_sel = 0;
        if (p) { const int v = atoi(p + 4); fps60_sel = v == 240 ? 3 : v == 120 ? 2 : v == 60 ? 1 : 0; }
        p = strstr(b, "menu=");
        if (p) menu_sel = p[5] != '0';
        p = strstr(b, "cpucut=");
        cpucut_sel = p && p[7] == '1';
        p = strstr(b, "onedecode=");
        onedec_sel = p && p[10] == '1';
        p = strstr(b, "cpulight=");
        cpulight_sel = p && p[9] == '1';
        p = strstr(b, "nopose=");
        nopose_sel = p && p[7] == '1';
        p = strstr(b, "noshader=");
        noshader_sel = p && p[9] == '1';
        p = strstr(b, "nocin=");
        nocin_sel = p && p[6] == '1';
        p = strstr(b, "motion=");
        motion_sel = p && p[7] == '1';
        p = strstr(b, "card=");
        card_sel = p && (p[5] == '1' || p[5] == '2') ? p[5] - '0' : 0;
        p = strstr(b, "res=");
        int w = 0, h = 0;
        if (p && sscanf(p + 4, "%dx%d", &w, &h) == 2)
            for (int i = 0; i < RES_N; i++) if (RES[i].w == w && RES[i].h == h) res_sel = i;
    }
    if (gpu_sel) card_sel = gpu_sel;                      /* (the one drawing now) */
    shape_sel = res_sel < RES_WIDE ? 2 : 1;                /* ("as the game" is gone: the resolution says which) */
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
    /* Opened by launcher.py (testing from the repository): the game is built there, with its translator */
    wchar_t own[1100];
    const DWORD on = GetEnvironmentVariableW(L"NATIVE_BUILD_DIR", own, 1100);
    const int repo = on && on < 1100;
    if (repo) { _snwprintf(p, 1200, L"%ls\\" G_NATIVE, own); p[1199] = 0; }
    else in_dir(p, 1200, G_NATIVE);
    built = GetFileAttributesExW(p, GetFileExInfoStandard, &exe) != 0;
    built_when[0] = 0;
    if (built) file_time_text(&exe.ftLastWriteTime, built_when, 64);
    if (repo) { _snwprintf(p, 1200, L"%ls\\dol2c.py", own); p[1199] = 0; }
    else in_dir(p, 1200, G_UPDATE L"\\dol2c.py");
    update_waiting = GetFileAttributesExW(p, GetFileExInfoStandard, &up) && (!built || CompareFileTime(&up.ftLastWriteTime, &exe.ftLastWriteTime) > 0);
    version[0] = 0;
    int vok = 0;
    if (repo) {
        _snwprintf(p, 1200, L"%ls\\VERSION.txt", own); p[1199] = 0;
        FILE *f = _wfopen(p, L"rb");
        if (f) { size_t got = fread(v, 1, sizeof v - 1, f); v[got] = 0; fclose(f); vok = 1; }
    } else vok = read_text(G_UPDATE L"\\VERSION.txt", v, sizeof v);
    if (vok) {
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

/* Where the game is: disc_path.txt (beside this program, or where NATIVE_DISC_PATH_FILE says) names the folder with
   sys\main.dol, or the one with DATA in it. Without it, the game is here or in a DATA folder beside. */
static void disc_cfg(wchar_t *out, size_t n)
{
    DWORD k = GetEnvironmentVariableW(L"NATIVE_DISC_PATH_FILE", out, (DWORD)n);
    if (!k || k >= n) { _snwprintf(out, n, L"%ls\\disc_path.txt", dir); out[n - 1] = 0; }
}
static int game_in(const wchar_t *d, wchar_t *game_dir, size_t n)   /* 1: d (or d\DATA) has sys\main.dol */
{
    wchar_t p[1200];
    _snwprintf(p, 1200, L"%ls\\sys\\main.dol", d); p[1199] = 0;
    if (GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES) { _snwprintf(game_dir, n, L"%ls", d); game_dir[n - 1] = 0; return 1; }
    _snwprintf(p, 1200, L"%ls\\DATA\\sys\\main.dol", d); p[1199] = 0;
    if (GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES) { _snwprintf(game_dir, n, L"%ls\\DATA", d); game_dir[n - 1] = 0; return 1; }
    return 0;
}
static void load_disc_path(void)                          /* disc_path.txt, if it names a game: that is where it is */
{
    wchar_t cfg[1200], w[1100];
    char b[2400];
    disc_cfg(cfg, 1200);
    FILE *f = _wfopen(cfg, L"rb");
    if (!f) return;
    size_t got = fread(b, 1, sizeof b - 1, f);
    fclose(f);
    b[got] = 0;
    char *line = b + (got >= 3 && (unsigned char)b[0] == 0xEF && (unsigned char)b[1] == 0xBB && (unsigned char)b[2] == 0xBF ? 3 : 0);
    for (;;) {                                            /* the first line that isn't empty or a # note */
        while (*line == '\r' || *line == '\n' || *line == ' ' || *line == '\t') line++;
        if (*line != '#') break;
        while (*line && *line != '\n') line++;
    }
    char *end = line;
    while (*end && *end != '\r' && *end != '\n') end++;
    while (end > line && (end[-1] == ' ' || end[-1] == '"')) end--;
    if (*line == '"') line++;
    *end = 0;
    if (!*line || !MultiByteToWideChar(CP_UTF8, 0, line, -1, w, 1100)) return;
    game_in(w, base, 1100);
}
static void unpack_builder(void);
static void choose_folder(void)                           /* "Change...": pick the folder, write disc_path.txt */
{
    CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    BROWSEINFOW bi = {0};
    wchar_t name[MAX_PATH], path[MAX_PATH], game_dir[1100];
    bi.hwndOwner = wnd;
    bi.pszDisplayName = name;
    bi.lpszTitle = L"Where is the game? Pick the folder with sys\\main.dol in it, or the one with the DATA folder.";
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE;
    PIDLIST_ABSOLUTE id = SHBrowseForFolderW(&bi);
    if (!id) return;
    const BOOL ok = SHGetPathFromIDListW(id, path);
    CoTaskMemFree(id);
    if (!ok) return;
    if (!game_in(path, game_dir, 1100)) {
        MessageBoxW(wnd, L"There is no sys\\main.dol in that folder or in a DATA folder in it.\n"
                         L"Pick the folder of your extracted disc (in Dolphin: right-click the game > Properties > Filesystem >\n"
                         L"right-click the disc > Extract Entire Disc).", G_TITLE, MB_ICONWARNING);
        return;
    }
    char u[2400];
    wchar_t cfg[1200];
    if (!WideCharToMultiByte(CP_UTF8, 0, path, -1, u, sizeof u, NULL, NULL)) return;
    disc_cfg(cfg, 1200);
    FILE *f = _wfopen(cfg, L"wb");
    if (!f) { MessageBoxW(wnd, L"disc_path.txt couldn't be written.", G_TITLE, MB_ICONWARNING); return; }
    fprintf(f, "%s\n", u);
    fclose(f);
    wcscpy(base, game_dir);
    unpack_builder();
    reload();
}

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

static void game_env(void)                               /* the game reads these when it starts */
{
    wchar_t num[4], rs[32];
    SetEnvironmentVariableW(L"LSD_FULL", full_sel ? L"1" : NULL);
    _snwprintf(num, 4, L"%d", shape_sel);
    SetEnvironmentVariableW(L"LSD_SHAPE", num);
    _snwprintf(rs, 32, L"%dx%d", RES[res_sel].w, RES[res_sel].h); rs[31] = 0;
    SetEnvironmentVariableW(L"LSD_RES", rs);              /* Render Resolution */
    SetEnvironmentVariableW(L"LSD_FPS", fps60_sel == 3 ? L"240" : fps60_sel == 2 ? L"120" : fps60_sel ? L"60" : L"30");   /* Frame Rate */
    SetEnvironmentVariableW(L"TFU2_CPU_CUT", cpucut_sel ? L"1" : NULL);       /* Debug: the old ways, for finding faults */
    SetEnvironmentVariableW(L"TFU2_ONE_DECODE", onedec_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_CPU_LIGHT", cpulight_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_NO_POSE", nopose_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_NO_SPEC", noshader_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_NO_FASTPS", noshader_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_NO_CINELEM", nocin_sel ? L"1" : NULL);
    SetEnvironmentVariableW(L"TFU2_SHOW_MOTION", motion_sel ? L"1" : NULL);
}

static int start(void)                                   /* 1: the game is on its way */
{
    if (game_running()) return 0;
    wchar_t exe[1200], cmd[1400], own[1400];
    const DWORD ownn = GetEnvironmentVariableW(L"NATIVE_BUILDER_CMD", own, 1400);   /* opened by launcher.py: it plays (python launcher.py --play) */
    unpack_builder();
    in_dir(exe, 1200, G_UPDATE L"\\" G_BUILDER);
    if ((!ownn || ownn >= 1400) && GetFileAttributesW(exe) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(wnd, L"The builder (" G_UPDATE L"\\" G_BUILDER L") is missing. Download the exe again from the Releases page.", G_TITLE, MB_ICONWARNING);
        return 0;
    }
    game_env();
    if (ownn && ownn < 1400) wcscpy(cmd, own);
    else _snwprintf(cmd, 1400, L"\"%ls\" --play", exe);
    cmd[1399] = 0;
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi = {0};
    si.cb = sizeof si;
    if (!CreateProcessW(ownn && ownn < 1400 ? NULL : exe, cmd, NULL, NULL, FALSE, log_sel ? CREATE_NEW_CONSOLE : CREATE_NO_WINDOW, NULL, base, &si, &pi)) {
        MessageBoxW(wnd, L"Windows couldn't start " G_BUILDER L".", G_TITLE, MB_ICONWARNING);
        return 0;
    }
    CloseHandle(pi.hThread);
    game = pi.hProcess;
    game_code = 0;
    return 1;
}

/* For other launchers and front ends: runs the builder without the window, waits until it is done, and gives its exit
   code. --build only builds (its text goes to whoever started this exe); --play builds, plays, and comes back when the
   game is closed. If this exe is stopped, the builder and the game stop with it. */
static int run_and_wait(const wchar_t *what)
{
    wchar_t exe[1200], cmd[1400];
    in_dir(exe, 1200, G_UPDATE L"\\" G_BUILDER);
    game_env();                                          /* the same settings as LAUNCH (resolution and frame rate too) */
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
static void go_page(int p) { page = p; dd_open = 0; od_open = -1; cap_end(); reload(); if (focus >= 0 && !shown(focus)) focus = -1; }

static void set_shape(int sh)                             /* the aspect ratio: the nearest resolution of that shape */
{
    if ((sh == 2) != (res_sel < RES_WIDE)) {
        int best = -1;
        for (int i = sh == 2 ? 0 : RES_WIDE; i < (sh == 2 ? RES_WIDE : RES_N); i++)
            if (best < 0 || abs(RES[i].h - RES[res_sel].h) < abs(RES[best].h - RES[res_sel].h)) best = i;
        res_sel = best;
    }
    shape_sel = sh; save_menu();
}

static void click(int b)
{
    if (b >= B_O0 && b < B_O0 + OPT_N) {                  /* a setting's list: open (or close) it */
        dd_open = 0;
        if (od_open == b - B_O0) od_open = -1;
        else { od_open = b - B_O0; od_hot = opts[od_open].get(); }
        InvalidateRect(wnd, NULL, FALSE);
        return;
    }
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
    case B_UNLCHK: write_unlock(!unlock_sel); break;
    case B_GPU0: gpu_sel = 0; gpu_crashed = 0; write_gpu("off"); break;    /* the processor */
    case B_GPU1: gpu_sel = 1; gpu_crashed = 0; write_gpu("intel"); break;  /* the Intel graphics chip */
    case B_GPU2: gpu_sel = 2; gpu_crashed = 0; write_gpu("on"); break;     /* the NVIDIA or AMD card */
    case B_STAB0: case B_STAB1: case B_STAB2: case B_STAB3: case B_STAB4: stab = b == B_STAB4 ? 4 : b == B_STAB3 ? 3 : b == B_STAB2 ? 2 : b - B_STAB0; dd_open = 0; od_open = -1;
        if (focus >= 0 && !shown(focus)) focus = b; break;
    case B_OFPS0: case B_OFPS1: ov_fps = b == B_OFPS0; write_overlay(); break;
    case B_OCPU0: case B_OCPU1: ov_cpu = b == B_OCPU0; write_overlay(); break;
    case B_OGPU0: case B_OGPU1: ov_gpu = b == B_OGPU0; write_overlay(); break;
    case B_AUTO0: case B_AUTO1: autopress_sel = b == B_AUTO0; write_autopress(autopress_sel); break;
    case B_CAM0: case B_CAM1: caminv_sel = b == B_CAM1; write_camera(caminv_sel); break;
    case B_PTR0: case B_PTR1: ptrhide_sel = b == B_PTR1; write_pointer(ptrhide_sel); break;
    case B_LOC: choose_folder(); break;
    case B_WIN: full_sel = 0; save_menu(); break;
    case B_FULL: full_sel = 1; save_menu(); break;
    case B_SH0: case B_SH1: case B_SH2:                   /* the aspect ratio: the nearest resolution of that shape */
        if (b == B_SH0) break;
        if ((b == B_SH2) != (res_sel < RES_WIDE)) {
            int best = -1;
            for (int i = b == B_SH2 ? 0 : RES_WIDE; i < (b == B_SH2 ? RES_WIDE : RES_N); i++)
                if (best < 0 || abs(RES[i].h - RES[res_sel].h) < abs(RES[best].h - RES[res_sel].h)) best = i;
            res_sel = best;
        }
        shape_sel = b - B_SH0; save_menu(); break;
    case B_RES: dd_open = !dd_open; dd_hot = res_sel; od_open = -1; break;
    case B_UN1: write_unlock(1); break;
    case B_UN0: write_unlock(0); break;
    case B_BOT0: case B_BOT1: case B_BOT2: case B_BOT3: bots_sel = b - B_BOT0; write_bots(bots_sel); break;
    case B_LOGO0: case B_LOGO1: logos_sel = b == B_LOGO1; write_logos(logos_sel); break;   /* TFU2: the company logos */
    case B_HELP0: case B_HELP1: help_sel = b == B_HELP1; write_help(help_sel); break;
    case B_MENU0: case B_MENU1: menu_sel = b == B_MENU0; save_menu(); break;
    case B_FPS30: case B_FPS60: fps60_sel = b == B_FPS60; save_menu(); break;
    case B_STRAP0: case B_STRAP1: strap_sel = b == B_STRAP1; write_strap(strap_sel); break;
    case B_DBG0: case B_DBG1: debug_sel = b == B_DBG0; write_debug(debug_sel); break;   /* TFU2: the developer menu */
    }
    InvalidateRect(wnd, NULL, FALSE);
}

static int hit(int x, int y)
{
    layout();
    for (int i = 0; i < B_N; i++)
        if (shown(i) && x >= S(box[i].x) && x < S(box[i].x + box[i].w) && y >= S(box[i].y) && y < S(box[i].y + box[i].h)) return i;
    return -1;
}

/* The Render Resolution list: two columns (16:9, 4:3) under its box. */
#define DD_X (box[B_RES].x)
#define DD_Y (box[B_RES].y + box[B_RES].h + 4)
#define DD_ROW 26
#define DD_COLW 220
static int dd_rows(void) { return RES_N - RES_WIDE > RES_WIDE ? RES_N - RES_WIDE : RES_WIDE; }
static int dd_item_at(int x, int y)                     /* (window pixels) */
{
    const int lx = MulDiv(x, 96, dpi) - DD_X, ly = MulDiv(y, 96, dpi) - DD_Y - 30;
    if (lx < 0 || lx >= 2 * DD_COLW || ly < 0) return -1;
    const int col = lx / DD_COLW, row = ly / DD_ROW, n = col ? RES_N - RES_WIDE : RES_WIDE;
    return row < n ? (col ? RES_WIDE : 0) + row : -1;
}
static int dd_inside(int x, int y)
{
    const int lx = MulDiv(x, 96, dpi) - DD_X, ly = MulDiv(y, 96, dpi) - DD_Y;
    return lx >= 0 && lx < 2 * DD_COLW && ly >= 0 && ly < 30 + dd_rows() * DD_ROW + 8;
}
static void dd_pick(int i)
{
    if (i >= 0 && i < RES_N) { res_sel = i; shape_sel = i < RES_WIDE ? 2 : 1; save_menu(); }
    dd_open = 0; focus = B_RES;
}
static void dd_move(int dx, int dy)                       /* the arrows or the D-pad while the list is open */
{
    int i = dd_hot < 0 ? res_sel : dd_hot, col = i >= RES_WIDE, row = col ? i - RES_WIDE : i;
    if (dx) { col = !col; }
    row += dy;
    const int n = col ? RES_N - RES_WIDE : RES_WIDE;
    if (row < 0) row = 0;
    if (row >= n) row = n - 1;
    dd_hot = (col ? RES_WIDE : 0) + row;
}

/* A controller or the arrow keys: go to the nearest button that way. */
static void move_focus(int dx, int dy)
{
    if (dd_open) { pad_mode = 1; dd_move(dx, dy); InvalidateRect(wnd, NULL, FALSE); return; }
    if (od_open >= 0) {                                   /* up / down the open list */
        pad_mode = 1;
        int i = (od_hot < 0 ? opts[od_open].get() : od_hot) + dy;
        if (i < 0) i = 0;
        if (i >= opts[od_open].n) i = opts[od_open].n - 1;
        od_hot = i;
        InvalidateRect(wnd, NULL, FALSE);
        return;
    }
    pad_mode = 1;
    layout();
    if (focus < 0 || !shown(focus)) { focus = page == 0 ? B_PLAY : page == 1 ? stab_button() : B_TAB0; InvalidateRect(wnd, NULL, FALSE); return; }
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
    if (dd_open) { dd_pick(dd_hot); InvalidateRect(wnd, NULL, FALSE); return; }
    if (od_open >= 0) { od_pick(od_hot); InvalidateRect(wnd, NULL, FALSE); return; }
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
    /* where the game is, and right after it the button to change that */
    _snwprintf(s, 1399, L"Installed in %ls", base); s[1399] = 0;
    int pw = text_width(dc, s, 15, 400) + 2;
    if (pw > W0 - MX - 30 - 116) pw = W0 - MX - 30 - 116;
    text(dc, MX, 104, pw, 28, s, 15, 400, MID, DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_PATH_ELLIPSIS);
    box[B_LOC].x = MX + pw + 16;
    button(dc, B_LOC, L"Change...", 0, 13);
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

/* a drop-down's closed box: what is chosen, and the arrow */
static void dd_box(HDC dc, int b, const wchar_t *t, int open)
{
    const int over = hover == b || open;
    panel(dc, box[b].x, box[b].y, box[b].w, box[b].h, 6, over ? RGB(34, 44, 58) : RGB(20, 27, 37), over ? TEAL_LIGHT : RGB(58, 72, 90));
    text(dc, box[b].x + 14, box[b].y, box[b].w - 50, box[b].h, t, 15, 600, RGB(255, 255, 255), DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS);
    const int ax = box[b].x + box[b].w - 26, ay = box[b].y + box[b].h / 2;
    line(dc, ax - 6, ay - 3 + (open ? 6 : 0), ax, ay + 3 - (open ? 6 : 0), 2, MID);
    line(dc, ax, ay + 3 - (open ? 6 : 0), ax + 6, ay - 3 + (open ? 6 : 0), 2, MID);
    focus_ring(dc, b);
}

static void page_settings(HDC dc)
{
    static const wchar_t *tabs[5] = {L"General", L"Graphics", L"Debug", L"Experimental", L"Cheats"};
    static const int tb[5] = {B_STAB0, B_STAB1, B_STAB2, B_STAB3, B_STAB4};
    layout();
    text_f(dc, MX, 50, 600, 56, L"Settings", 34, 300, L"Segoe UI Light", RGB(240, 244, 250), DT_LEFT | DT_SINGLELINE);
    for (int i = 0; i < 5; i++) if (shown(tb[i])) button(dc, tb[i], tabs[i], stab == i, 14);
    for (int i = 0; i < OPT_N; i++) {                     /* this tab's lists */
        const int b = B_O0 + i;
        if (!shown(b)) continue;
        text(dc, box[b].x, box[b].y - 24, OPT_W, 22, opts[i].label, 14, 600, MID, DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS);
        const int v = opts[i].get();
        dd_box(dc, b, v >= 0 && v < opts[i].n ? opts[i].ch[v] : L"", od_open == i);
    }
    if (stab == 0) {                                      /* (General: only its lists) */
    } else if (stab == 1) {
        wchar_t r[64];
        ONE(MX, OPT_Y0, L"Render Resolution", 14, 600, MID);
        _snwprintf(r, 64, L"%d x %d   (%ls)", RES[res_sel].w, RES[res_sel].h, res_sel < RES_WIDE ? L"16:9" : L"4:3"); r[63] = 0;
        dd_box(dc, B_RES, r, dd_open);
        /* the notes that apply now, each on a line of its own */
        wchar_t n[900] = L"";
        if (gpu_crashed) wcscat(n, L"The last run stopped while the graphics card was drawing: the CPU draws now.\n");
        if (gpu_sel == 0) wcscat(n, L"The CPU draws in the Wii's own size: Render Resolution sets the window's size. Anti-Aliasing and Anisotropic filtering need the graphics card.\n");
        if (gpu_sel == 2) wcscat(n, L"NVIDIA / AMD: only with a stable graphics driver - a bad one can stop the whole PC.\n");
        if (gpu_sel && vulkan_sel) wcscat(n, L"Vulkan is new: if something looks wrong or runs badly, choose Direct3D 11. If this PC can't use Vulkan, the game uses Direct3D 11 by itself.\n"
                                               L"The first start with Vulkan builds what it needs, which can take a few minutes.\n");
        if (gpu_sel && aa_sel == 5) wcscat(n, L"MSAA 8x smooths edges best but costs the most: at a high Render Resolution it needs a strong card.\n");
        if (gpu_sel && aa_sel == 6) wcscat(n, L"TAA smooths edges over several pictures, and needs a strong graphics card (not an Intel chip). It is new: look for smearing or trails behind moving things.\n");
        text(dc, MX, OPT_Y0 + 4 * OPT_ROW, 700, 120, n, 12, 400, DIM, DT_LEFT | DT_WORDBREAK);
    } else if (stab == 2) {
        const int ty = OPT_Y0 + opt_rows(3) * OPT_ROW;        /* (under the lists, however many this game has) */
        const int none = !ov_fps && !ov_cpu && !ov_gpu;
        if (THIS_GAME == TFU) {                           /* (no room under them: beside the last one) */
            wchar_t n[400];
            _snwprintf(n, 400, L"%ls\n%ls%ls", none ? L"The overlay is all hidden: F3 does nothing." : L"F3 in the game shows or hides the overlay.",
                       autopress_sel ? L"Auto press on: the game plays itself through the menus.\n" : L"",
                       motion_sel ? gpu_sel && vulkan_sel ? L"Motion vectors: colour = moving, grey = still, purple = new or unknown." : L"Motion vectors need the Vulkan renderer (Graphics)." : L"");
            n[399] = 0;
            text(dc, MX + 370, ty - OPT_ROW + 2, 330, 64, n, 12, 400, DIM, DT_LEFT | DT_WORDBREAK);
        } else text(dc, MX, ty, 700, 80, none ? L"The overlay: press F3 in the game. All three hidden: F3 does nothing." :
             L"The overlay: press F3 in the game to show or hide it, in the top left corner. CPU and GPU give the whole PC's use, and the game's share in brackets."
             , 12, 400, DIM, DT_LEFT | DT_WORDBREAK);
    } else if (stab == 4) {
        text(dc, MX, OPT_Y0 + opt_rows(5) * OPT_ROW, 700, 80, THIS_GAME == LSD ?
             L"Each one opens something in the game without earning it. "
             L"Turned off again, you are back to what you had before you turned it on. What you earn while one is off stays yours. "
             L"Your save from before is kept in LightsaberDuelsPC_saves\\before_unlock." :
             L"Each one opens something in the game's menus without earning it. "
             L"Turned off again, you are back to what you have really unlocked - except crystals and Force upgrades: "
             L"once you open those screens, the game saves every crystal and the extra upgrade points.",
             12, 400, DIM, DT_LEFT | DT_WORDBREAK);
    } else {
        text(dc, MX, OPT_Y0 + opt_rows(4) * OPT_ROW, 700, 80,
             L"New: the port's own story camera - it looks up and down, keeps clear of walls and floors, and leaves cutscenes to the game. "
             L"Original: the game's own camera, as on the Wii (left and right only).\nCamera up / down applies to the new cameras.\n"
             L"Duel bots: computer players added to multiplayer duels.",
             12, 400, DIM, DT_LEFT | DT_WORDBREAK);
    }
    ONE(MX, 610, L"Changes are used at the next start.", 13, 400, DIM);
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
    if (tab == 3) ONE(MX, ROW_Y + r * ROW_H + 8, icons_sel == 2 ? L"Options is also \"press start\" on the title screen." : L"Start is also \"press start\" on the title screen.", 13, 400, DIM);
    button(dc, B_RESET, L"Reset all to defaults", 0, 14);
    const int pad_wait = cap_act >= 0 && cap_col >= 2;
    ONE(MX + 226, 508, pad_wait ? L"PlayStation pad: turn the mouse wheel to pick the button." : L"Click a box, then press. Right-click empties it.", 13, 400, MID);
    ONE(MX + 226, 528, cap_act >= 0 ? L"Esc: cancel    Del: empty" : tab == 0 ? (icons_sel == 2 ? L"Player 2 joins with Create + Options (keyboard: left click + Space)." : L"Player 2 joins with Back + Start (keyboard: left click + Space).") : L"In the game: F1 all keys, F7 picture shape, F9 sharpness, F11 full screen.", 13, 400, DIM);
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
    const int ps = HAS_CONTROLS && icons_sel == 2;                /* Button symbols: PlayStation */
    hint_round(dc, x, y, ps ? L"\x2715" : L"A", ps ? RGB(62, 98, 160) : RGB(84, 170, 70)); x += 26; x += hint_word(dc, x, y, L"Select") + 22;
    hint_round(dc, x, y, ps ? L"\x25CB" : L"B", ps ? RGB(176, 58, 66) : RGB(214, 60, 60)); x += 26; x += hint_word(dc, x, y, L"Back") + 22;
    x += hint_pill(dc, x, y, ps ? L"L1 R1" : L"LB RB") + 6; x += hint_word(dc, x, y, L"Page") + 22;
    x += hint_pill(dc, x, y, ps ? L"OPTIONS" : L"START") + 6; hint_word(dc, x, y, L"Launch");
}

static void od_paint(HDC dc)                            /* a setting's open list: drawn last, over everything */
{
    if (od_open < 0 || page != 1) return;
    int x, y, w, h;
    od_rect(&x, &y, &w, &h);
    panel(dc, x, y, w, h, 6, RGB(16, 22, 31), TEAL_LIGHT);
    const int cur = opts[od_open].get();
    for (int i = 0; i < opts[od_open].n; i++) {
        const int ry = y + 4 + i * OPT_ROWH;
        if (i == od_hot || i == cur) panel(dc, x + 4, ry, w - 8, OPT_ROWH - 2, 4, i == cur ? TEAL_DARK : RGB(34, 44, 58), i == od_hot ? TEAL_LIGHT : TEAL_DARK);
        text(dc, x + 14, ry, w - 28, OPT_ROWH - 2, opts[od_open].ch[i], 14, i == cur ? 600 : 400, i == cur || i == od_hot ? RGB(255, 255, 255) : MID,
             DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    }
}

static void dd_paint(HDC dc)                            /* the Render Resolution list: drawn last, over everything */
{
    od_paint(dc);
    if (dd_open && page == 1 && stab == 1) {
        const int h = 30 + dd_rows() * DD_ROW + 8;
        panel(dc, DD_X, DD_Y, 2 * DD_COLW, h, 6, RGB(16, 22, 31), TEAL_LIGHT);
        text(dc, DD_X + 14, DD_Y + 4, DD_COLW - 20, 24, L"16:9", 13, 600, TEAL_LIGHT, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
        text(dc, DD_X + DD_COLW + 14, DD_Y + 4, DD_COLW - 20, 24, L"4:3", 13, 600, TEAL_LIGHT, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
        for (int i = 0; i < RES_N; i++) {
            const int col = i >= RES_WIDE, row = col ? i - RES_WIDE : i;
            const int x = DD_X + 6 + col * DD_COLW, y = DD_Y + 30 + row * DD_ROW;
            wchar_t r[40];
            _snwprintf(r, 40, L"%d x %d", RES[i].w, RES[i].h); r[39] = 0;
            if (i == dd_hot || i == res_sel) panel(dc, x, y, DD_COLW - 12, DD_ROW - 2, 4, i == res_sel ? TEAL_DARK : RGB(34, 44, 58), i == dd_hot ? TEAL_LIGHT : TEAL_DARK);
            text(dc, x + 10, y, DD_COLW - 30, DD_ROW - 2, r, 14, i == res_sel ? 600 : 400, i == res_sel || i == dd_hot ? RGB(255, 255, 255) : MID,
                 DT_LEFT | DT_VCENTER | DT_SINGLELINE);
        }
    }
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
    dd_paint(dc);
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
    if (fresh & 0x2000) { pad_mode = 1; if (dd_open) dd_open = 0; else if (od_open >= 0) od_open = -1; else if (page) go_page(0); }   /* B */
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
        if (od_open >= 0) {                               /* a setting's list is open: only it */
            const int i = od_item_at((short)LOWORD(lp), (short)HIWORD(lp));
            if (i != od_hot || hover >= 0) { od_hot = i; hover = -1; pad_mode = 0; InvalidateRect(h, NULL, FALSE); }
            return 0;
        }
        if (dd_open) {                                    /* the list is open: only it */
            const int i = dd_item_at((short)LOWORD(lp), (short)HIWORD(lp));
            if (i != dd_hot || hover >= 0) { dd_hot = i; hover = -1; pad_mode = 0; InvalidateRect(h, NULL, FALSE); }
            return 0;
        }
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
        if (od_open >= 0) {                               /* a pick, or a click anywhere else: closes it */
            const int i = od_item_at((short)LOWORD(lp), (short)HIWORD(lp));
            if (i >= 0) od_pick(i); else od_open = -1;
            InvalidateRect(h, NULL, FALSE);
            return 0;
        }
        if (dd_open) {                                    /* a pick, or a click outside: closes it */
            const int x = (short)LOWORD(lp), y = (short)HIWORD(lp), i = dd_item_at(x, y);
            if (i >= 0) dd_pick(i);
            else if (!dd_inside(x, y)) dd_open = 0;
            InvalidateRect(h, NULL, FALSE);
            return 0;
        }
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
        else if (wp == VK_ESCAPE) { if (dd_open) dd_open = 0; else if (od_open >= 0) od_open = -1; else if (page) go_page(0); else DestroyWindow(h); }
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
    load_disc_path();                                     /* disc_path.txt says where, if it names a game */
    { wchar_t g[1100]; DWORD k = GetEnvironmentVariableW(L"NATIVE_GAME_DIR", g, 1100); if (k && k < 1100) wcscpy(base, g); }   /* (opened by launcher.py) */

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
    if (!menu_sel && !(args && args[0]) && !(GetAsyncKeyState(VK_SHIFT) & 0x8000) && start()) return 0;   /* "This launcher at every start: Skip"
                                                                                       (Shift held: the window all the same) */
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
