<p align="center"><img src="docs/banner.svg" alt="Lightsaber Duels, from the Wii to Windows" width="100%"></p>

<p align="center">
  <a href="https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases/latest"><img src="https://img.shields.io/github/v/release/philippberk3l-ops/lightsaber-duels-pc-port?label=latest%20version&color=2f81f7" alt="Latest version"></a>
  <a href="https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases"><img src="https://img.shields.io/github/downloads/philippberk3l-ops/lightsaber-duels-pc-port/total?label=downloads&color=2ea043" alt="Total downloads"></a>
  <img src="https://img.shields.io/badge/Windows-64--bit-555" alt="For 64-bit Windows">
</p>

<p align="center">
  <b><a href="https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases/latest">Download</a></b> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#play-in-three-steps">Install</a> ·
  <a href="#controls">Controls</a> ·
  <a href="#something-not-working">Help</a> ·
  <a href="CHANGELOG.txt">What's new</a>
</p>

# Lightsaber Duels PC Port

Play **Star Wars: The Clone Wars - Lightsaber Duels** as a native Windows program. Saber locks, Force powers and strikes are all on buttons. It's a work in progress: not every part has been played through yet.

> [!IMPORTANT]
> **You need your own copy of the game.** No game files are included, and none will ever be provided.
>
> - **No game data is included.**
> - **The port extracts nothing.** You extract your disc once with Dolphin. The game's archives stay packed after that: the port reads them in place and never changes them.

## Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/teth.jpg"><img src="docs/screenshots/teth.jpg" alt="Anakin Skywalker vs. Asajj Ventress, Teth Castle Dungeon" width="100%"></a><br>
      <b>Teth Castle Dungeon</b><br><sub>Anakin Skywalker vs. Asajj Ventress</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/tatooine.jpg"><img src="docs/screenshots/tatooine.jpg" alt="Anakin Skywalker vs. Count Dooku, Tatooine desert" width="100%"></a><br>
      <b>Tatooine desert</b><br><sub>Anakin Skywalker vs. Count Dooku</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/tranquility.jpg"><img src="docs/screenshots/tranquility.jpg" alt="Obi-Wan Kenobi vs. Count Dooku, The Tranquility" width="100%"></a><br>
      <b>The Tranquility</b><br><sub>Obi-Wan Kenobi vs. Count Dooku</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/malevolence.jpg"><img src="docs/screenshots/malevolence.jpg" alt="Obi-Wan Kenobi vs. General Grievous, The Malevolence" width="100%"></a><br>
      <b>The Malevolence</b><br><sub>Obi-Wan Kenobi vs. General Grievous</sub>
    </td>
  </tr>
</table>

<p align="center"><sub>Taken while playing version 0.1.6 at 1920 x 1080. Click a picture to see it in full size. The characters and arenas belong to Lucasfilm and Disney.</sub></p>

## Play in three steps

