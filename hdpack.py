"""HD texture pack maker for the Wii ports (The Force Unleashed II, Lightsaber Duels).

Makes upscaled copies of the pictures the game dumped, under the names the port looks for,
so the game shows them instead of its own. Everything stays on your PC: the pack is made
from your copy of the game and must not be shared or committed.

    1. Dump: make the folder <Game>_textures\\dump next to the game's exe and play; every
       picture the game shows is saved there once (tex_<w>x<h>_<fingerprint>_<format>.bmp).
    2. Run:  python hdpack.py <the game's DATA folder>
       It finds TFU2PC_textures or LightsaberDuelsPC_textures there, upscales what is in its
       dump folder (and in any --dump folders) and writes the results next to the dump.
       Run it again after playing more: pictures already made are skipped.
    3. Take the pack out again:  python hdpack.py <folder> --remove
       (only the pictures this script made; your own replacements stay.)

Upscaler: Real-ESRGAN (realesrgan-ncnn-vulkan.exe, uses the graphics card) when given with
--upscaler or found in tools\\realesrgan next to this script; otherwise Lanczos with a light
sharpening, which is quick but only smooths. Small see-through pictures (32 pixels or less:
buttons, menu gradients) always get the second, because Real-ESRGAN changes their shape.

Left out: video frames (large 8-bit grey pictures: the Bink Y/U/V planes) and pictures
under 8 pixels. Pictures you made yourself (a .bmp of the same name that this script
didn't write) are never touched.
"""
import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image, ImageFilter

NAME = re.compile(r"^tex_(\d+)x(\d+)_([0-9A-F]{16})_(\d+)\.bmp$")
MADE = "hdpack_made.txt"            # the pictures this script wrote, one name a line
GAMES = ("TFU2PC_textures", "LightsaberDuelsPC_textures")


def is_video(w, h, fmt):
    """Bink frames arrive as three 8-bit grey (I8, format 1) planes, 320 wide or more."""
    return fmt == 1 and w >= 320


def find_pack_dir(data):
    for g in GAMES:
        p = os.path.join(data, g)
        if os.path.isdir(p):
            return p
    if os.path.basename(os.path.normpath(data)) in GAMES:
        return data
    sys.exit(f"No {' or '.join(GAMES)} folder in {data}")


def find_upscaler(given):
    if given:
        if not os.path.isfile(given):
            sys.exit(f"No upscaler at {given}")
        return given
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "realesrgan", "realesrgan-ncnn-vulkan.exe")
    return here if os.path.isfile(here) else shutil.which("realesrgan-ncnn-vulkan")


def save_bmp(path, rgba):
    """32-bit .bmp, bottom row first, see-through in the fourth byte (what the ports read)."""
    h, w = rgba.shape[:2]
    bgra = rgba[::-1, :, [2, 1, 0, 3]].astype(np.uint8)
    data = bgra.tobytes()
    head = struct.pack("<2sIHHI", b"BM", 54 + len(data), 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 32, 0, len(data), 2835, 2835, 0, 0)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(head + info + data)
    os.replace(tmp, path)


def pad_for(w, h):
    return max(4, min(w, h) // 8)


def padded(arr, pad, wrap):
    widths = ((pad, pad), (pad, pad)) + (((0, 0),) if arr.ndim == 3 else ())
    return np.pad(arr, widths, mode="wrap" if wrap else "edge")


def lanczos(img, scale):
    w, h = img.size
    big = img.resize((w * scale, h * scale), Image.LANCZOS)
    return big.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))


def plan(pack, dumps, force, max_side, scale):
    made = set()
    mp = os.path.join(pack, MADE)
    if os.path.isfile(mp):
        made = {l.strip() for l in open(mp, encoding="utf-8") if l.strip()}
    todo, seen, skipped = [], set(), {"video": 0, "small": 0, "yours": 0, "done": 0}
    for d in dumps:
        if not os.path.isdir(d):
            print(f"  (no folder {d})")
            continue
        for f in sorted(os.listdir(d)):
            m = NAME.match(f)
            if not m or f in seen:
                continue
            seen.add(f)
            w, h, fmt = int(m[1]), int(m[2]), int(m[4])
            if is_video(w, h, fmt):
                skipped["video"] += 1
                continue
            if min(w, h) < 8:
                skipped["small"] += 1
                continue
            out = os.path.join(pack, f)
            if os.path.exists(out) and f not in made:
                skipped["yours"] += 1
                continue
            if f in made and os.path.exists(out) and not force:
                skipped["done"] += 1
                continue
            s = scale
            while s > 1 and max(w, h) * s > max_side:
                s //= 2
            if s < 2:
                skipped["small"] += 1       # (already as large as allowed)
                continue
            todo.append((f, os.path.join(d, f), s))
    return todo, made, skipped


def run_esrgan(exe, model, items, work):
    """items: (key, PIL RGB image, scale). One run per scale over a folder: much quicker than one per picture."""
    out = {}
    for s in sorted({s for _, _, s in items}):
        src, dst = os.path.join(work, f"in{s}"), os.path.join(work, f"out{s}")
        os.makedirs(src, exist_ok=True)
        os.makedirs(dst, exist_ok=True)
        keys = [(k, im) for k, im, sc in items if sc == s]
        for k, im in keys:
            im.save(os.path.join(src, k + ".png"))
        # x4 models upscale by 4: for 2 the result is halved again (sharper than a 2x model would be)
        cmd = [exe, "-i", src, "-o", dst, "-n", model, "-s", "4", "-f", "png"]
        r = subprocess.run(cmd, cwd=os.path.dirname(exe), capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"Real-ESRGAN failed ({r.returncode}):\n{r.stderr[-2000:]}")
        for k, im in keys:
            big = Image.open(os.path.join(dst, k + ".png")).convert("RGB")
            if s != 4:
                big = big.resize((im.width * s, im.height * s), Image.LANCZOS)
            out[k] = big
    return out


