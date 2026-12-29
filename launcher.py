r"""PC launcher for the native ports (TFU2 and Lightsaber Duels): builds the game from its own main.dol
and keeps learning. When the game reaches code that wasn't translated yet, it saves the address
(native_learned.txt) or the loaded code (native_modules) and closes; the launcher translates that too,
builds, and starts the game again. A newer translator in the update folder is built in the same way.

In a release, the one exe you download (TFU2PC.exe, LightsaberDuelsPC.exe) is the window launcher (menu.c). It
carries this launcher packed as <prefix>_launcher.exe, puts it in the update folder, and runs it when you press LAUNCH.
From the source: put the update folder next to the extracted disc (sys/main.dol) and run this file, or:
  --play     build if needed, play, keep learning (the default)
  --build    only build
  --clean    build everything again from scratch
  (--native and --auto, the old launcher's switches the start menu uses, mean --play)

Testing from the repository: put the path of your extracted disc (the folder with sys\main.dol, or the one with
DATA in it) in disc_path.txt in the repository's own folder, and run  python tools\launcher.py  from there. The
translator is the repository's dol2c.py, and the build, the game exe and everything it writes (native_*.txt,
native_modules, the report) stay in the repository folder. The disc itself is only read.
"""
import concurrent.futures as cf
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile, lzma
import argparse, array, bisect, collections, marshal, math, re, struct, types, base64, zlib   # (for the translator and magnaguard.py, which are loaded from their files)

try:
    import make_glslang                      # (TFU2: the compiler for the Vulkan shaders)
except ImportError:
    make_glslang = None

GAMES = (   # (folder prefix, game exe, name)
    ("TFU2PC", "TFU2Native.exe", "Star Wars: The Force Unleashed II"),
    ("LightsaberDuelsPC", "LightsaberDuelsNative.exe", "Star Wars: The Clone Wars - Lightsaber Duels"),
)
CFLAGS = ["-target", "x86_64-windows-gnu", "-march=x86_64_v3", "-O3", "-g", "-fwrapv", "-fno-strict-aliasing"]
LINKFLAGS = ["-target", "x86_64-windows-gnu", "-march=x86_64_v3", "-O3", "-g"]
LEARN_CODE = 76        # the game closed because it learned new code (the runtime's own number)
FRESH_CODE = 75        # stuck with nobody playing: start again
BELOW_NORMAL = 0x4000  # compiling doesn't slow down the PC


def here():
    return os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))


def bundled():
    """In the released exe: the folder with the files it carries (translator, font, VERSION.txt)."""
    d = os.path.join(getattr(sys, "_MEIPASS", ""), "bundle")
    return d if getattr(sys, "frozen", False) and os.path.isdir(d) else None


def version_of(path):
    try:
        with open(path, encoding="ascii") as f:
            return tuple(int(x) for x in f.read().strip().split("."))
    except (OSError, ValueError):
        return ()


def find_base():
    """The folder with sys/main.dol: the launcher's own folder, a DATA folder beside it, or one above it.
    Which game: the update folder there, or else the released exe's own name."""
    mine = os.path.splitext(os.path.basename(sys.executable))[0].lower() if getattr(sys, "frozen", False) else ""
    mine = mine[:-len("_launcher")] if mine.endswith("_launcher") else mine   # (as unpacked by the window exe)
    for d in (here(), os.path.join(here(), "DATA"), os.path.dirname(here()), os.path.dirname(os.path.dirname(here()))):
        if not os.path.isfile(os.path.join(d, "sys", "main.dol")):
            continue
        for prefix, exe, name in GAMES:
            if os.path.isfile(os.path.join(d, prefix + "_update", "dol2c.py")) or (bundled() and mine == prefix.lower()):
                return d, prefix, exe, name
    sys.exit("No game found. Put the launcher in the folder of your own extracted disc (the folder with sys\\main.dol),\n"
             "or next to a DATA folder that holds it. In Dolphin: right-click the game > Properties > Filesystem >\n"
             "right-click the disc > Extract Entire Disc.")


def disc_in(d):
    """The folder with sys/main.dol: d itself or DATA under it (None if neither)."""
    for x in (d, os.path.join(d, "DATA")) if d else ():
        if os.path.isfile(os.path.join(x, "sys", "main.dol")):
            return os.path.abspath(x)
    return None