1. **Extract your own disc** with [Dolphin](https://dolphin-emu.org): right-click the game > Properties > Filesystem > right-click the disc > *Extract Entire Disc*.
2. **Put [LightsaberDuelsPC.exe](https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/releases/latest) in that folder**, the one with `sys\main.dol` in it.
3. **Double-click it and press LAUNCH** (or START on a controller).

The first start builds the game on your PC. That takes about 10 minutes or more. After that it starts in seconds.

| You need | |
|---|---|
| Game | The European Wii version (RLFP64) |
| Processor | One with AVX2: Intel Core 4th generation (2013) or newer, AMD from 2015 on, every Ryzen |
| Disk | A few GB free |
| Anything else | No, the exe brings the rest |

## What you get

- **No motion controls needed.** Keyboard and mouse, or an Xbox, PlayStation or Switch controller. The game's own prompts show your buttons.
- **Optional motion controls.** With a PlayStation controller, swinging it strikes too. Click the touchpad to turn that off or on.
- **Lightsaber colours.** F5 changes all the lightsabers, and `native_sabers.txt` sets each one.
- **A new fighter, the MagnaGuard.** He has his own place in the character select screen, with his electrostaff and his own moves. Your PC makes him from the droid on your own disc. He is new, so tell me if something looks wrong.
- **Everything unlocked**, or only what you choose: characters, costumes, arenas and more each have a switch on the launcher's Cheats page. Switched off, you're back to what you've earned.
- **Picture.** Higher resolutions, anti-aliasing, full screen, 4:3 or 16:9, Direct3D 11 or [Vulkan](#good-to-know) (experimental), and [an HD texture pack](#good-to-know) made from your own copy.

## Controls

Press **F1** in the game for the help bar. You can change every key and button on the launcher's Controls page. The controller layout follows modern PlayStation action games. The idea of giving each move its own controller button came from the [TFU2 port](https://github.com/philippberk3l-ops/tfu2-wii-pc-port) and its layout by [Wastelander121](https://github.com/Wastelander121/tfu2-wii-pc-port), which this port used up to 0.1.6.

The game can show Xbox, PlayStation or the original Wii **button symbols**: Settings, General, Button symbols. Automatic follows the controller you use.

| Action | Keyboard and mouse | Xbox | PlayStation |
|---|---|---|---|
| Move | WASD | Left stick | Left stick |
| Strike | Left click | X | Square |
| Strike in a direction | Left click and move the mouse | Right stick | Right stick |
| Block | Right click | LB | L1 |
| Dodge | Space | B or A | Circle or Cross |
| Thrust | R | Right stick click | R3 |
| Force strike | F | Y | Triangle |
| Force push | 2 or Q | RT | R2 |
| Grab and throw | 3 or E | LT | L2 |
| Hold the Force | Ctrl | RB | R1 |
| Pause, and "press start" on the title screen | + | Start | Options |

**Two players:** whoever presses first is player 1. Player 2 joins with **Back + Start** (Create + Options on PlayStation) together on a second controller, or with **left click + Space** if the keyboard and mouse are free. Playing alone, you can change between keyboard and controller at any time.

**In a saber lock**, press the direction the game shows (WASD, arrows, D-pad, sticks or face buttons), and Space for shake.

| Key | What it does |
|---|---|
| F1 | Help bar: by itself, always or never |
| F3 | Frame rate, and how busy the processor and graphics card are |
| F5 | One colour for all lightsabers |
| F7 | Picture shape: as the game draws it, 4:3 or 16:9 |
| F11 | Full screen |

## Something not working?

**The window closed and came back by itself.** That can happen. The port is building in code of the game that wasn't translated yet. Leave LightsaberDuelsPC.exe open and it starts the game again.

**Windows warns about an unknown program.** The exe isn't signed. All of its code is in this repository, it never connects to the internet, and [SECURITY.md](SECURITY.md) shows how to check it.

**Texture packs stop loading after a video.** This should be fixed since 0.1.2, but it hasn't been tested in this game yet. Please open an issue if you still see it.

Still stuck? [Open an issue](https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/issues) and add `native_report.txt` from the game's folder. Please never attach game files.

This version was tested in the first campaign fight (Teth Castle Dungeon) on an Intel graphics chip, not yet in the other arenas or on an NVIDIA or AMD card. If something goes wrong, please open an issue.

## Good to know

<details>
<summary><b>Use your own button pictures</b></summary>

The game draws its own button icons. To use others, put 32-bit TGA files named `cus_button_a.tga`, `_b`, `_x`, `_y` (and `_aps`, `_bps`, `_xps`, `_yps` for PlayStation) in a `LightsaberDuelsPC_buttons` folder.

</details>

<details>
<summary><b>Make an HD texture pack</b></summary>

1. Make the folder `LightsaberDuelsPC_textures\dump` next to the game and play. Every picture the game shows is saved there once.
2. Get [`hdpack.py`](hdpack.py) from this repository. It needs Python and NumPy (`python -m pip install numpy`).
3. Run `python hdpack.py <the game's folder>`. It makes the pictures 4 times as big (at most 1024 pixels a side) and puts them in `LightsaberDuelsPC_textures`, where the game uses them instead of its own. It leaves out video frames and pictures you made yourself. Run it again after playing more: only new pictures are made.
4. To undo it, `python hdpack.py <the game's folder> --remove` takes out only the pictures it made.

It uses Real-ESRGAN (`realesrgan-ncnn-vulkan`, on the graphics card) when it finds it, and otherwise Lanczos with a light sharpening.

The pack is made from the game's data: keep it to yourself, and don't share it or add it to this repository.

</details>

<details>
<summary><b>Use the Vulkan renderer (experimental)</b></summary>

In the launcher, choose Settings > Graphics > Renderer > *Vulkan (Experimental)*, and press LAUNCH. Your graphics driver must support Vulkan 1.3. If something can't work, Direct3D 11 draws instead and `native_report.txt` says why.

Vulkan needs compiled shaders. They aren't included here, so your PC makes them, in the game's folder (`native_vulkan.bin`). The first time you press LAUNCH with Vulkan chosen, the launcher checks that your graphics card can do it, builds a small compiler (glslang) from its source, makes the shaders and starts the game. That can take a few minutes, once. Nothing is downloaded. Please don't add that file to this repository.

</details>

<details>
<summary><b>How it works</b></summary>

This is a static recompilation, not an emulator. `dol2c.py` reads the game's own `main.dol` from **your** extracted disc and translates its PowerPC code into C. It also writes the C code that stands in for the Wii hardware: graphics, sound, the Wii Remote and Nunchuk over emulated Bluetooth, the disc and the save memory. The Zig C compiler turns all of that into a Windows program on your PC.

When the game reaches code that wasn't translated yet, the program runs it step by step, and saves the address (`native_learned.txt`) or the code it loaded while running (`native_modules\`). The launcher translates that too and builds it in later. So the port keeps learning the game as you play it.

</details>

<details>
<summary><b>Build it from the source</b></summary>

You need Python 3.12 or newer, [Zig](https://ziglang.org) on the PATH, and a processor with AVX2 and FMA (x86-64-v3).

Put this folder, as `LightsaberDuelsPC_update`, next to the extracted disc's `sys` and `files` folders. Then run:

```
python LightsaberDuelsPC_update\launcher.py
```

It builds the game, starts it, and builds again whenever the game learns new code. `--build` only builds, and `--clean` builds everything again from scratch.

`menu.c` is the launcher window. `make_release.py` builds it and adds the packed `launcher.py`, so a release is one exe. `make_glslang.py` builds the compiler for the Vulkan renderer's shaders from its own source (`glslang-16.0.0-source.tar.xz`). `make_texts.py` writes the list of texts that name buttons instead of Wii Remote moves; run it only to change their wording.

</details>

## More ports

- [The Force Unleashed II](https://github.com/philippberk3l-ops/tfu2-wii-pc-port) (Wii)
- [The Force Unleashed](https://github.com/philippberk3l-ops/force-unleashed-psp-pc-port) (PSP)
- [Lethal Alliance](https://github.com/philippberk3l-ops/lethal-alliance-pc-port) (PSP)

## Credits

- **[Wastelander121](https://github.com/Wastelander121/tfu2-wii-pc-port)**: made for the TFU2 port and used here too: the Vulkan renderer, anti-aliasing (with TAA), faster drawing, running new code without a restart, many of the launcher's settings with the idea of the Cheats page, the idea of a controller button for each move (and the layout used up to 0.1.6), and several players on one PC.
- **SMAA** (one of the anti-aliasing choices) by Jorge Jimenez, Jose I. Echevarria, Belen Masia, Fernando Navarro and Diego Gutierrez, MIT licence. Its text is in `dol2c.py`.
- **[xbenjames](https://github.com/xbenjames/SWBF3-PC)**: the launcher's look, the release layout and the version numbers follow their Star Wars Battlefront III PC port. No code from it is used.
- **The Dolphin emulator project**: the documentation of the Wii hardware.
- **Zig** (the C compiler that builds the game on your PC; the release exe carries it, MIT licence) and **PyInstaller** (which packs the launcher into an exe).
- **[glslang](https://github.com/KhronosGroup/glslang)** by the Khronos Group and others: the shader compiler for the Vulkan renderer. Its source is here and in the release exe, unchanged but without its tests; its licences are in [GLSLANG_LICENSE.txt](GLSLANG_LICENSE.txt).
- **[Vulkan-Headers](https://github.com/KhronosGroup/Vulkan-Headers)** by the Khronos Group, Apache License 2.0 ([VULKAN_LICENSE.txt](VULKAN_LICENSE.txt)): `dol2c.py` holds a small part of them, changed.

## Legal

This is an unofficial fan project. It is not affiliated with, endorsed by or sponsored by Lucasfilm, LucasArts, Disney, Nintendo or any other rights holder. Star Wars, The Clone Wars and all related names and marks belong to their owners. Wii is a trademark of Nintendo.

This repository holds only original source code: the translator, the runtime it writes, the launcher window and the builder. It contains no game code, no game data and no assets from the game, and it gives no way to get them. To use it, you must own the game and extract it from your own disc yourself. Do not ask for game files, and do not share them in this repository's issues or pull requests.

It's free, made by a fan for fun, and not meant to replace the original game or to harm anyone.

**For rights holders:** if Nintendo, Lucasfilm, Disney or any other rights holder has a problem with this project, please contact me first: [open an issue](https://github.com/philippberk3l-ops/lightsaber-duels-pc-port/issues) and I'll answer. If you want it gone, I'll take it down myself.

The port is provided as it is, with no warranty of any kind.
