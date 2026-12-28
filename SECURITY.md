# Security and transparency

Everything in the releases is built from the code in this repository, and you can check that yourself.

## What the programs do

- **The exe** (`LightsaberDuelsPC.exe`, built from `menu.c`) is the launcher window. It writes the settings files
  (`native_gpu.txt`, `native_menu.txt`, ...), reads the processor's name from the registry to show it, and carries the
  builder, which it puts in `LightsaberDuelsPC_update\LightsaberDuelsPC_launcher.exe` and starts when you press LAUNCH. It also
  carries the official Zig compiler, unchanged and zipped, which the builder unpacks once into `LightsaberDuelsPC_update\zig`,
  and the source of glslang, the Khronos Group's shader compiler, unchanged (`make_glslang.py --compare` checks it
  against their own release).
- **The builder** (`LightsaberDuelsPC_launcher.exe`, built from `launcher.py`) reads your own extracted disc, runs the translator
  (`dol2c.py`) on it, compiles the result with the Zig compiler, and starts the game it built. If you choose the Vulkan
  renderer and your graphics card can do it, it also builds `glslang.exe` from that source (once) and makes the shaders with it.
  It writes only into the game's folder (`LightsaberDuelsPC_update`, `LightsaberDuelsPC_recomp`,
  `LightsaberDuelsPC_build`, `LightsaberDuelsNative.exe`, `native_*.txt`).
- **The game** (`LightsaberDuelsNative.exe`, built on your PC) reads the game files, and writes its saves, settings and reports
  into the same folder. When it learns new code, it starts the launcher next to it.

## What they never do

- No extracting: the game's files and archives are read in place from your extracted disc, and no unpacked copies of them are saved.
  Apart from your saves, settings and reports, only the game's program, translated and built on your PC, lands on
  your disk. Textures are saved only if you switch
  that on yourself, to make an HD pack.
- No network: nothing connects to the internet, nothing is downloaded, no data is sent anywhere. (You can check:
  there's no socket, HTTP or download call in `dol2c.py`, `launcher.py`, `menu.c`, `make_glslang.py` or `make_release.py`.) The window's Releases button
  only hands the project's GitHub address to your own browser.
- No changes to Windows: no registry writes (the launcher window only reads the processor's name), no services, no start-up entries, no administrator rights needed.
- The game files themselves are never changed.
- The only programs started are Zig and `glslang.exe` (to compile), the game it built, and the builder. The launcher window also opens
  the game's folder or a report in Explorer or Notepad when you press those buttons.

## Checking a release

- Every release lists the SHA-256 checksum of each file. In PowerShell: `Get-FileHash LightsaberDuelsPC.exe`
- The exe is `menu.c` built with Zig, with the builder appended at its end: `launcher.py` packed with
  PyInstaller, with `dol2c.py` inside it. You can rebuild it from this repository with `make_release.py`
  and compare, or skip the exe and run `python launcher.py` directly.
- The release exes aren't signed with a certificate, so Windows SmartScreen or an antivirus may warn about an unknown
  program. That is common for PyInstaller programs. If you'd rather not run it, use the Python script instead.

## Reporting a problem

If you find a security problem, please open an issue on this repository (without game files), or a private security
advisory under the repository's Security tab.
