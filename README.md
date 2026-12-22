# Lightsaber Duels PC Port

An unofficial, work-in-progress native Windows port of **Star Wars: The Clone Wars - Lightsaber Duels** for the Wii, made by static recompilation.

**No game files are included, and none will ever be provided. Bring your own copy.**

## How it works

`dol2c.py` reads the game's own `main.dol` from **your** extracted disc and translates its PowerPC code into C. It also writes the C runtime that stands in for the Wii hardware: graphics, sound, the Wii Remote and Nunchuk over emulated Bluetooth, the disc and the save memory. The Zig C compiler then builds that into a Windows program on your PC.

When the game reaches code that wasn't translated yet, the program saves the address (`native_learned.txt`) or the code it loaded while running (`native_modules\`) and closes. The launcher translates that too, builds again and starts the game again. So the port keeps learning the game's code as it is played.

## What you need

- Your own copy of the game, extracted with Dolphin: right-click the game, then Properties > Filesystem > right-click the disc > Extract Entire Disc. The folder must contain `sys\main.dol`.
- Python 3.12 or newer.
- Zig, for the C compiler: `winget install zig.zig` (the release exe carries its own; this is for building from the source)
- A PC with an x86-64-v3 processor (AVX2 and FMA).

## Building and playing

Put this folder, as `LightsaberDuelsPC_update`, next to the extracted disc (the folder that holds `sys` and `files`). Then run:

```
python LightsaberDuelsPC_update\launcher.py
```

The launcher builds the game and starts it, and builds again by itself whenever the game learns new code. `--build` only builds, and `--clean` builds everything again from scratch.

`menu.c` is the launcher window (the release's one exe, with the packed `launcher.py` appended to it), laid out like the Battlefront III PC launcher (LAUNCH, settings, controls, controller support), with settings (graphics, picture shape, controls) that starts the launcher. Its first lines show how to build it.

## Features

- Keyboard and mouse, and Xbox, PlayStation and Switch-style controllers. Their buttons are shown in the game's prompts and in a help bar.
- Saber locks, Force powers and strikes on buttons or on the right stick, without motion controls.
- Full screen, 4:3 or 16:9, smooth picture and a choice of processor or graphics chip for drawing.

## HD texture pack

`hdpack.py` makes an HD texture pack from your own copy of the game, on your own PC:

1. Make the folder `LightsaberDuelsPC_textures\dump` next to the game and play. Every picture the game shows is saved there once.
2. Run `python hdpack.py <the game's folder>`. It upscales the dumped pictures 4x (at most 1024 pixels a side) and puts them
   into `LightsaberDuelsPC_textures`, where the game shows them instead of its own. Video frames are left out, and so are pictures you
   made yourself. Run it again after playing more: only new pictures are made.
3. `python hdpack.py <the game's folder> --remove` takes out only the pictures it made.

It uses Real-ESRGAN (`realesrgan-ncnn-vulkan`, on the graphics card) when it finds it, and otherwise Lanczos with a light
sharpening. The pack is made from the game's data: keep it to yourself, and don't share it or add it to this repository.

## Credits

- The launcher window's layout (side bar, LAUNCH button, controller hints) and the release layout (one exe to download, README.txt, CHANGELOG.txt and VERSION.txt beside it) and the 0.x.y version
  numbers follow **xbenjames**' Star Wars Battlefront III PC port: https://github.com/xbenjames/SWBF3-PC
  No code from it is used here.
- The Dolphin emulator project: the documentation of the Wii hardware.
- Zig (the C compiler that builds the game on your PC; the release exe carries it, MIT licence) and PyInstaller (which packs the launcher into an exe).

## Legal

This is an unofficial fan project. It is not affiliated with, endorsed by or sponsored by Lucasfilm, LucasArts, Disney, Nintendo or any other rights holder. Star Wars, The Clone Wars and all related names and marks belong to their owners. Wii is a trademark of Nintendo.

This repository holds only original source code: the translator, the runtime it writes, the launcher window and the builder. It contains no game code, no game data and no assets from the game, and it gives no way to get them. To use it, you must own the game and extract it from your own disc yourself. Do not ask for game files, and do not share them in this repository's issues or pull requests.

The port is provided as it is, with no warranty of any kind.