def make(pack, todo, made, exe, model):
    jobs = []        # (name, w, h, scale, pad, has_alpha, rgb image, alpha image)
    for name, path, s in todo:
        im = Image.open(path).convert("RGBA")
        a = np.asarray(im)
        alpha = a[:, :, 3]
        has_alpha = bool((alpha < 255).any()) and bool(alpha.any())
        pad = pad_for(im.width, im.height)
        rgb = Image.fromarray(padded(a[:, :, :3], pad, wrap=not has_alpha))
        al = Image.fromarray(padded(alpha, pad, wrap=False)).convert("RGB") if has_alpha else None
        jobs.append((name, im.width, im.height, s, pad, has_alpha, rgb, al))
    # Small see-through pictures are buttons, menu corners and soft gradients. Real-ESRGAN guesses there: it made
    # an O of the C button and hard bands of the gradients. Those stay with Lanczos.
    ai = [bool(exe) and not (j[5] and min(j[1], j[2]) <= 32) for j in jobs]
    big = {}
    if any(ai):
        with tempfile.TemporaryDirectory(prefix="hdpack_") as work:
            items = [(f"c{i}", j[6], j[3]) for i, j in enumerate(jobs) if ai[i]]
            items += [(f"a{i}", j[7], j[3]) for i, j in enumerate(jobs) if ai[i] and j[5]]
            big = run_esrgan(exe, model, items, work)
    for i, j in enumerate(jobs):
        if not ai[i]:
            big[f"c{i}"] = lanczos(j[6], j[3])
            if j[5]:
                big[f"a{i}"] = j[7].resize((j[7].width * j[3], j[7].height * j[3]), Image.LANCZOS)
    with open(os.path.join(pack, MADE), "a", encoding="utf-8") as log:
        for i, (name, w, h, s, pad, has_alpha, _, _) in enumerate(jobs):
            p = pad * s
            rgb = np.asarray(big[f"c{i}"])[p:p + h * s, p:p + w * s]
            if has_alpha:
                al = np.asarray(big[f"a{i}"].convert("L"))[p:p + h * s, p:p + w * s]
                was = np.asarray(jobs[i][7].convert("L"))[pad:pad + h, pad:pad + w].astype(float)
                if np.abs(al.reshape(h, s, w, s).mean((1, 3)) - was).mean() > 4:
                    # soft little shapes come out thinner than the game's: smooth is better there
                    soft = jobs[i][7].resize((jobs[i][7].width * s, jobs[i][7].height * s), Image.LANCZOS)
                    al = np.asarray(soft.convert("L"))[p:p + h * s, p:p + w * s]
            else:
                al = np.full(rgb.shape[:2], 255, np.uint8)
            save_bmp(os.path.join(pack, name), np.dstack([rgb, al]))
            if name not in made:
                log.write(name + "\n")
                made.add(name)
    return len(jobs)


def remove(pack):
    mp = os.path.join(pack, MADE)
    if not os.path.isfile(mp):
        print("Nothing to take out: no pack made here.")
        return
    n = 0
    for l in open(mp, encoding="utf-8"):
        p = os.path.join(pack, l.strip())
        if l.strip() and os.path.isfile(p):
            os.remove(p)
            n += 1
    os.remove(mp)
    print(f"Took out {n} pictures.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data", help="the game's DATA folder (or its *_textures folder)")
    ap.add_argument("--dump", action="append", default=[], help="another folder of dumped pictures (more than one allowed)")
    ap.add_argument("--scale", type=int, default=4, choices=(2, 4))
    ap.add_argument("--max", type=int, default=1024, help="largest side of a result (memory: the ports keep pictures in RAM)")
    ap.add_argument("--upscaler", help="realesrgan-ncnn-vulkan.exe")
    ap.add_argument("--model", default="realesrgan-x4plus", help="Real-ESRGAN model (realesrgan-x4plus, realesrgan-x4plus-anime)")
    ap.add_argument("--lanczos", action="store_true", help="don't use Real-ESRGAN even if it is there")
    ap.add_argument("--force", action="store_true", help="make the pictures this script made before again")
    ap.add_argument("--remove", action="store_true", help="take the pack out")
    args = ap.parse_args()
    pack = find_pack_dir(args.data)
    if args.remove:
        remove(pack)
        return
    exe = None if args.lanczos else find_upscaler(args.upscaler)
    todo, made, skipped = plan(pack, [os.path.join(pack, "dump")] + args.dump, args.force, args.max, args.scale)
    print(f"{pack}: {len(todo)} to make; left out: {skipped['video']} video frames, {skipped['small']} small, "
          f"{skipped['yours']} of your own, {skipped['done']} made before")
    print("Upscaler: " + (f"Real-ESRGAN ({args.model})" if exe else "Lanczos (no Real-ESRGAN found)"))
    if todo:
        print(f"Made {make(pack, todo, made, exe, args.model)} pictures.")


if __name__ == "__main__":
    main()
