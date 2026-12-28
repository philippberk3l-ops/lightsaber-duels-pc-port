"""Builds glslang.exe, the compiler that makes the Vulkan renderer's shaders on each player's PC. Nothing is downloaded.

    python tools/make_glslang.py [folder to put it in]
    python tools/make_glslang.py --compare <glslang-16.0.0.tar.gz>

Its source is beside this file (glslang-16.0.0-source.tar.xz) and is compiled with Zig. Puts glslang.exe and
GLSLANG_LICENSE.txt into the folder (or beside dol2c.py, where tools/launcher.py looks for them). Normally not needed by
hand: launcher.py uses this when Vulkan is chosen, the graphics card can do it and there's no compiler yet. A release
carries this file and the source, and does the same.

The source is the Khronos Group's own release, unchanged, without the parts that aren't built (its tests above all).
--compare checks that: give it the release's archive, which you can get from
https://github.com/KhronosGroup/glslang/archive/refs/tags/16.0.0.tar.gz
Works with Python 3.8 or newer. If it fails, native_glslang_log.txt in that folder says why."""
import concurrent.futures as cf
import glob
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import traceback

VERSION = "16.0.0"
SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "glslang-%s-source.tar.xz" % VERSION)
SHA256 = "9798828f46b1ab54931a66d13208bece70302dabbbb2390a12655a033376b764"
# (-Os: with -O2 one file, SPIRV/doc.cpp, takes more than 6 GB of memory to compile)
FLAGS = ["-target", "x86_64-windows-gnu", "-Os", "-std=c++17", "-fno-rtti", "-fno-exceptions", "-w", "-DNDEBUG", "-DENABLE_SPIRV",
         "-DENABLE_HLSL", "-DENABLE_OPT=0", "-DGLSLANG_OSINCLUDE_WIN32", "-DWIN32_LEAN_AND_MEAN", "-DNOMINMAX"]
SOURCES = ["glslang/GenericCodeGen/*.cpp", "glslang/MachineIndependent/*.cpp", "glslang/MachineIndependent/preprocessor/*.cpp",
           "glslang/HLSL/*.cpp", "glslang/CInterface/*.cpp", "glslang/ResourceLimits/*.cpp", "glslang/OSDependent/Windows/*.cpp",
           "SPIRV/*.cpp", "SPIRV/CInterface/*.cpp", "StandAlone/StandAlone.cpp"]


