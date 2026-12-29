Star Wars: The Clone Wars - Lightsaber Duels - PC (a native PC version of the Wii game)

This is an unofficial fan project. No game files are included, and none will ever be provided. Bring your own copy.
- No game data is included.
- The port extracts nothing. You extract your disc once with Dolphin. The game's archives stay packed after that: the port
  reads them in place and never changes them.

HOW TO INSTALL: you only need LightsaberDuelsPC.exe and your own copy of the game.

1. Download LightsaberDuelsPC.exe from github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases (the latest
   release).
2. Extract your own disc with Dolphin: right-click the game > Properties > Filesystem > right-click the disc >
   Extract Entire Disc. You get a folder with sys\main.dol and files\ in it.
3. Put LightsaberDuelsPC.exe in that folder, or next to it if the folder is called DATA, and double-click it. The
   launcher window opens: press LAUNCH (or START on a controller).
4. Nothing else to install.
   Then the game's code is translated into PC code and LightsaberDuelsNative.exe is built. That takes several minutes
   the first time; afterwards it starts in seconds.

KEEPS LEARNING: when the game reaches code that wasn't translated yet, it runs it at once (a little slower) and notes it.
When you close the game, LightsaberDuelsPC.exe builds it in for the next time, so leave its window open until it is done.

PROCESSOR: it needs AVX2 and FMA (Intel Core from the 4th generation, 2013, on; AMD from 2015 on, and every Ryzen).

VERSION: the version is in VERSION.txt (LightsaberDuelsPC_update\VERSION.txt once it runs). CHANGELOG.txt says what
changed in each version. A newer LightsaberDuelsPC.exe puts its newer translator in by itself the next time you start it.

CONTROLS: keyboard and mouse (WASD move, left click strike, right click block), or an Xbox, PlayStation or Switch-style
controller. The game's prompts and the help bar show your keys or buttons. The console window lists every key when the
game starts. Some of them:
  Controller (Xbox / PlayStation), laid out like modern PlayStation action games:
    X / Square = strike              Y / Triangle = Force strike    B / Circle or A / Cross = dodge
    LB / L1 = block                  RB / R1 = hold the Force       right stick = strike that way
    LT / L2 = grab and throw         RT / R2 = Force push           right stick click / R3 = thrust
    Start / Options = pause, and "press start" on the title screen
  The launcher's Controls page changes every key and button. "Reset all to defaults" there gives this layout.
  TWO PLAYERS: whoever presses first is player 1. Player 2 joins with Back + Start (Create + Options) together on another
  controller, or left click + Space if the keyboard and mouse are free. Then choose Multiplayer in the menu.
  F1 = the help bar: by itself / always / never
  F3 = frame rate, and how busy the processor and graphics card are
  F5 = all lightsabers one colour (the colours are in native_sabers.txt)
  F7 = picture shape: as the game draws it / 4:3 / 16:9
  F11 or Alt+Enter = full screen

SETTINGS: the launcher has the picture settings (resolution, anti-aliasing, Direct3D 11 or Vulkan) and a Cheats page: what is
open without earning it. The first start with Vulkan takes several minutes longer. If it can't work, Direct3D 11 draws.

BUTTON SYMBOLS: Settings, General, Button symbols in the launcher: Xbox, PlayStation or the original Wii ones. Automatic
follows the controller you use.

BUTTON PICTURES (optional): the game draws its own button icons. To use other pictures, put 32-bit TGA files named
cus_button_a.tga, _b, _x, _y (and _aps, _bps, _xps, _yps for PlayStation) in a LightsaberDuelsPC_buttons folder.

FILES IT MAKES next to the game: LightsaberDuelsPC_update (the translator), LightsaberDuelsPC_recomp and
LightsaberDuelsPC_build (the translated code and the build), LightsaberDuelsNative.exe, LightsaberDuelsPC_saves,
native_*.txt (settings and reports; native_report.txt says what happened in the last run). The game files themselves
are never changed.

CREDITS: the launcher window's look (side bar, LAUNCH button, controller hints), the release layout (one exe to download, README.txt, CHANGELOG.txt and VERSION.txt beside it) and the 0.x.y
version numbers follow xbenjames' Star Wars Battlefront III PC port (github.com/xbenjames/SWBF3-PC); no code from it is
used. The idea of a controller button for each move came from the layout Wastelander121
(github.com/Wastelander121/tfu2-wii-pc-port) made for the TFU2 port, which this port used up to 0.1.6. Two players and joining
follow their work there too. The Vulkan renderer, anti-aliasing (with TAA), faster drawing, running new code without a
restart and many of the launcher's settings, with the idea of the Cheats page, are Wastelander121's work for the TFU2 port too.
Thanks also to the Dolphin emulator project (the Wii hardware notes), SMAA (anti-aliasing, by Jorge Jimenez and others, MIT
licence, text in dol2c.py), Zig (the C compiler the exe carries, MIT licence: ZIG_LICENSE.txt), glslang (the Khronos Group's
compiler for the Vulkan renderer's shaders; the exe carries its source, unchanged: GLSLANG_LICENSE.txt), the Khronos Group's
Vulkan headers (a small part, changed, Apache License 2.0: VULKAN_LICENSE.txt) and PyInstaller.

LEGAL: not affiliated with, endorsed by or sponsored by Lucasfilm, LucasArts, Disney, Nintendo or any other rights
holder. Star Wars, The Clone Wars and all related names and marks belong to their owners. Wii is a trademark of
Nintendo. This release holds only original code (the launcher window, the builder and the translator). It contains no game
code, game data or assets. Provided as it is, with no warranty.
RIGHTS HOLDERS: if Nintendo, Lucasfilm, Disney or any other rights holder has a problem with this project, please contact me
first: open an issue at github.com/philippberk3l-ops/lightsaber-duels-pc-port/issues and I'll answer. If you want it gone,
I'll take it down myself.
Source code: github.com/philippberk3l-ops/lightsaber-duels-pc-port