def ask_disc(cfg, why):
    """Ask where the game is (a folder picker, or typed in the console if that can't open), check it holds
    sys/main.dol, write it to disc_path.txt and return it. Cancelling ends the launcher."""
    print(why)
    title = "Where is The Force Unleashed II installed? (the folder with sys\\main.dol, or the one with DATA in it)"
    while True:
        d = None
        try:
            import tkinter
            from tkinter import filedialog, messagebox
            root = tkinter.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            d = filedialog.askdirectory(parent=root, title=title, mustexist=True)
            if not d:
                root.destroy()
                sys.exit("No game folder chosen.")
            found = disc_in(os.path.normpath(d))
            if not found:
                again = messagebox.askretrycancel("Game not found", f"There's no sys\\main.dol in\n{os.path.normpath(d)}\n"
                                                  "(or in a DATA folder inside it).\n\nChoose another folder?", parent=root)
                root.destroy()
                if not again:
                    sys.exit("No game folder chosen.")
                continue
            root.destroy()
        except Exception as e:   # no window possible: ask in the console instead
            print(f"  (couldn't open a folder picker: {e})")
            d = input(title + ":\n> ").strip().strip('"')
            if not d:
                sys.exit("No game folder given.")
            found = disc_in(d)
            if not found:
                print(f"  There's no sys\\main.dol in {d} (or in DATA under it). Try again, or press Enter alone to stop.")
                continue
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(found + "\n")
        print(f"  Game folder saved to disc_path.txt: {found}")
        return found


def find_repo():
    """Testing from the repository: tools/launcher.py with dol2c.py one folder up, and disc_path.txt beside it
    (asked for and written when missing or wrong). Returns (repo folder, disc folder with sys/main.dol) or None."""
    if getattr(sys, "frozen", False):
        return None
    repo = os.path.dirname(here())
    cfg = os.path.join(repo, "disc_path.txt")
    if not os.path.isfile(os.path.join(repo, "dol2c.py")):
        return None
    if not os.path.isfile(cfg) and any(os.path.isfile(os.path.join(os.path.dirname(repo), *s, "sys", "main.dol")) for s in ((), ("DATA",))):
        return None                        # the update folder beside the extracted disc: the normal place (find_base)
    if os.environ.get("TFU2_DISC") and disc_in(os.environ["TFU2_DISC"]):
        return repo, disc_in(os.environ["TFU2_DISC"])
    if not os.path.isfile(cfg):
        return repo, ask_disc(cfg, "There's no disc_path.txt yet, so the launcher doesn't know where the game is.")
    with open(cfg, encoding="utf-8-sig") as f:
        lines = [l.strip().strip('"') for l in f if l.strip() and not l.lstrip().startswith("#")]
    disc = lines[0] if lines else ""
    found = disc_in(disc)
    if found:
        return repo, found
    return repo, ask_disc(cfg, f"disc_path.txt says the game is in {disc or '(nothing)'}, but there's no sys\\main.dol there.")


REPO = find_repo()
if REPO:   # everything is built and written in the repository; the disc is only read
    BASE, DISC = REPO
    PREFIX, EXE, NAME = GAMES[0]
    UPDATE = BASE
else:
    BASE, PREFIX, EXE, NAME = find_base()
    DISC, UPDATE = BASE, os.path.join(BASE, PREFIX + "_update")
J = lambda *p: os.path.join(BASE, *p)
U = lambda *p: os.path.join(UPDATE, *p)
TRANSLATOR, RECOMP, BUILD = U("dol2c.py"), J(PREFIX + "_recomp"), J(PREFIX + "_build")
STATE, LEARNED, MODULES = os.path.join(BUILD, "state.json"), J("native_learned.txt"), J("native_modules")


GLSLANG_SOURCE = "glslang-16.0.0-source.tar.xz"
UPDATE_FILES = ("dol2c.py", "magnaguard.py", "VERSION.txt", GLSLANG_SOURCE, "GLSLANG_LICENSE.txt", "VULKAN_LICENSE.txt")   # (they belong in the update folder)