def zig():
    """how to start Zig: the one a release unpacked beside dol2c.py, or an installed one"""
    mine = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "zig", "zig.exe")
    if os.path.isfile(mine):
        return [mine]
    if shutil.which("zig"):
        return ["zig"]
    for d, _, files in os.walk(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")):
        if "zig.exe" in files:
            return [os.path.join(d, "zig.exe")]
    sys.exit("Zig not found: install it with  winget install zig.zig")


def run(cmd, cwd, **how):
    p = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", **how)
    if p.returncode:
        raise RuntimeError(" ".join(cmd[-3:]) + ":\n" + (p.stderr or p.stdout)[-3000:])


def get_source(source=SOURCE):
    with open(source, "rb") as f:
        data = f.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise RuntimeError("%s isn't as it came (its checksum differs): nothing was built" % source)
    return data


def compare(official):
    """every file of our archive is the same in the release's own one"""
    with tarfile.open(fileobj=io.BytesIO(get_source())) as ours, tarfile.open(official) as theirs:
        names = ours.getnames()
        other = [n for n in names if ours.extractfile(n).read() != theirs.extractfile(n).read()]
    print("Different: " + ", ".join(other) if other else "All %d files are the same as in %s." % (len(names), official))
    return 1 if other else 0


def make(out, cc=None, source=SOURCE, **how):
    """how: more for each compiler call (launcher.py: with a low priority)"""
    cc = cc or zig()
    print("Building the shader compiler (glslang %s) from its source..." % VERSION, flush=True)
    data = get_source(source)
    tmp = tempfile.mkdtemp(prefix="glslang_")
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            t.extractall(tmp, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))   # (older Pythons: no filter)
        src = os.path.join(tmp, "glslang-" + VERSION)
        inc = os.path.join(tmp, "made", "glslang")        # the two headers its own build makes
        os.makedirs(inc)
        with open(os.path.join(src, "build_info.h.tmpl"), encoding="utf-8") as f:
            text = f.read()
        for name, v in zip(("@major@", "@minor@", "@patch@", "@flavor@"), VERSION.split(".") + [""]):
            text = text.replace(name, v)
        with open(os.path.join(inc, "build_info.h"), "w", encoding="utf-8") as f:
            f.write(text)
        script = os.path.join(src, "gen_extension_headers.py")   # (run in here: a release has no Python to start)
        with open(script, encoding="utf-8") as f:
            its = {"__name__": "gen_extension_headers"}
            exec(compile(f.read(), script, "exec"), its)
        its["generate_main"](sorted(glob.glob(os.path.join(src, "glslang", "ExtensionHeaders", "*.glsl"))), os.path.join(inc, "glsl_intrinsic_header.h"))
        files = sorted(os.path.relpath(f, src) for s in SOURCES for f in glob.glob(os.path.join(src, *s.split("/"))))
        print("Compiling %d files with Zig. This takes a few minutes, the first file the longest:" % len(files), flush=True)
        objs = ["o%03d.o" % i for i in range(len(files))]
        one = lambda j: run([*cc, "c++", *FLAGS, "-I.", "-I" + os.path.join("..", "made"), "-c", j[0], "-o", j[1]], src, **how)
        with cf.ThreadPoolExecutor(max(1, min(8, (os.cpu_count() or 2) - 1))) as pool:
            jobs = [pool.submit(one, j) for j in zip(files, objs)]
            try:
                for i, job in enumerate(cf.as_completed(jobs)):
                    job.result()
                    print("\r  %d of %d done " % (i + 1, len(files)), end="", flush=True)
            except BaseException:
                for job in jobs:
                    job.cancel()
                raise
        print("\n  putting it together...", flush=True)
        run([*cc, "c++", "-target", "x86_64-windows-gnu", "-Os", "-s", *objs, "-o", "glslang.exe"], src, **how)
        with open(os.path.join(src, "LICENSE.txt"), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(src, "SPIRV", "spirv.hpp11"), encoding="utf-8") as f:
            spirv = f.read()
        text = ("glslang %s by the Khronos Group and others (https://github.com/KhronosGroup/glslang), unchanged. It makes the shaders\n"
                "for the Vulkan renderer on your PC. Its licences:\n\n" % VERSION + text +
                "\n" + "-" * 80 + "\nThe SPIR-V header in it (SPIRV/spirv.hpp11):\n" + "-" * 80 + "\n\n" + re.match(r"(?://[^\n]*\n|\s*\n)*", spirv).group(0))
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "GLSLANG_LICENSE.txt"), "w", encoding="utf-8") as f:
            f.write(text)
        to = os.path.join(out, "glslang.exe")
        shutil.copyfile(os.path.join(src, "glslang.exe"), to + ".new")   # (never half a program there)
        os.replace(to + ".new", to)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("Done: %s" % os.path.join(out, "glslang.exe"), flush=True)


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--compare":
        return compare(sys.argv[2])
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log = os.path.join(out, "native_glslang_log.txt")
    try:
        make(out)
        if os.path.isfile(log):
            os.remove(log)
        return 0
    except (Exception, SystemExit) as e:
        text = "Python %s\n%s" % (sys.version, str(e) if isinstance(e, SystemExit) else traceback.format_exc())
        print("\nNOT DONE: %s" % (str(e) or type(e).__name__), flush=True)
        try:
            os.makedirs(out, exist_ok=True)
            with open(log, "w", encoding="utf-8") as f:
                f.write(text)
            print("The details are in %s" % log)
        except OSError:
            print(text)
        return 1


if __name__ == "__main__":
    sys.exit(main())
