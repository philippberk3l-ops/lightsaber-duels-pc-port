"""Makes a release of either port, the same way every time, so anyone can rebuild it and compare.

  python tools/make_release.py <game folder> <out folder>

<game folder> is the folder with the update folder (TFU2PC_update or LightsaberDuelsPC_update) in it.
Needs PyInstaller (pip install pyinstaller) and Zig.
Writes into <out folder>: the one exe (the window launcher from menu.c, carrying the builder: launcher.py with the
translator, VERSION.txt and, for TFU2, the font inside), a zip with the exe(s) and the small files beside them, and SHA256SUMS.txt.
No game file is ever put in: only the files named below.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

GAMES = {
    "TFU2PC": {"inside": ["TFU2PC_update/dol2c.py", "TFU2PC_update/VERSION.txt", "TFU2PC_font_western.bin", "TFU2PC_font_license.txt"],
               "beside": ["TFU2PC_update/README.txt", "TFU2PC_update/CHANGELOG.txt", "TFU2PC_update/VERSION.txt",
                          "TFU2PC_font_western.bin", "TFU2PC_font_license.txt"],
               "launcher": "TFU2PC_update/tools/launcher.py", "menu": "TFU2PC_update/tools/menu.c",
               "menu_flags": ["-DGAME_TFU2"], "zip": "TFU2-Wii-PC"},
    "LightsaberDuelsPC": {"inside": ["LightsaberDuelsPC_update/dol2c.py", "LightsaberDuelsPC_update/VERSION.txt"],
                          "beside": ["LightsaberDuelsPC_update/README.txt", "LightsaberDuelsPC_update/CHANGELOG.txt",
                                     "LightsaberDuelsPC_update/VERSION.txt"],
                          "launcher": "LightsaberDuelsPC_update/launcher.py", "menu": "LightsaberDuelsPC_update/menu.c",
                          "menu_flags": [],
                          "zip": "Lightsaber-Duels-PC"},
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main(game_dir, out):
    prefix = next((p for p in GAMES if os.path.isdir(os.path.join(game_dir, p + "_update"))), None)
    if not prefix:
        sys.exit("No TFU2PC_update or LightsaberDuelsPC_update folder in " + game_dir)
    g = GAMES[prefix]
    src = lambda rel: os.path.join(game_dir, *rel.split("/"))
    with open(src(prefix + "_update/VERSION.txt"), encoding="ascii") as f:
        version = f.read().strip()
    os.makedirs(out, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        bundle = os.path.join(tmp, "bundle")
        os.makedirs(bundle)
        for rel in g["inside"]:
            shutil.copyfile(src(rel), os.path.join(bundle, os.path.basename(rel)))
        subprocess.run([sys.executable, "-m", "PyInstaller", "--onefile", "--console", "--name", prefix + "_launcher",
                        "--add-data", f"{bundle}{os.pathsep}bundle", "--distpath", tmp,
                        "--workpath", os.path.join(tmp, "work"), "--specpath", tmp, src(g["launcher"])], check=True)
        # The one exe: the window launcher (menu.c), with the builder appended after it:
        # [window exe][builder][8 bytes builder size][b"NATIVELA"]. The window puts the builder in the update folder.
        exe = os.path.join(out, prefix + ".exe")
        subprocess.run(["zig", "cc", "-target", "x86_64-windows-gnu", "-O2", "-municode", "-Wl,--subsystem,windows",
                        *g["menu_flags"], src(g["menu"]), "-lgdi32", "-luser32", "-lshell32", "-ladvapi32", "-o", exe], check=True)
        if os.path.isfile(exe[:-4] + ".pdb"):
            os.remove(exe[:-4] + ".pdb")
        with open(os.path.join(tmp, prefix + "_launcher.exe"), "rb") as f:
            builder = f.read()
        with open(exe, "ab") as f:
            f.write(builder + len(builder).to_bytes(8, "little") + b"NATIVELA")
    exes = [prefix + ".exe"]
    zip_name = f"{g['zip']}-{version}.zip"
    with zipfile.ZipFile(os.path.join(out, zip_name), "w", zipfile.ZIP_DEFLATED) as z:
        for e in exes:
            z.write(os.path.join(out, e), e)
        for rel in g["beside"]:
            z.write(src(rel), os.path.basename(rel))
    with open(os.path.join(out, "SHA256SUMS.txt"), "w", encoding="ascii", newline="\n") as f:
        for name in exes + [zip_name]:
            f.write(f"{sha256(os.path.join(out, name))}  {name}\n")
    print(f"Release {version} in {out}: {', '.join(exes + [zip_name])}, SHA256SUMS.txt")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