def unpack_bundled():
    """The released exe carries the translator (and TFU2's font): it puts them beside the game the first time,
    and again when the exe is a newer version than the files there. Your own newer translator stays."""
    src = bundled()
    if not src or REPO:
        return
    have, new = version_of(J(PREFIX + "_update", "VERSION.txt")), version_of(os.path.join(src, "VERSION.txt"))
    fresh = not os.path.isfile(TRANSLATOR) or (new and new > have)
    for root, _, files in os.walk(src):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), src)
            dest = J(PREFIX + "_update", rel) if rel in UPDATE_FILES else J(rel)
            if fresh or not os.path.isfile(dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(os.path.join(root, f), dest)
    if fresh:
        say(f"Version {'.'.join(map(str, new))}: translator put in {PREFIX}_update.")


def say(msg=""):
    print(msg, flush=True)


def sha1(*parts):
    h = hashlib.sha1()
    for p in parts:
        h.update(p if isinstance(p, bytes) else p.encode())
    return h.hexdigest()


def read_learned():
    try:
        with open(LEARNED, encoding="ascii") as f:
            return sorted({int(x.split("#", 1)[0].strip(), 16) for x in f if x.split("#", 1)[0].strip()})
    except (OSError, ValueError):
        return []


def read_modules():
    """Code the game loaded while running, saved by the runtime as <address>_<checksum>.bin."""
    mods = []
    try:
        names = sorted(os.listdir(MODULES))
    except OSError:
        return mods
    for name in names:
        stem, ext = os.path.splitext(name)
        parts = stem.split("_")
        if ext.lower() != ".bin" or len(parts) != 2:
            continue
        try:
            addr = int(parts[0], 16)
            int(parts[1], 16)
            with open(os.path.join(MODULES, name), "rb") as f:
                data = f.read()
        except (OSError, ValueError):
            continue
        if data and len(data) % 4 == 0:
            mods.append((addr, data, parts[1].upper()))
    return mods


def what_it_knows():
    """Everything the build depends on besides the C compiler: changes mean a new build."""
    with open(os.path.join(DISC, "sys", "main.dol"), "rb") as f:
        dol = f.read()
    with open(TRANSLATOR, "rb") as f:
        tr = f.read()
    learned, mods = read_learned(), read_modules()
    return dol, learned, mods, {"dol": sha1(dol), "translator": sha1(tr),
                               "extra": sha1(",".join(f"{a:08X}" for a in learned), *(f"{a:08X}_{t}" for a, _, t in mods))}


def find_zig():
    """The Zig compiler: the one the exe carries (unpacked into the update folder once), or an installed one."""
    mine = U("zig", "zig.exe")
    packed = U("zig.zip")
    if os.path.isfile(packed):
        say("Unpacking the Zig compiler that came with the exe (once, about a minute)...")
        tmp = U("zig.unpacking")
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(packed) as z:
            z.extractall(tmp)
        shutil.rmtree(U("zig"), ignore_errors=True)
        os.replace(tmp, U("zig"))
        os.remove(packed)
    if os.path.isfile(mine):
        return mine
    z = shutil.which("zig")
    if z:
        return z
    for root in (os.environ.get("LOCALAPPDATA", ""), r"C:\Program Files"):
        for dirpath, _, files in os.walk(os.path.join(root, "Microsoft", "WinGet", "Packages")) if root else ():
            if "zig.exe" in files:
                return os.path.join(dirpath, "zig.exe")
    sys.exit("Building needs the Zig compiler. The release exe brings it along: start the exe again.\n"
             "From the source: put Zig (ziglang.org) on the PATH and run this again.")


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    os.makedirs(BUILD, exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(STATE + ".tmp", STATE)


def bar(done, total, what, t0):
    w = 30
    fill = int(w * done / max(total, 1))
    left = (time.time() - t0) / max(done, 1) * (total - done)
    sys.stdout.write(f"\r    [{'#' * fill}{'.' * (w - fill)}] {100 * done // max(total, 1):3d}%  {done}/{total} {what}"
                     + (f"  about {int(left) // 60}:{int(left) % 60:02d} left " if done and done < total else "           "))
    sys.stdout.flush()


def magnaguard():
    """The MagnaGuard's files (he has his own place in the character select screen), made from your own disc. Only when they are missing or something they are made of changed."""
    maker, out = os.path.join(os.path.dirname(TRANSLATOR), "magnaguard.py"), J("native_magnaguard.bin")
    if not os.path.isfile(maker) or not os.path.isfile(os.path.join(DISC, "files", "data_wi.rkv")):
        return
    key, now = out[:-4] + ".key", ""
    try:
        spec = importlib.util.spec_from_file_location("magnaguard", maker)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        now = m.made_of(os.path.join(DISC, "files"))
        if os.path.isfile(out) and os.path.isfile(key) and open(key).read() == now:
            return
        say("Making the MagnaGuard's fighter packs...")
        if os.path.isfile(key):
            os.remove(key)
        m.make(os.path.join(DISC, "files"), out, say)
        with open(key, "w") as f:
            f.write(now)
    except Exception as e:                   # (the game works without them)
        say(f"    That didn't work ({e}). The game runs without the MagnaGuard.")


def build(clean=False):
    """Translate (if anything changed), compile what changed, link. True: the game exe is up to date."""
    t0 = time.time()
    st = {} if clean else load_state()
    magnaguard()
    dol, learned, mods, know = what_it_knows()
    exe = J(EXE)
    os.makedirs(BUILD, exist_ok=True)
    if all(st.get(k) == v for k, v in know.items()) and os.path.isfile(exe) and st.get("linked"):
        say("Build: nothing changed.")
        return True
    if all(st.get(k) == v for k, v in know.items()) and os.path.isfile(os.path.join(RECOMP, "funcs.h")):
        say("1/3 Translate: nothing changed, skipped.")
    else:
        extra = f" (plus {len(learned)} learned address(es)" + (f", {len(mods)} module(s) the game loaded while running" if mods else "") + ")"
        say("1/3 Translating the game's code to C" + (extra if learned or mods else "") + "...")
        tr, out = translator(), []
        tr.write_output(tr.Dol(dol), RECOMP, log=lambda m: out.append(m), extra=learned, modules=mods)
        for m in out[-3:]:
            say("    " + m)
        st.update(know)
        st["linked"] = False
        save_state(st)
    zig = find_zig()
    objs = st.setdefault("objs", {})
    sources = sorted(f for f in os.listdir(RECOMP) if f.endswith(".c"))
    with open(os.path.join(RECOMP, "runtime.h"), "rb") as f:
        header = f.read()
    jobs = []
    for c in sources:
        with open(os.path.join(RECOMP, c), "rb") as f:
            h = sha1(f.read(), header)
        o = os.path.join(BUILD, c[:-2] + ".o")
        if objs.get(c) != h or not os.path.isfile(o):
            jobs.append((c, h, o))
    for o in os.listdir(BUILD):              # parts that aren't made any more
        if o.endswith(".o") and o[:-2] + ".c" not in sources:
            os.remove(os.path.join(BUILD, o))
            objs.pop(o[:-2] + ".c", None)
    if jobs:
        n = max(1, (os.cpu_count() or 2) - 1)
        say(f"2/3 Compiling {len(jobs)} of {len(sources)} files (the rest are unchanged), {n} at a time...")
        failed, t1 = [], time.time()

        def compile_one(job):
            c, h, o = job
            p = subprocess.run([zig, "cc", *CFLAGS, "-c", c, "-o", o + ".tmp"], cwd=RECOMP, capture_output=True, text=True,
                               creationflags=BELOW_NORMAL)
            if p.returncode:
                return c, (p.stderr or p.stdout)[-3000:]
            os.replace(o + ".tmp", o)
            return c, None

        with cf.ThreadPoolExecutor(n) as pool:
            done = 0
            bar(0, len(jobs), "files compiled", t1)
            for (c, h, o), (_, err) in zip(jobs, pool.map(compile_one, jobs)):
                done += 1
                if err:
                    failed.append((c, err))
                else:
                    objs[c] = h
                    save_state(st)
                bar(done, len(jobs), "files compiled", t1)
        say()
        if failed:
            for c, err in failed:
                say(f"\n--- {c} ---\n{err}")
            say(f"\n{len(failed)} file(s) didn't compile (messages above). Your last working exe is unchanged.")
            return False
        st["linked"] = False
    else:
        say("2/3 Compile: nothing changed, skipped.")
    if st.get("linked") and os.path.isfile(exe):
        say("3/3 Link: nothing changed, skipped.")
        return True
    say("3/3 Linking...")
    new = exe[:-4] + ".new.exe"
    try:
        os.remove(new[:-4] + ".pdb")        # (a name for the last build's debug file, see below)
    except OSError:
        pass
    objfiles = sorted(os.path.join(BUILD, c[:-2] + ".o") for c in sources)
    p = subprocess.run([zig, "cc", *LINKFLAGS, *objfiles, "-o", new], capture_output=True, text=True, creationflags=BELOW_NORMAL)
    if p.returncode:
        say("Linking failed:\n" + (p.stderr or p.stdout)[-3000:] + "\nYour last working exe is unchanged.")
        return False
    for i in range(20):
        try:
            os.replace(new, exe)
            pdb = new[:-4] + ".pdb"
            if os.path.isfile(pdb):
                os.replace(pdb, exe[:-4] + ".pdb")
                try:                        # the exe names its debug file by the name it was built under: keep that name
                    os.link(exe[:-4] + ".pdb", pdb)   # too (a second name, no copy), so crash and freeze reports get names
                except OSError:
                    pass
            break
        except OSError:
            if i == 0:
                say(f"    {EXE} is still running: waiting for it to close...")
            time.sleep(3)
    else:
        say(f"Couldn't replace {EXE}. Close the game and run this again.")
        return False
    st["linked"] = True
    save_state(st)
    say(f"Build ready in {time.time() - t0:.0f} s: {EXE}")
    return True


def translator():
    spec = importlib.util.spec_from_file_location("dol2c_now", TRANSLATOR)
    tr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tr)              # always the translator as it is now
    return tr


def vulkan_chosen():
    """The launcher window's Renderer says Vulkan and a graphics card draws: "on" or "intel" (which card); None: no."""
    def first(name):                         # (where the game looks: the disc's folder, then where it writes)
        for d in (DISC, BASE):
            try:
                with open(os.path.join(d, name), encoding="utf-8", errors="replace") as f:
                    return [line.strip() for line in f]
            except OSError:
                pass
        return [""]
    card = first("native_gpu.txt")[0] if "api=vulkan" in first("native_graphics.txt") else ""
    return "intel" if card.startswith("intel") else "on" if card.startswith("on") else None


def make_compiler():
    """glslang.exe in the update folder: built once from its source with Zig, nothing is downloaded (make_glslang.py)."""
    if os.path.isfile(U("glslang.exe")) or make_glslang is None:
        return
    source = U(GLSLANG_SOURCE) if getattr(sys, "frozen", False) else os.path.join(here(), GLSLANG_SOURCE)
    try:
        make_glslang.make(UPDATE, [find_zig()], source, **({"creationflags": BELOW_NORMAL} if os.name == "nt" else {}))
    except (Exception, SystemExit) as e:     # (vk_shaders may still find the Vulkan SDK's)
        say(f"Vulkan: the shader compiler could not be built: {e}")


def vulkan_shaders():
    """Before the game starts, when Vulkan is chosen: the shaders it needs are made on this PC, once (and after an update
    that changes them) - if the game itself says that this PC's graphics card can do Vulkan. The compiler for them is built
    first if it isn't there yet. Whatever isn't possible here, the game draws with Direct3D 11 then."""
    card = vulkan_chosen()
    if not card:
        return
    try:
        tr, folders = translator(), [DISC, BASE]
        if not hasattr(tr, "vk_shaders"):
            return
        path = next((p for p in (os.path.join(d, "native_vulkan.bin") for d in folders) if os.path.isfile(p)), "")
        if path and tr.vk_ready(path):
            return
        say("Vulkan is chosen, but its shaders aren't made yet. Asking the graphics card first...")
        p = subprocess.run([J(EXE), "--vulkan-check", card], cwd=BASE, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           text=True, errors="replace", timeout=60)
        answer = next((line for line in p.stdout.splitlines() if line.startswith("vulkan-check: ")), "")
        if not answer.startswith("vulkan-check: yes: ") or p.returncode:
            say("    No Vulkan here, Direct3D 11 draws: " + (answer[len("vulkan-check: no: "):] or f"the check ended with code {p.returncode & 0xFFFFFFFF:08X}"))
            return
        say("    " + answer[len("vulkan-check: yes: "):] + " can do it.")
        make_compiler()
        tr.vk_shaders(folders, say)
    except (Exception, SystemExit) as e:     # (never a reason not to play)
        say(f"Vulkan: its shaders could not be made, Direct3D 11 draws: {e}")


def closed_by_you():
    """The game's report says you closed it (the window, Alt+F4, the menu)."""
    try:
        with open(J("native_report.txt"), encoding="utf-8", errors="replace") as f:
            head = f.read(4000)
    except OSError:
        return False
    return "you closed" in head or "closed with Ctrl+C or the window" in head


def play(args):
    """Play, and keep learning: every time the game learns new code it is built in and started again."""
    rounds = 0
    while True:
        if not build():
            if not os.path.isfile(J(EXE)):
                return 1
            say("Playing the last working version.")
        vulkan_shaders()
        before = (read_learned(), [m[2] for m in read_modules()])
        say(f"\n=== {NAME} ===" + (f"  (learning round {rounds})" if rounds else ""))
        env = dict(os.environ, NATIVE_LAUNCHER="1")
        try:
            code = subprocess.run([J(EXE), *([DISC] if REPO else []), *args], cwd=BASE, env=env).returncode
        except KeyboardInterrupt:
            return 0
        code &= 0xFFFFFFFF
        learned_now = (read_learned(), [m[2] for m in read_modules()]) != before
        if learned_now and code != LEARN_CODE and (code in (0, 0xC000013A) or closed_by_you()):
            # New code was found while you played: the game ran it at once (the interpreter) and went on.
            # Build it in now, for next time, and don't start the game again: you closed it.
            say("\n=== The game found new code while you played (it ran it as it went). Building it in for next time ===")
            build()
            return 0
        if learned_now or code == LEARN_CODE:
            rounds += 1
            say(f"\n=== The game reached code that wasn't known yet. Adding it and building again (round {rounds}) ===")
            if rounds > 200:
                say("That's 200 rounds in a row: stopping here. Run this again to go on.")
                return 1
            continue
        if code in (0, 0xC000013A) or closed_by_you():
            return 0
        if what_it_knows()[3]["translator"] != load_state().get("translator"):
            say("\n=== A newer translator arrived: building it and starting again ===")
            continue
        say(f"\nThe game stopped (code {code:08X}). What happened is in native_report.txt.")
        return code


def open_window():
    """Run plainly (not from the window, no --play): the launcher window (tools/menu.c) comes first, as with the exe,
    unless its "This launcher at every start" says Skip. True: it is open (it plays through this file, --play)."""
    if getattr(sys, "frozen", False):
        return False
    try:
        with open(os.path.join(DISC, "native_menu.txt"), encoding="ascii", errors="replace") as f:
            if "menu=0" in f.read():
                return False
    except OSError:
        pass
    src = os.path.join(here(), "menu.c")
    if not os.path.isfile(src) or os.name != "nt":
        return False
    os.makedirs(BUILD, exist_ok=True)
    exe = os.path.join(BUILD, PREFIX + "_window.exe")
    if not os.path.isfile(exe) or os.path.getmtime(exe) < os.path.getmtime(src):
        say("Building the launcher window...")
        flags = ["-DGAME_TFU2"] if PREFIX == "TFU2PC" else []
        p = subprocess.run([find_zig(), "cc", "-target", "x86_64-windows-gnu", "-O2", "-municode", "-Wl,--subsystem,windows", *flags, src,
                            "-lgdi32", "-luser32", "-lshell32", "-ladvapi32", "-lole32", "-o", exe], capture_output=True, text=True)
        if p.returncode:
            say("The launcher window didn't build (playing straight away):\n" + (p.stderr or p.stdout)[-2000:])
            return False
        try:
            os.remove(exe[:-4] + ".pdb")
        except OSError:
            pass
    env = dict(os.environ, NATIVE_GAME_DIR=DISC,
               NATIVE_BUILDER_CMD=f'"{sys.executable}" "{os.path.abspath(__file__)}" --play')
    if REPO:                                   # the window shows this build (the exe and translator here), not the game folder's
        env["NATIVE_BUILD_DIR"] = BASE
    if REPO:
        env["NATIVE_DISC_PATH_FILE"] = os.path.join(BASE, "disc_path.txt")
    subprocess.Popen([exe], env=env, cwd=DISC)
    return True


def main(argv):
    if sys.stdout:                             # a folder name the output can't spell must not stop the build
        sys.stdout.reconfigure(errors="replace")
    os.system("")                              # ANSI on in the Windows console
    if os.name == "nt":
        os.system(f"title {PREFIX} launcher")
    say(f"{NAME} - native PC port  (folder {BASE})" + (f"\n  testing from the repository, disc read from {DISC}" if REPO else "") + "\n")
    try:
        unpack_bundled()
        if "--build" in argv:
            return 0 if build() else 1
        if "--clean" in argv:
            return 0 if build(clean=True) else 1
        if not argv and open_window():
            return 0
        return play([a for a in argv if a not in ("--play", "--native", "--auto")])   # (--native, --auto: the old launcher's names)
    except SystemExit as e:
        say(str(e))
        if not argv:
            input("\nPress Enter to close...")
        return 1


if __name__ == "__main__":
    code = main(sys.argv[1:])
    if code and not sys.argv[1:]:
        input("\nPress Enter to close...")
    sys.exit(code)
