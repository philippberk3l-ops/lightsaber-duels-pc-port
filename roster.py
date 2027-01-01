"""Twelve more fighters, a download of their own: Starkiller, Qui-Gon Jinn, the Shadow Guard with his lance, Darth Sidious, Darth Maul, General Kota,
Anakin Skywalker and Obi-Wan Kenobi as in Episode 3, Kento Marek, Darth Desolous, Luke Skywalker as in Episode 6 and the Mace Windu of The Force Unleashed. They are put together on your
PC from two of your own Wii discs: bodies, surfaces and weapons from The Force Unleashed (only read), moves from this game. Nothing of either
game is in here, and what comes out stays on your PC. Where the copy of The Force Unleashed lies stands in tfu_wii.txt beside the game (one
line: the folder); without it they aren't there. With it Darth Vader gets his real surfaces too. magnaguard.py calls this file."""
import bisect, math, os, re, shutil, struct, subprocess, types, zipfile, zlib
import glm2wii
import magnaguard as M
import mdbody
import tfu2body
import vader as V
from magnaguard import ANA, WEAPON, Anim, u32

NOTE, BIG = "tfu_wii.txt", "data_wi.rkv"


def tfu(files):
    """The big archive of The Force Unleashed, or None."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(files)), NOTE), encoding="utf-8-sig") as f:
            top = f.readline().strip().strip('"')
    except OSError:
        return None
    if top and top.lower().endswith(".rkv") and os.path.isfile(top): return top
    for way in ("", "files", "DATA/files", "DATA"):
        p = os.path.join(top, way, BIG)
        if top and os.path.isfile(p): return p
    return None


# ---------------------------------------------------------------- bodies: the other game's kind of file -> this game's
# Both games draw alike, but each point there hangs on two bones (16 bytes) and here on four (20), and here the .mdl also has the turn of each bone.

def pad32(b): return b + bytes(-len(b) % 32)


def points20(po):
    out = bytearray()
    for k in range(0, len(po) - 15, 16):
        p = po[k:k + 16]
        if any(p): out += p[:15] + bytes((255 - p[14], p[13], p[13], 0, 0))
    return bytes(out)


def corners(dl):
    """The strips of a drawing list: [(place of the first corner, how many, bytes for each)]."""
    out, at = [], 0
    while at < len(dl) and dl[at] in (0x98, 0x9A):
        n, w = struct.unpack_from(">H", dl, at + 1)[0], 9 if dl[at] == 0x98 else 15
        out.append((at + 3, n, w))
        at += 3 + n * w
    return out


def plain(dl):
    """Without what the fine relief needs: what M.portrait reads."""
    out = bytearray()
    for at, n, w in corners(dl):
        out += b"\x98" + struct.pack(">H", n) + b"".join(dl[at + w * k:at + w * k + 5] + dl[at + w * k + w - 4:at + w * k + w] for k in range(n))
    return pad32(bytes(out))


def part20(g, o, flat=False):
    h, (dl, co, po, uv) = M.part(g, o)
    if h[4] != 0xFFFF: po = pad32(points20(po))
    elif flat: po = pad32(b"".join(po[k:k + 12] + bytes(8) for k in range(0, len(po) - 11, 12)))
    bl = [plain(dl) if flat else dl, co, po, uv]
    return struct.pack(">6HI4I", *h[:5], h[5] & ~0x80 if flat else h[5], 0, *map(len, bl)) + b"".join(bl)


def lists(a, g):
    """Where the parts lie: the place in the table and in the .mdg, and the material's name."""
    ob, mt, tab, mats = *struct.unpack_from(">2H", a, 4), u32(a, 0x68), u32(a, 0x54)
    out = []
    for i in range(ob * mt):
        o = u32(a, tab + 4 * i)
        if 0 < o < len(g) and struct.unpack_from(">6H", g, o)[3]: out.append((o, M.text(a, u32(a, mats + 4 * (i // ob)))))
    return out


def convert(a, g, rot=lambda i: None, extra=(), flat=False):
    """The .mdl and .mdg of the other game -> this game's. rot(i): the turn of bone i (48 bytes); extra: heads of bones to add."""
    B, ta = struct.unpack_from(">H", a, 8)[0], u32(a, 0x5C)
    if not B: ta = -1
    hi, d = ta + 16 * B, 48 * B + 64 * len(extra)
    ob, mt, tab = *struct.unpack_from(">2H", a, 4), u32(a, 0x68)
    at, new, end = {}, bytearray(g[:32]), 32
    for o in sorted({o for o, _ in lists(a, g)}):
        end = max(end, o + 32 + sum(struct.unpack_from(">4I", g, o + 16)))
        at[o] = len(new)
        new += part20(g, o, flat)
    if len(g) > end:                                      # the body that cloth swings against
        by, e = len(new) - end, bytearray(g[end:])
        if B: struct.pack_into(">2I", e, 8, *(x + by for x in struct.unpack_from(">2I", e, 8)))
        at[end] = len(new)
        new += e
    none = struct.pack(">12f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
    skip, out = {0x70 + 64 * i + 0x2C for i in range(ob)}, bytearray()
    for o in range(0, len(a) & ~3, 4):
        if o == ta:
            for i in range(B): out += (rot(i) or none) + a[ta + 16 * i:ta + 16 * i + 16]
            for p in extra: out += none + struct.pack(">4f", *p[:3], 1)
        if B and ta <= o < hi: continue
        v = u32(a, o)
        if tab <= o < tab + 4 * ob * mt: v = at.get(v, v)
        elif not B or o in skip: pass
        elif len(g) > end and v == end and o > hi: v = at[end]
        elif o >= 0x50 and hi <= v <= len(a): v += d
        out += struct.pack(">I", v)
    out += a[len(a) & ~3:]
    struct.pack_into(">H", out, 8, B + len(extra))
    return bytes(out), bytes(new)


# ---------------------------------------------------------------- arms: the Shadow Guard stands with his arms down, everybody here with them out

def cross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
def dot(a, b): return sum(x * y for x, y in zip(a, b))
def sub(a, b): return tuple(x - y for x, y in zip(a, b))
def unit(a): n = math.sqrt(dot(a, a)) or 1.0; return tuple(x / n for x in a)
def turned(R, v): return tuple(dot(r, v) for r in R)
def times(A, B): return tuple(tuple(sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)) for i in range(3))
SAME = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def between(a, b):
    """The shortest turn from direction a to direction b."""
    a, b = unit(a), unit(b)
    v, c = cross(a, b), dot(a, b)
    if c < -0.9999: raise ValueError("a turn right round")
    K = ((0, -v[2], v[1]), (v[2], 0, -v[0]), (-v[1], v[0], 0))
    KK = times(K, K)
    return tuple(tuple(SAME[i][j] + K[i][j] + KK[i][j] / (1 + c) for j in range(3)) for i in range(3))


def frame(a, b):
    """Three directions at right angles: along a, b as near as can be."""
    x = unit(a)
    z = unit(cross(x, b))
    return x, cross(z, x), z


def close_robe(a, g, him, top=150.0, under=2.5):
    """The Shadow Guard's robe has no back, no breast and no front there. But the closed body that throws his shadow has the whole robe: what of it
    is robe goes under the parts that are there, with the cloth's picture."""
    name = [re.sub("^z_a[0-9]*_", "", b["name"].lower()) for b in him.bones]
    whole = {o: o + 32 + sum(struct.unpack_from(">4I", g, o + 16)) for o, _ in lists(a, g)}
    end = max(whole.values())
    n, m, p, q = struct.unpack_from(">4I", g, end)
    if p != end + 32 or q + 16 * m > len(g): raise ValueError("another shadow than expected")
    at, on = zip(*((v[:3], v[3]) for v in (struct.unpack_from(">3fI", g, p + 16 * k) for k in range(n))))
    faces = {}
    for k in range(m):                                    # an edge, and the corner on either side of it
        u, v, x, y = struct.unpack_from(">4I", g, q + 16 * k)
        for c in ((u, v, x), (v, u, y)):
            if max(c) < n: faces.setdefault(tuple(sorted(c)), c)
    faces, out = list(faces.values()), [(0.0, 0.0, 0.0)] * n
    around = [cross(sub(at[v], at[u]), sub(at[w], at[u])) for u, v, w in faces]
    if sum(dot(at[c[0]], r) for c, r in zip(faces, around)) < 0: around = [tuple(-x for x in r) for r in around]
    for c, r in zip(faces, around):
        for k in c: out[k] = tuple(x + y for x, y in zip(out[k], r))
    out = [unit(r) for r in out]
    robe = lambda k: at[k][1] < top and name[on[k]].startswith(("pelvis", "thigh", "calf", "waist", "chest", "spine", "bicep", "neck", "toes"))
    faces = [c for c in faces if all(map(robe, c)) and max(at[k][1] for k in c) > 30]
    if len(faces) < 40: raise ValueError("no robe in the shadow")
    o = next(o for o, mat in sorted(lists(a, g)) if mat == "A061_EmpDesciple01" and struct.unpack_from(">H", g, o)[0] > 200)
    h, (dl, co, po, uv) = M.part(g, o)
    dl = dl[:max(k + c * w for k, c, w in corners(dl))]
    while not any(po[-16:]): po = po[:-16]
    colour, first, seen = dl[corners(dl)[0][0] + 11:][:2], len(po) // 16, len(uv) // 4
    used = sorted({k for c in faces for k in c})
    for k in used:
        b = name[on[k]]                                   # the hem goes with the leg, not with the toes
        b = name.index("calf" + b[-1]) if b.startswith("toes") else on[k]
        po += struct.pack(">3f4B", *(x - under * r for x, r in zip(at[k], out[k])), b, b, 255, 0)
        turn = abs(math.atan2(at[k][0], at[k][2])) / math.pi
        uv += struct.pack(">2h", round(4096 * (0.32 + 0.3 * turn)), round(4096 * (0.02 + 0.75 * (150 - at[k][1]) / 150)))
    for c in faces:
        r = cross(sub(at[c[1]], at[c[0]]), sub(at[c[2]], at[c[0]]))
        if dot(r, out[c[0]]) + dot(r, out[c[1]]) + dot(r, out[c[2]]) < 0: c = (c[0], c[2], c[1])
        dl += b"\x9A\0\x03"
        for k in c:
            side = unit((out[k][2], 0.0, -out[k][0]))
            i = used.index(k)
            dl += struct.pack(">H9b", first + i, *(round(63 * x) for v in (out[k], side, cross(out[k], side)) for x in v)) + colour + struct.pack(">H", seen + i)
    bl = [pad32(x) for x in (dl, co, po, uv)]
    new = struct.pack(">6HI4I", h[0] + 3 * len(faces), h[1] + len(faces), h[2], h[3] + len(faces), *h[4:7], *map(len, bl)) + b"".join(bl)
    more = len(new) - (whole[o] - o)
    a, g = bytearray(a), bytearray(g[:o] + new + g[whole[o]:])
    tab = u32(a, 0x68)
    places = [tab + 4 * k for k in range(struct.unpack_from(">H", a, 4)[0] * struct.unpack_from(">H", a, 6)[0])]
    places += [k for k in range(tab, len(a) - 3, 4) if k not in places and u32(a, k) == end]
    for k in places:
        if o < u32(a, k) <= end: struct.pack_into(">I", a, k, u32(a, k) + more)
    struct.pack_into(">2I", g, end + more + 8, p + more, q + more)
    return bytes(a), bytes(g)


def own_cloth(a, g, names=(b"P_A061_Front", b"P_A061Back"), old="A061_EmpDesciple01", new="Standard_12"):
    """The Shadow Guard's two swinging cloths take the surface that nothing else there uses: so it can be a darker one."""
    a, mats = bytearray(a), u32(a, 0x54)
    all_ = [M.text(a, u32(a, mats + 4 * i)) for i in range(struct.unpack_from(">H", a, 6)[0])]
    for name in names:
        head = a.index(name + b"\0") - 48
        many, at = struct.unpack_from(">2I", a, head + 24)
        if not 0 < many < 500 or {u32(a, at + 16 * k + 4) for k in range(many)} != {all_.index(old)}: raise ValueError("another cloth than expected")
        for k in range(many): struct.pack_into(">I", a, at + 16 * k + 4, all_.index(new))
    return bytes(a), g


def raise_arms(a, g, him, like):
    """Turns arms, hands and fingers until every bone points where the same bone of `like` points (both seen from the front)."""
    short = lambda n: n[7:].lower()
    to = {short(b["name"]): tuple(b["head"][:3]) for b in like.bones}
    head = [tuple(b["head"][:3]) for b in him.bones]
    at = {short(b["name"]): i for i, b in enumerate(him.bones)}
    R, new = [SAME] * len(head), list(head)
    for i, b in enumerate(him.bones):
        if b["parent"] == 255: continue
        n, p = short(b["name"]), b["parent"]
        R[i] = R[p]
        new[i] = tuple(x + y for x, y in zip(new[p], turned(R[p], sub(head[i], head[p])))) if R[p] is not SAME else head[i]
        m = re.fullmatch(r"(bicep|forearm|hand|index01|index02|middle01|middle02|pinky01|pinky02|third01|third02|thumb01|thumb02)([lr])", n)
        if not m: continue
        nxt = {"bicep": "forearm", "forearm": "hand", "hand": "middle01"}.get(m[1], m[1][:-1] + "2" if m[1][-1] == "1" else m[1][:-1] + "3") + m[2]
        mine, want = sub(head[at[nxt]], head[i]), sub(to[nxt], to[n])
        if m[1] == "hand":                                # the palm too
            A = frame(mine, sub(head[at["index01" + m[2]]], head[at["pinky01" + m[2]]]))
            B = frame(want, sub(to["index01" + m[2]], to["pinky01" + m[2]]))
            R[i] = tuple(tuple(sum(B[k][r] * A[k][c] for k in range(3)) for c in range(3)) for r in range(3))
        else:
            R[i] = times(between(turned(R[p], mine), want), R[p])
    put = lambda i, v: tuple(x + y for x, y in zip(new[i], turned(R[i], sub(v, head[i]))))
    a, g = bytearray(a), bytearray(g)
    for i, b in enumerate(him.bones):
        b["head"] = list(new[i]) + list(b["head"][3:])
        struct.pack_into(">3f", a, u32(a, 0x5C) + 16 * i, *new[i])
    t = u32(a, 0x58)
    for k in range(struct.unpack_from(">H", a, 0x0A)[0]):  # the places on him that hang on an arm
        o = u32(a, t + 4 * k)
        i = a[o + 20]
        if i < len(R) and R[i] is not SAME:
            p = put(i, struct.unpack_from(">3f", a, o))
            struct.pack_into(">3f", a, o, *p)
            if a[o + 22] & 2: struct.pack_into(">3f", a, o + 80, *p)
    for o in {o for o, _ in lists(bytes(a), bytes(g))}:
        h = struct.unpack_from(">6HI4I", g, o)
        if h[4] == 0xFFFF: continue                       # hangs on one bone as a whole: his head
        dl, po = o + 32, o + 32 + h[7] + h[8]
        on = []
        for k in range(h[9] // 16):
            q = po + 16 * k
            v, (i, j, w) = struct.unpack_from(">3f", g, q), g[q + 12:q + 15]
            on.append((i, j, w / 255))
            if not any(g[q:q + 16]) or (R[i] is SAME and R[j] is SAME): continue
            struct.pack_into(">3f", g, q, *(x * w / 255 + y * (1 - w / 255) for x, y in zip(put(i, v), put(j, v))))
        for at_, n, w in corners(bytes(g[dl:dl + h[7]])):
            for k in range(n):
                q = dl + at_ + w * k
                i, j, f = on[struct.unpack_from(">H", g, q)[0]]
                if R[i] is SAME and R[j] is SAME: continue
                for e in range(q + 2, q + w - 4, 3):
                    v = struct.unpack_from(">3b", g, e)
                    s = tuple(x * f + y * (1 - f) for x, y in zip(turned(R[i], v), turned(R[j], v)))
                    s = [x * math.sqrt(dot(v, v)) for x in unit(s)]
                    struct.pack_into(">3b", g, e, *(max(-127, min(127, round(x))) for x in s))
    return bytes(a), bytes(g)


# ---------------------------------------------------------------- moves

LIKE = {k.lower(): v.lower() for k, v in V.LIKE.items()}
LIKE.update({"headanims": "headanims", "lipanims": "lipanims", "jaw": "jaw"})
for s in "lr": LIKE.update({"eyeball" + s: s + "_eye", "eyelidtop" + s: s + "_eyelidupper", "eyelidbottom" + s: s + "_eyelidlower"})


def missing(him):
    """The bones that film scenes ask for by name and he has not: [(name, the bone it hangs on)]."""
    has = {b["name"][7:].lower() for b in him.bones}
    return [(n, on.lower()) for n, on in V.EXTRA if n.lower() not in has]


def sized(a, g, s):
    """A bigger (or smaller) body: bones, points, places for effects, the shadow, and the boxes around it all."""
    a, g = bytearray(a), bytearray(g)
    def grow(b, o, n=3): struct.pack_into(">%df" % n, b, o, *(s * x for x in struct.unpack_from(">%df" % n, b, o)))
    know = u32(a, 0x60)
    if any(a[know + 16 * i:know + 16 * i + 2] == b"\0\2" for i in range(struct.unpack_from(">H", a, 0x0C)[0])): raise ValueError("a body with swinging cloth keeps its size")
    for o in [0x30] + [u32(a, 0x50) + 64 * i for i in range(struct.unpack_from(">H", a, 4)[0])]: grow(a, o, 7)
    for i in range(struct.unpack_from(">H", a, 8)[0]): grow(a, u32(a, 0x5C) + 16 * i)
    for o in {u32(a, u32(a, 0x58) + 4 * k) for k in range(struct.unpack_from(">H", a, 0x0A)[0])}:
        grow(a, o)
        if a[o + 22] & 2: grow(a, o + 80)
    end = 32
    for o in {o for o, _ in lists(bytes(a), bytes(g))}:
        h = struct.unpack_from(">6HI4I", g, o)
        p, each = o + 32 + h[7] + h[8], 12 if h[4] == 0xFFFF else 16
        for k in range(h[9] // each): grow(g, p + each * k)
        end = max(end, o + 32 + sum(h[7:]))
    if len(g) > end:
        n, _, p, _ = struct.unpack_from(">4I", g, end)
        for k in range(n): grow(g, p + 16 * k)
    return bytes(a), bytes(g)


def moved(donor, him, spans, prop, hold):
    """His bones with the donor's moves (as vader.py does it). prop: the donor's bone for the weapon; hold: where he holds it."""
    by = {b["name"][7:].lower() if b["name"][:7].lower() == "z_a000_" else b["name"].lower(): b for b in donor.bones}
    up = {b["name"]: donor.bones[b["parent"]]["name"] if b["parent"] != 255 else None for b in donor.bones}
    want = dict(LIKE, weapon=prop.lower())
    for s in "lr":                                        # some have fewer fingers: the outer ones then go with the next
        for finger, others in (("ring", ("middle",)), ("pinky", ("ring", "middle"))):
            whole = lambda f: all("%s_%s0%d" % (s, f, k) in by for k in (1, 2, 3))
            if not whole(finger):
                other = next(f for f in others if whole(f))
                want.update({k: v.replace(finger, other) for k, v in want.items() if v.startswith("%s_%s0" % (s, finger))})
    like = [by.get(want.get(b["name"][7:].lower(), "-"), {}).get("name") for b in him.bones]
    called = lambda b: LIKE.get(b["name"][7:].lower(), "")
    named = {i: "z_A000_%s_%s" % (called(b)[0].upper(), called(b)[2:].capitalize()) for i, b in enumerate(him.bones)
             if re.match("[lr]_(ring|pinky)0", called(b)) and want[b["name"][7:].lower()] != called(b)}
    out, end = [], donor.frames - 1
    free = next((b["parent"] == 255 for b in donor.bones if b["name"] == "z_A000_World"), False)
    for i, b in enumerate(him.bones):
        if free and b["name"][7:].lower() == "world": b = dict(b, parent=255)     # some have it under the bone that carries the steps: they would go every step twice, and jump back
        src, top, root = like[i], None, b["parent"] == 255
        k = b["parent"]
        while not root and k != 255 and top is None:      # the nearest bone above that moves
            top, k = like[k], him.bones[k]["parent"]
        way, x = [], src
        while x and x != top:
            way.append(x)
            x = up[x]
        if root: way = [src] if src else []
        elif src and x is None and top: way = []          # hangs somewhere else there: stays still here
        if not way:
            out.append(dict(name=named.get(i) or ("z_A000_" + b["name"][7:] if not src else src), head=b["head"], parent=b["parent"], flag=b["flag"], keys=[(0, None, V.STILL, None), (end, None, V.STILL, None)]))
            continue
        sets = [M.needed(donor.by[w]["keys"], spans) for w in way]
        if len(sets) == 1:
            keys = sets[0]
        else:
            at, keys = [0] * len(sets), []
            for f in sorted({k[0] for s in sets for k in s}):
                q = None
                for j, s in enumerate(sets):
                    p, at[j] = V.turn(s, f, at[j])
                    p = tuple(c / 16383 for c in p)
                    q = p if q is None else V.mul(q, p)
                n = 16383 / math.sqrt(sum(c * c for c in q))
                keys.append((f, None, tuple(round(c * n) for c in q), None))
        kind = b["name"][7:].lower()
        head = list(hold) + list(b["head"][3:]) if kind == "weapon" else b["head"]
        if kind in ("root", "lve", "world", "weapon") and any(k[1] is not None for k in keys):
            keys = [(f, p or M.NOTHING, q, s or M.SCALE1) for f, p, q, s in keys]
            if kind == "root" and him.size != 1:          # longer legs: his hips go up and down as much more
                keys = [(f, place_cell(tuple(him.size * x for x in cell_place(p))), q, s) for f, p, q, s in keys]
        else:
            keys = [(f, None, q, None) for f, _, q, _ in keys]
        out.append(dict(name=named.get(i, src), head=head, parent=b["parent"], flag=b["flag"], keys=keys))
    names = [b["name"][7:].lower() for b in him.bones]
    for name, on in missing(him):
        k = names.index(on)
        out.append(dict(name="z_A000_" + name, head=out[k]["head"], parent=k, flag=0, keys=[(0, None, V.STILL, None), (end, None, V.STILL, None)]))
    if len({b["name"] for b in out}) != len(out): raise ValueError("two bones with one name")
    return out


def upright(bones, straight=12.0, rest=0.2):
    """The droid whose moves he has fights with his back bent far over. A man stands straighter: what his chest leans more than `straight`
    degrees from his hips becomes a fifth of it. Arms and head keep their directions, so the strikes go where they went."""
    at = {b["name"][7:].lower(): i for i, b in enumerate(bones)}
    chest, on = at["chest"], bones[at["chest"]]["parent"]
    unit_ = lambda q: tuple(c / 16383 for c in q)
    whole = lambda q: tuple(round(c * 16383 / math.sqrt(sum(x * x for x in q))) for c in q)
    back = lambda q: (-q[0], -q[1], -q[2], q[3])
    def of(i):                                            # his turn at a frame (frames only go on)
        k = [0]
        def turn(f):
            q, k[0] = V.turn(bones[i]["keys"], f, k[0])
            return unit_(whole(q))
        return turn
    old, low, new = of(chest), of(on), []
    for f in sorted({k[0] for k in bones[chest]["keys"]} | {k[0] for k in bones[on]["keys"]}):
        c, l = old(f), low(f)
        x, y, z, w = back(V.mul(c, l))                    # (turns are kept the other way round in these files)
        up = (2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x))
        lean = math.degrees(math.acos(max(-1.0, min(1.0, up[1]))))
        less = max(0.0, lean - straight) * (1 - rest) * max(0.0, min(1.0, (110 - lean) / 40))
        if less > 0.1:
            n = math.hypot(up[0], up[2])
            h = math.radians(less) / 2
            axis = (-up[2] / n, 0.0, up[0] / n)           # up x (0, 1, 0)
            fix = back(tuple(a * math.sin(h) for a in axis) + (math.cos(h),))
            c = V.mul(V.mul(V.mul(c, l), fix), back(l))
        new.append((f, None, whole(c), None))
    was, neck = dict(bones[chest]), at["neck"]
    kept = {i: bones[i]["keys"] for i in (at["l_clavicle"], at["r_clavicle"], at["head"])}
    straightened = dict(was, keys=new)
    for i, keys in kept.items():
        out, a, b, own, mid = [], 0, 0, of(i), of(neck)
        for f in sorted({k[0] for k in keys} | {k[0] for k in new}):
            (p, a), (q, b) = V.turn(was["keys"], f, a), V.turn(new, f, b)
            p, q, o = unit_(whole(p)), unit_(whole(q)), own(f)
            if i == at["head"]:                           # the neck goes with the back
                m = mid(f)
                p, q = V.mul(m, p), V.mul(m, q)
            out.append((f, None, whole(V.mul(V.mul(o, p), back(q))), None))
        bones[i] = dict(bones[i], keys=out)
    bones[chest] = straightened
    return bones


FINGERS = ("index", "middle", "ring", "pinky")


def pocket(bones, prop, f, fingers=FINGERS):
    """At frame f: the middle of his closed right fingers as the weapon sees it, and the weapon's turn in his hand."""
    at = {b["name"].lower().replace("z_a000_", ""): i for i, b in enumerate(bones)}
    q = [V.turn(b["keys"], f, 0)[0] for b in bones]
    def spin(i, v):
        x, y, z, w = (c / 16383 for c in q[i])
        x, y, z = -x, -y, -z
        a, b, c = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
        return v[0] + w * a + y * c - z * b, v[1] + w * b + z * a - x * c, v[2] + w * c + x * b - y * a
    w = at[prop.lower()]
    hand = at["handr"]
    def seen(i):                                          # a joint, as his hand sees it
        v, k = (0.0, 0.0, 0.0), i
        while k != hand:
            up = bones[k]["parent"]
            v = tuple(a + b - c for a, b, c in zip(spin(k, v) if k != i else v, bones[k]["head"], bones[up]["head"]))
            k = up
        return v
    o = seen(w)
    axes, k = list(SAME), w
    while k != hand:
        axes, k = [spin(k, e) for e in axes], bones[k]["parent"]
    joints = [seen(at["r_%s0%d" % (n, j)]) for n in fingers for j in (2, 3)]
    mid = tuple(sum(p[k] for p in joints) / len(joints) - o[k] for k in range(3))
    return [dot(mid, e) for e in axes], axes


def shared(donor):
    """The fingers of his right hand that the donor has too: some have fewer."""
    has = {b["name"].lower().replace("z_a000_", "") for b in donor.bones}
    return tuple(n for n in FINGERS if {"r_%s02" % n, "r_%s03" % n} <= has)


def grip(him, donor, prop):
    """How far to move the weapon in his hand until it lies in his fingers as it does in the donor's. (Along the weapon it stays.)"""
    both = shared(donor)
    all_ = []
    for k in range(24):
        f = donor.frames * (2 * k + 1) // 48
        (mine, axes), (want, _) = pocket(him, prop, f, both), pocket(donor.bones, prop, f, both)
        all_.append((mine[0] - want[0], mine[1] - want[1], axes))
    moves_ = [tuple(x * a[0][k] + y * a[1][k] for k in range(3)) for x, y, a in all_]
    left = lambda m: sum(math.hypot(x - dot(m, a[0]), y - dot(m, a[1])) for x, y, a in all_)
    return min(moves_, key=left)                          # the one that suits most of the moments


def in_hand(bones, prop, fingers):
    """frame -> the weapon's own place in his right hand, its three directions there, and the middle of his closed fingers (frames only go on)."""
    at = {b["name"].lower().replace("z_a000_", ""): i for i, b in enumerate(bones)}
    hand, w, seen_at, know = at["handr"], at[prop.lower()], {}, {}
    joints, used = [at["r_%s0%d" % (n, j)] for n in fingers for j in (2, 3)], set()
    for i in joints + [w]:
        while i != hand:
            used.add(i)
            i = bones[i]["parent"]
    frames = {i: [k[0] for k in bones[i]["keys"]] for i in used}
    places = {i: [cell_place(k[1]) if k[1] is not None else (0.0, 0.0, 0.0) for k in bones[i]["keys"]] for i in used}
    def spin(q, v):
        x, y, z, w = q
        a, b, c = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
        return v[0] + w * a + y * c - z * b, v[1] + w * b + z * a - x * c, v[2] + w * c + x * b - y * a
    def see(f):
        for i in used:
            q, k = V.turn(bones[i]["keys"], f, seen_at.get(i, 0))
            n, seen_at[i] = math.sqrt(sum(c * c for c in q)), k
            a, b = places[i][k], places[i][min(k + 1, len(frames[i]) - 1)]
            t = 0.0 if a is b or frames[i][k] >= f else (f - frames[i][k]) / (frames[i][k + 1] - frames[i][k])
            know[i] = (-q[0] / n, -q[1] / n, -q[2] / n, q[3] / n), tuple(x * (1 - t) + y * t for x, y in zip(a, b))
        def seen(i, v=(0.0, 0.0, 0.0)):
            while i != hand:
                up, (q, p) = bones[i]["parent"], know[i]
                v = tuple(a + b + c - d for a, b, c, d in zip(spin(q, v), p, bones[i]["head"], bones[up]["head"]))
                i = up
            return v
        o = seen(w)
        fist = [seen(i) for i in joints]
        return o, [sub(seen(w, e), o) for e in SAME], tuple(sum(p[c] for p in fist) / len(fist) for c in range(3))
    return see, {f for k in frames.values() for f in k}


def on_hilt(z, front):
    """Where along the weapon the fist is, kept behind its blade: Kit Fisto's slides through his hand by up to 37, and who has his moves would hold it by the blade.
    Not while it flies (45 and more away; in between by and by)."""
    return z + (min(max(z, front), 6.0) - z) * min(max((90 - abs(z)) / 45, 0.0), 1.0)


def held(bones, donor, prop, spans, along=None, front=-6.0):
    """The weapon lies in his fist in every moment as it does in the donor's: whoever has other fingers, or whose weapon hangs on two bones
    there (Dooku's: it slides with the first of them), would lose it with one place for all moves. Along the weapon he holds it where his own
    hilt wants it (`along`: how far that is from the donor's; found out here if not given), and never before `front`, near the end where its blade begins."""
    both, i = shared(donor), next(k for k, b in enumerate(bones) if b["name"].lower() == "z_a000_" + prop.lower())
    (mine, a), (his, b) = in_hand(bones, prop, both), in_hand(donor.bones, prop, both)
    if bones[bones[i]["parent"]]["name"].lower() != "z_a000_handr": raise ValueError("another hand than expected")
    want, k = [], 0
    spans, inside = sorted(spans), set()
    frames = sorted(f for f in a | b | {x for s in spans for x in s} if f < donor.frames)
    for s, e in spans: inside.update(frames[bisect.bisect_left(frames, s):bisect.bisect_right(frames, e)])
    for f in sorted(inside):
        (o, axes, fist), (o2, axes2, fist2) = mine(f), his(f)
        m, w = sub(fist, o), sub(fist2, o2)
        want.append((f, axes, tuple(dot(m, x) - dot(w, y) for x, y in zip(axes, axes2)), dot(w, axes2[2])))
    if along is None: along = sorted(d[2] for _, _, d, _ in want)[len(want) // 2]
    keys, at, was = [], 0, bones[i]["keys"]
    old, steps = in_place(was), 0
    for f, axes, d, z in want:
        q, at = V.turn(was, f, at)
        n = 16383 / math.sqrt(sum(c * c for c in q))
        d = (d[0], d[1], d[2] + z - on_hilt(z + along, front))
        keys.append((f, tuple(old(f)[c] + sum(x * e[c] for x, e in zip(d, axes)) for c in range(3)), tuple(round(c * n) for c in q)))
    out, k = [keys[0]], 0                                 # without those that lie on the way between their neighbours
    while k < len(keys) - 1:
        j = k + 1
        while j + 1 < len(keys) and j - k < 16:
            x, z, fine = keys[k], keys[j + 1], True
            for y in keys[k + 1:j + 1]:
                t = (y[0] - x[0]) / (z[0] - x[0])
                q = V.turn([(x[0], None, x[2]), (z[0], None, z[2])], y[0], 0)[0]
                if max(abs(p * (1 - t) + r * t - s) for p, r, s in zip(x[1], z[1], y[1])) > 0.12 or \
                   abs(sum(u * v for u, v in zip(q, y[2]))) / math.sqrt(dot4(q) * dot4(y[2])) < 0.99999: fine = False; break
            if not fine: break
            j += 1
        out.append(keys[j])
        k = j
    bones = list(bones)
    bones[i] = dict(bones[i], keys=[(f, place_cell(p), q, M.SCALE1) for f, p, q in out])
    return bones, along


def dot4(q): return sum(c * c for c in q)


def in_place(keys):
    """frame -> the place its keys give (frames only go on)"""
    f0, p, at = [k[0] for k in keys], [cell_place(k[1]) if k[1] is not None else (0.0, 0.0, 0.0) for k in keys], [0]
    def see(f):
        while at[0] + 1 < len(f0) and f0[at[0] + 1] <= f: at[0] += 1
        k = at[0]
        if k + 1 == len(f0) or f0[k] >= f: return p[k]
        t = (f - f0[k]) / (f0[k + 1] - f0[k])
        return tuple(x * (1 - t) + y * t for x, y in zip(p[k], p[k + 1]))
    return see


def both_hands(bones, donor, prop, spans):
    """His arms are not as long as the donor's, so his left hand would close beside the weapon where the donor holds it with both.
    Whenever the donor's left fist is at the weapon, his left arm reaches until his fist is at the same place of it."""
    times_ = lambda a, b: (a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1], a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
                           a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3], a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2])
    back = lambda q: (-q[0], -q[1], -q[2], q[3])
    add = lambda a, b: tuple(x + y for x, y in zip(a, b))
    size = lambda v: math.sqrt(dot(v, v))
    def spin(q, v):
        x, y, z, w = q
        a, b, c = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
        return v[0] + w * a + y * c - z * b, v[1] + w * b + z * a - x * c, v[2] + w * c + x * b - y * a
    def swing(a, b):                                      # the shortest turn from one direction to another
        a, b = unit(a), unit(b)
        q = cross(a, b) + (1 + dot(a, b),)
        n = math.sqrt(sum(c * c for c in q))
        return tuple(c / n for c in q) if n > 1e-6 else (0.0, 0.0, 0.0, 1.0)
    at_ = lambda b: {x["name"].lower().replace("z_a000_", ""): i for i, x in enumerate(b)}
    mine, his = at_(bones), at_(donor.bones)
    joints = ["l_%s0%d" % (n, j) for n in FINGERS for j in (2, 3) if all("l_%s0%d" % (n, k) in a for k in (2, 3) for a in (mine, his))]
    def body(b, at):
        """frame -> where a bone is and how it is turned (frames only go on)"""
        k, put = [0] * len(b), {i: in_place(x["keys"]) for i, x in enumerate(b) if x["parent"] != 255 and any(y[1] is not None for y in x["keys"])}
        def see(f):
            done = {}
            def go(i):
                if i not in done:
                    q, k[i] = V.turn(b[i]["keys"], f, k[i])
                    n = math.sqrt(sum(c * c for c in q))
                    q, up = (-q[0] / n, -q[1] / n, -q[2] / n, q[3] / n), b[i]["parent"]
                    if up == 255: done[i] = tuple(b[i]["head"][:3]), q
                    else:
                        p, w = go(up)
                        v = sub(b[i]["head"][:3], b[up]["head"][:3])
                        done[i] = add(p, spin(w, add(v, put[i](f)) if i in put else v)), times_(w, q)
                return done[i]
            fist = [go(at[n])[0] for n in joints]
            return go, tuple(sum(p[c] for p in fist) / len(fist) for c in range(3))
        return see
    arm = [mine[n] for n in ("bicepl", "forearml", "handl")]
    if [bones[i]["parent"] for i in arm[1:]] != arm[:2]: raise ValueError("another arm than expected")
    used = {f for f, *_ in (k for i in arm for k in bones[i]["keys"])}
    for i in [mine[prop.lower()]] + arm[:1]:              # what carries the weapon and the arm moves them too
        while i != 255:
            used |= {k[0] for k in bones[i]["keys"]}
            i = bones[i]["parent"]
    me, like, keys, reached = body(bones, mine), body(donor.bones, his), [[], [], []], 0
    soft = lambda x, a, b: max(0.0, min(1.0, (b - x) / (b - a)))
    for f in sorted(used):
        go, fist = like(f)
        p, w = go(his[prop.lower()])
        want = spin(back(w), sub(fist, p))
        much = soft(math.hypot(want[0], want[1]), 6, 14) * soft(abs(want[2]), 25, 40)
        go, fist = me(f)
        (S, a), (E, b), (H, c) = (go(i) for i in arm)
        if much > 0:
            p, w = go(mine[prop.lower()])
            T = add(H, tuple(much * x for x in sub(add(p, spin(w, want)), fist)))
            l1, l2 = size(sub(E, S)), size(sub(H, E))
            far = size(sub(T, S))
            d = min(max(far, abs(l1 - l2) * 1.01), (l1 + l2) * 0.999)
            way = tuple(x / far for x in sub(T, S))
            T = add(S, tuple(x * d for x in way))
            e = sub(E, S)
            side = tuple(x - dot(e, way) * y for x, y in zip(e, way))
            if size(side) > 0.01:
                side, cos = unit(side), max(-1.0, min(1.0, (l1 * l1 + d * d - l2 * l2) / (2 * l1 * d)))
                E2 = add(S, tuple(l1 * (cos * x + math.sqrt(1 - cos * cos) * y) for x, y in zip(way, side)))
                a, b = times_(swing(e, sub(E2, S)), a), times_(swing(sub(H, E), sub(T, E2)), b)
                reached += 1
        up = go(bones[arm[0]]["parent"])[1]
        for k, (above, own) in enumerate(((up, a), (a, b), (b, c))):
            keys[k].append((f, None, tuple(round(16383 * x) for x in back(times_(back(above), own))), None))
    if not reached: return bones
    def thin(k):                                          # without the ones that lie on the way between their neighbours
        out, i = [k[0]], 0
        while i < len(k) - 1:
            j = i + 1
            while j + 1 < len(k) and j - i < 12:
                q = [V.turn([k[i], k[j + 1]], x[0], 0)[0] for x in k[i + 1:j + 1]]
                if any(abs(sum(a * b for a, b in zip(u, x[2]))) / math.sqrt(sum(a * a for a in u) * sum(b * b for b in x[2])) < 0.99998 for u, x in zip(q, k[i + 1:j + 1])): break
                j += 1
            out.append(k[j])
            i = j
        return out
    bones = list(bones)
    for i, k in zip(arm, keys): bones[i] = dict(bones[i], keys=M.needed(thin(k), spans))
    return bones


cell_place, place_cell = V.cell_place, V.place_cell

BODY = ("root", "pelvis", "waist", "spine", "chest", "neck", "head", "clavicle", "shoulder", "bicep", "thigh", "calf", "foot", "toe", "forearm", "hand")
SOFT, WIDE = {"forearm": 5.0, "hand": 5.0}, 14.0          # how much deeper than the rest an arm may lie, and the hem of a robe
LEGS = {"thigh": ("calf",), "calf": ("foot",)}


def outline(mdl, mdg, bones):
    """What of his body can touch the ground: for each bone the outermost points, seen from the bone, and how much
    deeper than the others it may lie. Fingers don't count."""
    name = [re.sub("^z_a[0-9]*_", "", b["name"].lower()) for b in bones]
    head = [tuple(b["head"][:3]) for b in bones]
    ways = [unit((x, y, z)) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1) if abs(x) + abs(y) + abs(z) in (1, 3)]
    of = {}
    for o, _ in lists(mdl, mdg):
        h, (_, _, po, _) = M.part(mdg, o)
        if h[4] == 0xFFFF: continue
        for k in range(0, len(po) - 19, 20):
            p, (i, j, w) = struct.unpack_from(">3f", po, k), po[k + 12:k + 15]
            if not any(p) or max(map(abs, p)) > 400: continue
            i = i if w >= 128 else j
            if i >= len(bones): continue
            kind = next((n for n in BODY if n in name[i]), None)
            if not kind: continue
            soft = SOFT.get(kind, 0.0)
            if kind in LEGS:
                end = next((head[c] for c, n in enumerate(name) if n.startswith(LEGS[kind]) and "roll" not in n and (n[-1] == name[i][-1] or n[0] + "_" == name[i][:2])), None)
                if end is None: continue
                a, b = sub(end, head[i]), sub(p, head[i])
                t = max(0.0, min(1.0, dot(a, b) / (dot(a, a) or 1.0)))
                if math.dist(b, [t * x for x in a]) > 12: soft = WIDE
            of.setdefault((i, soft), set()).add(sub(p, head[i]))
    return [(i, soft, tuple({max(q, key=lambda p: dot(p, w)) for w in ways})) for (i, soft), q in of.items()]


def lowest(bones, shape):
    """frame -> how high the lowest point of his body is (frames only go on), and how the bone above his root is turned"""
    k, held = [0] * len(bones), [any(x[1] is not None for x in b["keys"]) for b in bones]
    root = next(i for i, b in enumerate(bones) if b["name"].lower().endswith("_root"))
    def see(f):
        done = {}
        def go(i):
            if i not in done:
                b = bones[i]
                q, k[i] = V.turn(b["keys"], f, k[i])
                n = math.sqrt(sum(c * c for c in q))
                x, y, z, w = -q[0] / n, -q[1] / n, -q[2] / n, q[3] / n
                m = ((1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)), (2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)),
                     (2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)))
                off = b["keys"][k[i]][1] if held[i] else None
                p = b["head"][:3]
                if b["parent"] != 255: p = sub(p, bones[b["parent"]]["head"][:3])
                if off and off != M.NOTHING: p = tuple(c + d for c, d in zip(p, cell_place(off)))
                if b["parent"] != 255:
                    P, W = go(b["parent"])
                    p, m = tuple(c + d for c, d in zip(P, turned(W, p))), times(W, m)
                done[i] = p, m
            return done[i]
        low = 999.0
        for i, soft, points in shape:
            p, m = go(i)
            (a, b, c), y = m[1], p[1]
            low = min(low, soft + y + min(a * u + b * v + c * w for u, v, w in points))
        up = bones[root]["parent"]
        return low, SAME if up == 255 else go(up)[1]
    return root, see


def on_floor(bones, mdl, mdg, spans, floor=-2.5):
    """His body is not as thick or as long as the donor's, so with the same moves he would lie in the ground, not on it (and run with his soles
    in it). Whatever would be below the ground is lifted out, frame by frame."""
    root, see = lowest(bones, outline(mdl, mdg, bones))
    keys, up = bones[root]["keys"], []
    high, turns = [0.0] * len(keys), [SAME] * len(keys)
    for i, k in enumerate(keys):
        if any(a <= k[0] <= z for a, z in spans):
            low, turns[i] = see(k[0])
            high[i] = max(0.0, floor - low)
    for i, (f, p, q, s) in enumerate(keys):
        near = [high[j] for j in range(max(0, i - 2), min(len(keys), i + 3)) if abs(keys[j][0] - f) <= 3]
        lift = max(high[i], sum(near) / len(near))
        if lift > 0.25:                                   # up, as the bone above sees it
            lift, W = round(lift * 4) / 4, turns[i]
            p = place_cell(tuple(c + lift * W[1][k] for k, c in enumerate(cell_place(p or M.NOTHING))))
        up.append((f, p, q, s))
    if any(k[1] is not None for k in up): up = [(f, p or M.NOTHING, q, s or M.SCALE1) for f, p, q, s in up]
    bones = list(bones)
    bones[root] = dict(bones[root], keys=up)
    return bones


def other_way(bones):
    """The same bones with the names of left and right changed: what is written for his right hand then works for the left."""
    def name(n):
        low = n.lower()
        if low.startswith("z_a000_l_"): return n[:7] + "R_" + n[9:]
        if low.startswith("z_a000_r_"): return n[:7] + "L_" + n[9:]
        return n[:-1] + "R" if low == "z_a000_handl" else n[:-1] + "L" if low == "z_a000_handr" else n
    return [dict(b, name=name(b["name"])) for b in bones]


def left_hand(bones, donor, spans, hold):
    """A saber in his left hand: the bone for it (missing() has hung it on his hand) moves as the donor's."""
    his = next(b for b in donor.bones if b["name"] == "z_A000_L_Prop1")
    if donor.bones[his["parent"]]["name"].lower() != "z_a000_handl": raise ValueError("another left hand than expected")
    keys = M.needed(his["keys"], spans)
    if any(k[1] is not None for k in keys): keys = [(f, p or M.NOTHING, q, s or M.SCALE1) for f, p, q, s in keys]
    return [dict(b, head=list(hold) + list(b["head"][3:]), keys=keys) if b["name"] == "z_A000_L_Prop1" else b for b in bones]


def left_spot(mdl, bones, donor, donor_mdl, right):
    """Where he holds the left one: opposite the right one, then laid into his fingers as grip() does it; and the place on him that the game asks for."""
    hold, few = (-right[0], right[1], right[2]), [(donor.frames * (2 * k + 1) // 48,) * 2 for k in range(24)]
    turned_ = types.SimpleNamespace(bones=other_way(donor.bones), frames=donor.frames)
    hold = tuple(p + q for p, q in zip(hold, grip(other_way(left_hand(bones, donor, few, hold)), turned_, "R_Prop1")))
    b, k = bytearray(M.pad(mdl, 4)), next(i for i, x in enumerate(bones) if x["name"] == "z_A000_L_Prop1")
    like = spots(donor_mdl)["r_Weapon02"]                 # (the one for his right hand may be of the short kind, without a turn: the donor's left one is of the long kind)
    if "r_Weapon02" in spots(bytes(b)) or not donor_mdl[like + 22] & 2: raise ValueError("other places on him than expected")
    o = len(b)
    b += donor_mdl[like:like + 128] + b"r_Weapon02\0\0"
    struct.pack_into(">3f", b, o, *hold); struct.pack_into(">3f", b, o + 80, *hold)
    struct.pack_into(">I", b, o + 16, o + 128); b[o + 20] = k
    many, was = struct.unpack_from(">H", b, 0x0A)[0], u32(b, 0x58)
    struct.pack_into(">I", b, 0x58, len(b)); struct.pack_into(">H", b, 0x0A, many + 1)
    return bytes(b + b[was:was + 4 * many] + struct.pack(">I", o)), hold


def lower(him, donor, prop):
    """A lance is held far from its middle. It has to turn about the fist all the same, or it leaves the fingers with every turn in the hand:
    how far its middle is from there (0 for a sword)."""
    far, both = [], shared(donor)
    for k in range(24):
        f = donor.frames * (2 * k + 1) // 48
        far.append(pocket(donor.bones, prop, f, both)[0][2] - pocket(him, prop, f, both)[0][2])
    far = sorted(far)[12]
    return far if abs(far) > 10 else 0.0


SPOTS = {"r_a000_lfootref": "r_A000_LFootRef", "r_a000_rfootref": "r_A000_RFootRef", "r_a000_lightning": "r_A000_lightning", "r_a000_lightning_02": "r_A000_lightning_02",
         "r_a000_parrysparks": "r_A000_ParrySparks", "r_weapon01": "r_Weapon01", "r_firstperson": "r_Firstperson", "r_holster": "r_Holster",
         "r_a061_parrysparks": "r_A000_ParrySparks", "r_a065_lfootref": "r_A000_LFootRef", "r_a065_rfootref": "r_A000_RFootRef", "r_a065_lightning": "r_A000_lightning",
         "r_a065_lightning_02": "r_A000_lightning_02", "r_a065_parrysparks": "r_A000_ParrySparks", "r_a065_weapon01": "r_Weapon01", "r_lightning": "r_A000_lightning", "r_weapon_01": "r_Weapon01",
         "r_a002_lfootref": "r_A000_LFootRef", "r_a002_rfootref": "r_A000_RFootRef", "r_a002_lightning": "r_A000_lightning", "r_a002_parrysparks": "r_A000_ParrySparks"}


def spots(m):
    t = u32(m, 0x58)
    return {M.text(m, u32(m, o + 16)): o for o in (u32(m, t + 4 * k) for k in range(struct.unpack_from(">H", m, 0x0A)[0]))}


def named_spots(mdl, donor, hold):
    """The places on him that effects ask for, with this game's names; the weapon in his hand, turned like the donor's."""
    b = bytearray(M.pad(mdl, 4))
    for name, o in spots(mdl).items():
        new = SPOTS.get(name.lower())
        if new and new != name:
            struct.pack_into(">I", b, o + 16, len(b))
            b += M.pad(new.encode() + b"\0", 4)
    o, like = spots(bytes(b))["r_Weapon01"], spots(donor)["r_Weapon01"]
    struct.pack_into(">3f", b, o, *hold)
    if b[o + 22] & 2:
        b[o + 32:o + 80] = donor[like + 32:like + 80] if donor[like + 22] & 2 else struct.pack(">12f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0)
        struct.pack_into(">3f", b, o + 80, *hold)
    return bytes(b)


# ---------------------------------------------------------------- surfaces: this game's own kinds, with the other game's pictures in them

def surface(like, change):
    b = like[4:]
    for old, new in change:
        old = old.encode()
        old += bytes(32 - len(old))
        if old not in b: raise ValueError("another surface than expected: %r" % old)
        b = b.replace(old, new.encode().ljust(32, b"\0"))
    return struct.pack("<I", zlib.crc32(b)) + b


def body_of(r, name, pic, n):                             # relief
    if name.lower() != pic.lower(): return cloth_of(r, name, pic, n)     # Anakin's has one name for itself and its picture: two parts with one picture need the other kind
    return surface(r.get("A_AnakinBody_C.min"), [("A_AnakinBody_C", pic), ("A_AnakinBody_N", n)])
def cloth_of(r, name, pic, n):                            # relief, seen from both sides
    return surface(r.get("a_Dooku_Body_DS.min"), [("a_Dooku_Body_DS", name), ("A_Dooku_Body_C", pic), ("A_Dooku_Body_N", n)])
def holed_of(r, name, pic, n):                            # the same, and where the picture has holes one sees through: hair, frayed cloth
    b = bytearray(cloth_of(r, name, pic, n)[4:])
    for k in range(9):                                    # nine ways to draw it, each with these switches (as in this game's own surfaces with holes)
        o = 0x220 * k - 4
        if b[o + 0x42A] != 0x81: raise ValueError("another surface than expected")
        b[o + 0x39A] = b[o + 0x418] = 0
        b[o + 0x3A3], b[o + 0x41E], b[o + 0x429], b[o + 0x42A] = 0x3F, 1, 0x84, 0xA1
    return struct.pack("<I", zlib.crc32(b)) + bytes(b)
def shine_of(r, name, pic, n):                            # relief, and a mirrored room in it
    return surface(r.get("A_Anakin_Eye_Env.min"), [("A_Anakin_Eye_Env", name), ("A_AnakinHead_C", pic), ("A_AnakinHead_N", n)])
def metal_of(r, name, pic, n):                            # a weapon: like this game's own hilts it has no such file, only a picture with the surface's name
    return None


def filled(b):
    """A picture with holes (hair) without them: they get the colours beside them. For surfaces that have no holes."""
    out = bytearray(b)
    def run(o, w, h):
        rows, across = h // 4, w // 4
        at = lambda i, j: o + 8 * (4 * ((j // 2) * (across // 2) + i // 2) + 2 * (j & 1) + (i & 1))
        todo = []
        for j in range(rows):
            for i in range(across):
                p, q, bits = struct.unpack_from(">HHI", out, at(i, j))
                hole = [p <= q and bits >> 2 * k & 3 == 3 for k in range(16)]
                if all(hole): todo.append((i, j))
                elif any(hole):                           # the darker colour of the two in the holes
                    dark = 0 if sum((p >> 11, p >> 6 & 31, p & 31)) < sum((q >> 11, q >> 6 & 31, q & 31)) else 1
                    for k in range(16):
                        if hole[k]: bits = bits & ~(3 << 2 * k) | dark << 2 * k
                    struct.pack_into(">HHI", out, at(i, j), p, q, bits)
        while todo:                                       # whole empty blocks: from a neighbour
            left = [x for x in todo]
            for i, j in left:
                n = next(((x, y) for x, y in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)) if 0 <= x < across and 0 <= y < rows and (x, y) not in todo), None)
                if n: out[at(i, j):at(i, j) + 8] = out[at(*n):at(*n) + 8]; todo.remove((i, j))
            if len(left) == len(todo): break
    _, w, h = struct.unpack_from(">3I", out, 0)
    o = 32
    while w >= 8 and h >= 8 and o + w * h // 2 <= len(out):
        run(o, w, h); o += w * h // 2; w //= 2; h //= 2
    return bytes(out)


DIM = "_Dim"                                              # a picture's name with this: a dark copy, for cloth that swings and gets far more light than the rest


def dressed(r, t, look, solid=()):
    """look: {material: (kind, picture, relief)} -> the files."""
    out, pics = {}, []
    for name, (kind, pic, n) in look.items():
        if kind is metal_of:
            out[name + ".tex"] = t.get(pic + ".tex")
            continue
        out[name + ".min"] = kind(r, name, pic, n)
        pics += [pic] + ([n] if n else [])
    for p in dict.fromkeys(pics):
        b = t.get(p.replace(DIM, "") + ".tex")
        out[p + ".tex"] = filled(b) if p in solid else V.darker(b, 0.36) if p.endswith(DIM) else b
    if any(k is shine_of for k, _, _ in look.values()): out["Envmap_C.tex"] = r.get("Envmap_C.tex")
    return list(out.items())


# ---------------------------------------------------------------- the fighters

# Sounds: voices, blades and breath from The Force Unleashed's own banks. Only the short sentences (coming in, in the fight, after a win) are from
# a Movie Duels on this PC, if there is one: the disc has its sentences by number only, nothing says which is which.
BANKS = {"cs_kota_death": "cstc101_09_00", "kota": "dm10_chunk_world", "emperor_flinch1": "ds_chunk_09", "emperor": "ds_chunk_10", "hero_death2": "vf_chunk_world", "quigon": "dm10_chunk_world", "vader": "dm10_chunk_world", "empdisciple_death": "ra_chunk_lp1", "empdisciple": "ns_chunk_world",
         "anakin": "dm10_chunk_world", "obiwan": "dm10_chunk_world", "father": "jt_chunk_03", "desolous": "jt_chunk_skill", "luke": "dm10_chunk_world", "mace": "dm10_chunk_world",
         "sentinel_swirl1": "jt_chunk_world", "sentinel_swirl2": "jt_chunk_theme_01", "saber_on02": "jt_chunk_theme_01", "saber_on03": "pl_chunk_world"}
LEG, PT, OT = "MD_Models_Legends.pk3", "MD_Models_PT.pk3", "MD_Models_OT-ST.pk3"
BLADE = ("saber_accent01", "saber_accent02", "saber_accent03", "saber_accent04")


def samples(e, d):
    """One of the console's sounds as numbers: (samples, how many a second)."""
    n, rate, c = u32(e, 36), struct.unpack_from(">H", e, 44)[0], struct.unpack_from(">16h", e, 50)
    out, a, b = [], 0, 0
    for o in range(0, len(d), 8):
        p, q, s = c[2 * (d[o] >> 4 & 7)], c[2 * (d[o] >> 4 & 7) + 1], d[o] & 15
        for x in d[o + 1:o + 8]:
            for v in (x >> 4, x & 15):
                a, b = max(-32768, min(32767, (((v - 16 if v > 7 else v) << s) * 2048 + 1024 + p * a + q * b) >> 11)), a
                out.append(a)
    return out[:n], rate


def wii_sounds(t, want):
    """want: {name: sound of the other game} -> {name: samples at M.RATE, about as loud as this game's}."""
    out, books = {}, {}
    for name, what in want.items():
        bank = next((b for k, b in BANKS.items() if what.startswith(k)), "global")
        if bank not in books: books[bank] = M.sounds_in(t.get(next(n for n in ("sfx_%s.gsb" % bank, bank + ".gsb") if n in t.e)))
        have = books[bank]
        a, rate = samples(*(have.get("swfx_" + what) or have["swfx_" + what + "_plhdr"]))
        step = rate / M.RATE
        a = [a[int(k * step)] * (1 - k * step % 1) + a[min(len(a) - 1, int(k * step) + 1)] * (k * step % 1) for k in range(int(len(a) / step))]
        top, power = max(map(abs, a)), math.sqrt(sum(x * x for x in a) / len(a))
        k = min(27000 / top, (9000 if what.startswith("saber") else 7000) / power)
        out[name] = [int(x * k) for x in a]
    return out


def voice(pk, who, flinch, grunt, heavy, death, intro, talk, win, swing, on, off):
    v = (pk, "sound/chars/%s/misc/" % who)
    d = {"%s%02d" % (k, i + 1): n for k, l in (("flinch", flinch), ("grunt", grunt), ("heavy", heavy), ("death", death), ("swing", swing)) for i, n in enumerate(l)}
    d.update({"on": on, "off": off})
    lines = {"line_%s%d" % (k, i + 1): (v, n) for k, l in (("in", intro), ("t", talk), ("win", win)) for i, n in enumerate(l)}
    return d, lines


def own_dooku_saber(r, say):                              # this game's own: on the other one the blade leans away from the bent hilt, and his strokes would miss
    m = r.get("W003_DookuSaber.mdl")
    if m.count(b"LSBlade\0") != 1: raise ValueError("another hilt than expected")
    return m, r.get("W003_DookuSaber.mdg"), [("W_DookuSaber_C.tex", r.get("W_DookuSaber_C.tex"))]


def maul_saber(r, say, which="saber_maul", name="W_MaulSaber_C", size=1.0):
    """A saber with two blades from a Movie Duels on this PC (glm2wii.py makes it one of this game's weapons), or None: then he gets one of the disc."""
    where, tool = M.md_folder(), shutil.which("ffmpeg")
    if not where or not tool: return None
    try:
        with zipfile.ZipFile(os.path.join(where, "MD_Hilts.pk3")) as z:
            here = {n.lower(): n for n in z.namelist()}
            hilt = z.read(here["models/weapons2/saber_plasma/%s.glm" % which])
            shade = next(p["shader"] for p in glm2wii.load_model(hilt) if not p["flags"] & 1 and p["tri"]).lower()
            pic = z.read(next(here[n] for n in [shade] + [shade.rsplit(".", 1)[0] + e for e in (".jpg", ".png", ".tga")] if n in here))
        like = "W002_AsajjSaberDual"
        mdl, mdg, _ = glm2wii.weapon(hilt, r.get(like + ".mdl"), r.get(like + ".mdg"), name, glm2wii.SCALE * size)
        return mdl, mdg, [(name + ".tex", glm2wii.picture(pic, tool))]
    except Exception as e:
        say("The saber %s could not be read (%r)" % (which, e))
        return None


def savage_saber(r, say): return maul_saber(r, say, "saber_savage", "W_SavageSaber_C", 1.2)    # as much bigger as he is


def on_anakins(r, seen, scale, name, picture):
    """These parts (the blade goes down) as a weapon of this game: Anakin's with another hilt."""
    w = [q[2] for p in seen for q in p["place"]]
    d, at, count, _ = glm2wii.list_of(seen, scale, (0.0, 0.0, (min(w) + max(w)) / 2), glm2wii.FLIP)
    like, old, new = "W001_AnakinSaber", b"W_AnakinSaberHilt\0", name.encode() + b"\0"
    m, g = bytearray(r.get(like + ".mdl")), r.get(like + ".mdg")
    tab, sub, was = u32(m, 0x68), u32(m, 0x50) + 64, u32(m, u32(m, 0x68) + 4)
    if struct.unpack_from(">6H", m, 4) != (2, 2, 0, 2, 2, 2) or len(new) > len(old) or len(m) != 576 or m.count(old) != 1 or m.count(b"LSBlade\0") != 1: raise ValueError("another weapon than expected")
    g += bytes(-len(g) % 32)
    struct.pack_into(">I", m, tab + 4, len(g))        # the old hilt stays behind it, unused: the shadow is still its
    total = [a - b + c for a, b, c in zip(struct.unpack_from(">2I2H", m, 0x14), struct.unpack_from(">4H", g, was), count)]
    struct.pack_into(">2I2H", m, 0x14, *total)
    lo, hi = ([f(q[i] for q in at) for i in range(3)] for f in (min, max))
    struct.pack_into(">7f", m, sub, *lo, max(math.dist([(a + b) / 2 for a, b in zip(lo, hi)], q) for q in at), *(b - a for a, b in zip(lo, hi)))
    i = m.index(old); m[i:i + len(old)] = new.ljust(len(old), b"\0")
    s = m.index(b"R_TrailBase\0")
    o = next(u32(m, u32(m, 0x58) + 4 * k) for k in range(2) if u32(m, u32(m, u32(m, 0x58) + 4 * k) + 16) == s)
    struct.pack_into(">3f", m, o, 0, 0, lo[2])
    return bytes(m), bytes(g) + d, [(name + ".tex", picture)]


def half_saber(r, say, which="saber_maul_broke", name="W_HalfSaber_C", size=1.0):
    """A hilt with one blade (Maul's: the broken half of his staff) from a Movie Duels on this PC, or None: then he gets a hilt of the disc. Anakin's weapon is the pattern:
    its blade stays, the hilt goes behind it."""
    where, tool = M.md_folder(), shutil.which("ffmpeg")
    if not where or not tool: return None
    try:
        with zipfile.ZipFile(os.path.join(where, "MD_Hilts.pk3")) as z:
            here = {n.lower(): n for n in z.namelist()}
            all_ = glm2wii.load_model(z.read(here["models/weapons2/saber_plasma/%s.glm" % which]))
            seen = [p for p in all_ if not p["flags"] & 1 and p["tri"]]
            pic = z.read(next(here[seen[0]["shader"].lower() + e] for e in (".jpg", ".png", ".tga") if seen[0]["shader"].lower() + e in here))
        if len([p for p in all_ if p["name"].startswith("*blade")]) != (2 if which == "saber_shaak_ti" else 1): raise ValueError("a hilt with one blade was expected")    # (hers has a mark for a second one, which is never switched on)
        for p in seen:                                    # there the blade goes up, here down
            for k in ("place", "normal"): p[k] = [(x, -y, -w) for x, y, w in p[k]]
        return on_anakins(r, seen, glm2wii.SCALE * size, name, glm2wii.picture(pic, tool))
    except Exception as e:
        say("The saber %s could not be read (%r)" % (which, e))
        return None


def revan_saber(r, say): return half_saber(r, say, "saber_revan", "W_RevanSaber_C")
def revan_left(r, say): return half_saber(r, say, "saber_revan2", "W_RevanSaber2_C") or revan_saber(r, say)    # his purple one


def md_saber(which, name, size=1.0, two=False):           # a hilt from Movie Duels; two: with a blade at each end
    def saber(r, say): return (maul_saber if two else half_saber)(r, say, which, name, size)
    saber.two = two
    return saber


def tfu2_saber(which, name, size=1.0):                    # a hilt from The Force Unleashed II
    def saber(r, say):
        try: return on_anakins(r, *tfu2body.hilt(r, which, size, name))
        except Exception as e:
            say("The saber of %s could not be read (%r)" % (which, e))
            return None
    return saber


def dark_picture():
    """The blade as Movie Duels has it, for the port (dark_see in dol2c.py): 128 x 768 in the middle of 192 x 864, the colours mixed with their see-through, and the faint light around it."""
    with zipfile.ZipFile(os.path.join(M.md_folder(), "MD_Weapons.pk3")) as z:
        data = z.read(next(n for n in z.namelist() if n.lower() == "gfx/effects/sabers_tcw/black_line.png"))
    b = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", "-", "-vf", "scale=128:768:flags=area", "-frames:v", "1", "-pix_fmt", "bgra", "-f", "rawvideo", "-"], input=data, stdout=subprocess.PIPE, check=True).stdout
    if len(b) != 128 * 768 * 4: raise ValueError("no picture of the blade came out")
    out = bytearray()
    for y in range(-48, 816):
        right = 112 if y > 236 else 70 + 42 * max(y, 0) / 236      # its tip is cut at a slant
        for x in range(-32, 160):
            far = math.hypot(max(27 - x, 0, x - right), max(-y, 0, y - 764))
            light = 58 * max(0, 1 - far / 38) ** 2
            q = b[(y * 128 + x) * 4:(y * 128 + x) * 4 + 4] if 0 <= x < 128 and 0 <= y < 768 else bytes(4)
            out += bytes([min(255, round(q[k] * q[3] / 255 + light * (1.08 if k == 0 else 1) * (1 - q[3] / 255))) for k in range(3)] + [q[3]])
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "LightsaberDuelsPC_textures")
    os.makedirs(folder, exist_ok=True)
    name = os.path.join(folder, "darksaber.bmp")
    with open(name + ".tmp", "wb") as f: f.write(struct.pack("<2sIII", b"BM", 54 + len(out), 0, 54) + struct.pack("<IiiHHIIiiII", 40, 192, -864, 1, 32, 0, len(out), 2835, 2835, 0, 0) + out)
    os.replace(name + ".tmp", name)


def dark_saber(r, say):
    """The darksaber: its blade is flat and black, which this game cannot draw. The port draws it (dark_see in dol2c.py), and the white core of the game's blades is left out here."""
    his = half_saber(r, say, "saber_darksaber2", "W_DarkSaber_C")
    if not his: return None
    try: dark_picture()
    except Exception as e:
        say("The blade of the darksaber stays white (%r)" % e)
        return his
    g = bytearray(his[1])
    at = u32(his[0], u32(his[0], 0x68) + 8)               # the second surface: the blade
    n = u32(g, at + 16)
    if g[at + 32] & 0xF8 not in (0x90, 0x98) or n > 8192: raise ValueError("another blade than expected")
    g[at + 32:at + 32 + n] = bytes(n)                     # a list of nothing
    return his[0], bytes(g), his[2]


def md_voice(pk, who, calls, on, off, swing=None, more={}):        # voice, switching on and off, and with "swing" the strokes, from Movie Duels
    v, s = (pk, "sound/chars/%s/misc/" % who), ("MD_Hilts.pk3", "sound/weapons/saber/")
    d = {("%s%d" if k.startswith("line") else "%s%02d") % (k, i + 1): (v, n) for k, l in calls.items() for i, n in enumerate(l)}
    d.update({"swing%02d" % (i + 1): (s, n) for i, n in enumerate(swing or ())}, on=(s, on), off=(s, off), **{k: (s, n) for k, n in more.items()})
    return {} if swing else {"swing%02d" % (i + 1): n for i, n in enumerate(BLADE)}, d


def revan_voice(light=False):                             # voice, and the switching on and off that his hilt has there, from Movie Duels
    v, s = ("MD_Models_KOTOR.pk3", "sound/chars/revan/misc/"), ("MD_Hilts.pk3", "sound/weapons/saber/")
    calls = dict(flinch=("pain25", "pain50", "pain75"), grunt=("land1", "gasp1"), heavy=("pain100",), death=("death1", "death2"),
                 line_in=("taunt2", "taunt3"), line_t=("gloat2", "gloat3"), line_win=("victory2", "victory3"))
    if light: calls.update(line_t=("deflect1", "taunt2"), line_win=("victory3", "victory2"))    # no gloating
    d = {("%s%d" if k.startswith("line") else "%s%02d") % (k, i + 1): (v, n) for k, l in calls.items() for i, n in enumerate(l)}
    d.update(on=(s, "saberon" if light else "enemy_saber_on"), off=(s, "saberoff" if light else "enemy_saber_off"))
    return {"swing%02d" % (i + 1): n for i, n in enumerate(BLADE)}, d


def maul_voice():                                         # the disc has no voice for him: all of it from Movie Duels
    v = (PT, "sound/chars/darthmaul/misc/")
    calls = dict(flinch=("pain25", "pain50", "pain75"), grunt=("combat1", "combat2", "combat3"), heavy=("anger1", "anger2"), death=("death1", "death2"),
                 line_in=("taunt1", "taunt2"), line_t=("taunt3", "gloat1"), line_win=("victory1", "victory2"))
    here = dict({"swing%02d" % (i + 1): n for i, n in enumerate(BLADE)}, on="saber_on03", off="saber_off01")
    return here, {("%s%d" if k.startswith("line") else "%s%02d") % (k, i + 1): (v, n) for k, l in calls.items() for i, n in enumerate(l)}


def clone_voice():                                        # the Maul of the series: its own voice, all of it from Movie Duels
    v = (PT, "sound/chars/maul_tcw/misc/")
    calls = dict(flinch=("pain25", "pain50", "pain75"), grunt=("pushed2", "choke1"), heavy=("pushed3", "pain100"), death=("death2",),
                 line_in=("taunt1", "taunt2"), line_t=("deflect1", "gloat2"), line_win=("victory1", "victory2"))
    here = dict({"swing%02d" % (i + 1): n for i, n in enumerate(BLADE)}, on="saber_on03", off="saber_off01")
    return here, {("%s%d" if k.startswith("line") else "%s%02d") % (k, i + 1): (v, n) for k, l in calls.items() for i, n in enumerate(l)}


def rebel_maul():                                         # his lines from the later series; the short cries are only there for the Maul of The Clone Wars (the same voice)
    here, d = md_voice(OT, "maul_rebels", dict(line_in=("taunt1", "taunt3"), line_t=("gloat3", "gloat1"), line_win=("victory1", "victory2")), "enemy_saber_on", "enemy_saber_off")
    return here, dict({k: v for k, v in clone_voice()[1].items() if not k.startswith("line")}, **d)


def savage_voice():                                       # voice and blades from Movie Duels
    v, s = (PT, "sound/chars/savage_opress/misc/"), ("MD_Hilts.pk3", "sound/weapons/saber/")
    calls = dict(flinch=("pain25", "pain50", "pain75"), grunt=("pushed1", "pushed2", "pushed3"), heavy=("pain100", "land1"), death=("death1", "death2"),
                 line_in=("taunt1", "taunt2"), line_t=("taunt3",), line_win=("victory1", "gloat2"))
    d = {("%s%d" if k.startswith("line") else "%s%02d") % (k, i + 1): (v, n) for k, l in calls.items() for i, n in enumerate(l)}
    d.update({"swing%02d" % k: (s, "savagehup%d" % k) for k in (1, 2, 3)}, on=(s, "savage_saber_on"), off=(s, "savage_saber_off"))
    return {}, d


def starkiller_voice(dark):
    return voice(LEG, "starkiller", ("hero_flinch1", "hero_flinch3", "hero_flinch4"), ("hero_attack1", "hero_attack2"), ("hero_effort1", "hero_effort2"), ("hero_death", "hero_death2"),
                 *((("taunt3", "taunt4"), ("taunt1", "gloat1"), ("gloat2",)) if dark else (("taunt1", "taunt2"), ("taunt3", "taunt4"), ("gloat1", "gloat2"))), BLADE, "saber_on01", "saber_off01")


def kota_voice():
    return voice(LEG, "kota", ("kota_flinch1", "kota_flinch2", "kota_flinch3", "kota_flinch4"), ("kota_grunt1", "kota_grunt2"), ("kota_grunt3",), ("cs_kota_death",),
                 ("taunt1", "taunt2"), ("anger1", "anger2"), ("victory1", "victory2"), BLADE, "saber_on02", "saber_off01")


def vader_voice():                                        # as the one of the first download has it
    return voice(OT, "darthvader", ("vader_flinch1", "vader_flinch2", "vader_flinch3"), ("vader_grunt1", "vader_grunt2"), ("vader_grunt1",), ("vader_death",),
                 ("taunt1", "taunt3"), ("taunt2", "taunt4"), ("victory1",), BLADE, "saber_on03", "saber_off01")


# Metal feet: the steps of this game's own droids.
STEPS = {"sfx_GEG_GeneralGrievous.gsb": tuple("cwfx_batdroid_step%d" % k for k in (1, 2, 3, 4))}
METAL = {"StepLeft": (204, 0, 5000, 0.88, 0.94, ("cwfx_batdroid_step1", "cwfx_batdroid_step3")), "StepRight": (204, 0, 5000, 0.88, 0.94, ("cwfx_batdroid_step2", "cwfx_batdroid_step4"))}

MAUL = maul_voice()

FIGHTERS = [
    dict(his="SKR_Starkiller", rod="W056_SkrSaber", code="skr", place=("320.0", "187.0", "0.0"), like="PLO", heard="Skr", say="Starkiller",
         body="a001_costume_01", hilt="W0017_SaberHilt01", donor="PLO_PloKoon", words="Plo", own="cwfx_plo_", prop="R_Prop1", good="false", glow=("1.0", "0.05", "0.05", "1.0"),
         look={"A001_Costume_01_Body": (body_of, "A001_Costume_01_Body", "A001_Costume_01_Body_N"), "A001_Costume_01_Head": (body_of, "A001_Costume_01_Head", "A001_Costume_01_Head_N"),
               "A001_Costume_01_Shiney": (body_of, "A001_Costume_01_Body", "A001_Costume_01_Body_N"), "A001_Costume_01_Bkf": (cloth_of, "A001_Costume_01_Body", "A001_Costume_01_Body_N"),
               "A001_Costume_01_Lights": (body_of, "A001_Costume_01_Body", "A001_Costume_01_Body_N"), "A001_Costume_01_Cloth": (cloth_of, "A001_Costume_01_Body", "A001_Costume_01_Body_N"),
               "SaberHilt01_Main": (metal_of, "P_SaberHilt01", ""), "SaberHilt01_Mask": (metal_of, "P_SaberHilt01", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(110, 24, 24),
         md=voice(LEG, "starkiller", ("hero_flinch1", "hero_flinch3", "hero_flinch4"), ("hero_attack1", "hero_attack2"), ("hero_effort1", "hero_effort2"), ("hero_death", "hero_death2"),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("gloat1", "gloat2"), BLADE, "saber_on01", "saber_off01")),
    dict(his="QGJ_QuiGonJinn", rod="W057_QgjSaber", code="qgj", place=("284.0", "242.0", "0.0"), like="WIN", heard="QuiGon", say="Qui-Gon Jinn",
         body="a001_costume_quigon", hilt="W0071_QuiGonSaber", donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="true", glow=("0.1", "1.0", "0.15", "1.0"),
         look={"A001_Costume_QuiGon_Body": (body_of, "A001_Costume_QuiGon_Body", "A001_Costume_QuiGon_Body_N"), "A001_Costume_QuiGon_Head": (body_of, "A001_Costume_QuiGon_Head", "A001_Costume_QuiGon_Head_N"),
               "A001_Costume_QuiGon_Hair": (cloth_of, "A001_Costume_QuiGon_Head", "A001_Costume_QuiGon_Head_N"), "A001_Costume_QuiGon_Leath": (body_of, "A001_Costume_QuiGon_Body", "A001_Costume_QuiGon_Body_N"),
               "A001_Costume_QuiGon_Cloth": (cloth_of, "A001_Costume_QuiGon_Body", "A001_Costume_QuiGon_Body_N"), "QuiGonSaber_Main": (metal_of, "P_QuiGonSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=voice(PT, "quigon", ("quigon_flinch1", "quigon_flinch2"), ("quigon_grunt1", "quigon_grunt2"), ("quigon_grunt1", "quigon_grunt2"), ("quigon_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on01", "saber_off01")),
    dict(his="SHG_ShadowGuard", rod="W058_ShgLance", code="shg", place=("384.0", "187.0", "0.0"), like="ASJ", heard="ShdGrd", say="The Shadow Guard",
         body="a061_empdisciple01", hilt="W0035_DiscipleSaber", donor=M.HIS, base=ANA, upright=True, words="MagGrd", instead="Anakin", own="cwfx_ana_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), arms=True, robe=True,
         look={"A061_EmpD_Gloss": (body_of, "A061_EmpDesciple01", "A061_EmpDesciple01_N"), "A061_EyeGlass": (shine_of, "A061_EmpDesciple01", "A061_EmpDesciple01_N"),
               "A061_EmpDesciple01": (cloth_of, "A061_EmpDesciple01", "A061_EmpDesciple01_N"), "Standard_12": (cloth_of, "A061_EmpDesciple01" + DIM, "A061_EmpDesciple01_N"), "DiscipleSaber_Main": (metal_of, "P_DiscipleSaber", "")},
         face=(4.6, 163, 6.4, 168), rim=(1.0, 0.12, 0.1), back=(96, 20, 24),
         md=voice(OT, "royalguard", ("empdisciple_flinch1", "empdisciple_flinch2", "empdisciple_flinch3", "empdisciple_flinch4"), ("empdisciple_grunt1", "empdisciple_grunt2"),
                  ("empdisciple_grunt3", "empdisciple_flinch4"), ("empdisciple_death1",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE[:3], "saber_on02", "saber_off01"), deep=0.8),
    dict(his="SDS_Sidious", rod="W059_SdsSaber", code="sds", place=("256.0", "187.0", "0.0"), like="SAB", heard="Sidio", say="Darth Sidious",
         body="a001_costume_emperor", hilt="W0063_EmperorSaber", donor="CDO_CountDooku", words="Dooku", own="cwfx_cdo_", prop="R_Prop2", good="false", glow=("1.0", "0.05", "0.05", "1.0"),
         look={"A001_Costume_Emp_Head": (body_of, "A001_Costume_Emp_Head", "A001_Costume_Emp_Head_N"), "A001_Costume_Emp_Body": (body_of, "A001_Costume_Emp_Body", "A001_Costume_Emp_Body_N"),
               "A001_Costume_Emp_Cloth": (cloth_of, "A001_Costume_Emp_Body", "A001_Costume_Emp_Body_N"), "A001_Costume_Emp_Hood": (cloth_of, "A001_Costume_Emp_Body", "A001_Costume_Emp_Body_N"),
               "A001_Costume_Emp_ClothInside": (cloth_of, "A001_Costume_Emp_Body", "A001_Costume_Emp_Body_N"),
               "EmperorSaber_Main": (metal_of, "P_EmperorSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=voice(LEG, "palpatine_tfu", ("emperor_flinch1", "emperor_flinch2"), ("emperor_grunt1", "emperor_grunt2"), ("emperor_warcry",), ("emperor_flinch2",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on03", "saber_off01")),
    dict(his="DML_DarthMaul", rod="W060_DmlSaber", code="dml", place=("350.0", "140.0", "0.0"), like="CDO", heard="Dml", say="Darth Maul",
         body="a001_costume_maul", hilt="W0039_PhobosSaber", tool=maul_saber, donor="KIT_KitFisto", words="Kit", own="cwfx_kit_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"),
         look={"A001_DarthMaul_Head": (body_of, "A001_DarthMaul_Head", "A001_Darthmaul_Head_N"), "A001_DarthMaul_Body": (body_of, "A001_DarthMaul_Body", "A001_Darthmaul_Body_N"),
               "A001_DarthMaul_Leather": (body_of, "A001_DarthMaul_Body", "A001_Darthmaul_Body_N"), "A001_DarthMaul_Cloth": (cloth_of, "A001_DarthMaul_Body", "A001_Darthmaul_Body_N"),
               "PhobosSaber_Main": (metal_of, "P_PhobosSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(110, 20, 20), md=MAUL),
    dict(his="KTA_GenKota", rod="W061_KtaSaber", code="kta", place=("355.0", "242.0", "0.0"), like="KIT", heard="Kota", say="General Kota",
         body="a001_costume_kota", hilt="W0061_KotaSaber", donor="WIN_MaceWindu", words="Mace", own="cwfx_win_", prop="R_Prop1", good="true", glow=("0.1", "1.0", "0.15", "1.0"),
         look={"A051_Kota_Costume_Head": (body_of, "A051_Kota_Costume_Head", "A051_Kota_Costume_Head_N"), "A051_Metal_C": (body_of, "A051_Kota_Costume_Metal", "A051_Kota_Costume_Metal_N"),
               "A051_Kota_Costume_Body": (body_of, "A051_Kota_Costume_Body", "A051_Kota_Costume_Body_N"), "A051_ArmMetal_C": (body_of, "A051_Kota_Costume_Metal", "A051_Kota_Costume_Metal_N"),
               "A051_Kota_Costume_Hair": (body_of, "A051_Kota_Costume_Hair", "A051_Kota_Ravis_Hair_N"),
               "KotaSaber_Main": (metal_of, "P_KotaSaber", ""), "KotaSaber_CULL": (metal_of, "P_KotaSaber", "")}, solid=("A051_Kota_Costume_Hair",),
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=voice(LEG, "kota", ("kota_flinch1", "kota_flinch2", "kota_flinch3", "kota_flinch4"), ("kota_grunt1", "kota_grunt2"), ("kota_grunt3",), ("cs_kota_death",),
                  ("taunt1", "taunt2"), ("anger1", "anger2"), ("victory1", "victory2"), BLADE, "saber_on02", "saber_off01")),
    dict(his="ANK_AnakinSith", rod="W062_AnkSaber", code="ank", place=("242.0", "310.0", "0.0"), like="ANA", heard="AnkEp3", say="Anakin Skywalker",
         body="a001_costume_anakin", hilt="W0065_AnakinSaber", donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="true", glow=("0.1", "0.35", "1.0", "1.0"),
         look={"A001_Costume_Anakin_Body": (cloth_of, "A001_Costume_Anakin_Body", "A001_Costume_Anakin_Body_N"), "A001_Costume_Anakin_Head": (body_of, "A001_Costume_Anakin_Head", "A001_Costume_Anakin_Head_N"),
               "A001_Costume_Anakin_Hair": (holed_of, "A001_Costume_Anakin_Head", "A001_Costume_Anakin_Head_N"), "A001_Costume_Anakin_Hair2": (holed_of, "A001_Costume_Anakin_Head", "A001_Costume_Anakin_Head_N"),
               "A001_Costume_Anakin_Hair3": (holed_of, "A001_Costume_Anakin_Head", "A001_Costume_Anakin_Head_N"), "A001_Costume_Anakin_Shiny": (body_of, "A001_Costume_Anakin_Body", "A001_Costume_Anakin_Body_N"),
               "A001_Costume_Anakin_Cloth": (cloth_of, "A001_Costume_Anakin_Body", "A001_Costume_Anakin_Body_N"),
               "AnakinSaber_Main": (metal_of, "P_AnakinSaber", ""), "AnakinSaber_CULL": (metal_of, "P_AnakinSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=voice(PT, "anakin_ep3", ("anakin_flinch1", "anakin_flinch2"), ("anakin_grunt1", "anakin_grunt2"), ("anakin_grunt1", "anakin_grunt2"), ("anakin_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on01", "saber_off01"),
         costumes=tuple(dict(mdbody=k) for k in ("anakin_cw", "anakin_robe"))),    # as in the later years of The Clone Wars, with the forearm guards of the clones; and as in Episode III, in his robe
    dict(his="OBK_ObiWanRot", rod="W063_ObkSaber", code="obk", place=("398.0", "310.0", "0.0"), like="OBI", heard="ObiEp3", say="Obi-Wan Kenobi",
         body="a001_costume_obiwan", hilt="W0066_ObiwanSaber", donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="true", glow=("0.1", "0.35", "1.0", "1.0"),
         look={"A001_ObiWan_head": (body_of, "A001_ObiWan_head", "A001_ObiWan_head_N"), "A001_ObiWan_body": (cloth_of, "A001_ObiWan_body", "A001_ObiWan_body_N"),
               "A001_ObiWan_leather": (body_of, "A001_ObiWan_body", "A001_ObiWan_body_N"),
               "A001_ObiWan_cloth": (cloth_of, "A001_ObiWan_body", "A001_ObiWan_body_N"), "ObiwanSaber_Main": (metal_of, "P_ObiwanSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=voice(PT, "obiwan_ep3", ("obiwan_flinch1", "obiwan_flinch2"), ("obiwan_grunt1", "obiwan_grunt2"), ("obiwan_grunt1", "obiwan_grunt2"), ("obiwan_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on01", "saber_off01"),
         costumes=tuple(dict(mdbody=k) for k in ("obiwan_cw", "obiwan_robe"))),
    dict(his="KNT_KentoMarek", rod="W064_KntSaber", code="knt", place=("320.0", "310.0", "0.0"), like="ASO", heard="Knt", say="Kento Marek",
         body="a065_father", hilt="W0062_FatherSaber", donor="PLO_PloKoon", words="Plo", own="cwfx_plo_", prop="R_Prop1", good="true", glow=("0.1", "0.35", "1.0", "1.0"),
         look={"A065_Father_Body": (holed_of, "A065_Father_Body", "A065_Father_Body_N"), "A065_Father_Head": (cloth_of, "A065_Father_Head", "A065_Father_Head_N"),
               "A065_Father_Hood": (cloth_of, "A065_Father_Hood", "A065_Father_Hood_N"), "A065_Father_Shiney": (holed_of, "A065_Father_Body", "A065_Father_Body_N"),
               "A065_Father_LBelt": (holed_of, "A065_Father_Body", "A065_Father_Body_N"), "A065_Father_DBelt": (holed_of, "A065_Father_Body", "A065_Father_Body_N"),
               "FatherSaber_Main": (metal_of, "P_FatherSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=voice(LEG, "kentomarek", ("father_flinch1", "father_flinch2", "father_flinch3"), ("father_grunt1", "father_grunt2"), ("father_grunt1", "father_grunt2"), ("father_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on02", "saber_off01")),
    dict(his="DSL_Desolous", rod="W065_DslSaber", code="dsl", place=("409.0", "140.0", "0.0"), like="GEG", heard="Dsl", say="Darth Desolous",
         body="a001_costume_desolous", hilt="W0038_DesolousSaber", donor="KIT_KitFisto", words="Kit", own="cwfx_kit_", prop="R_Prop1", good="false", glow=("1.0", "0.05", "0.05", "1.0"),
         look={"A059_DarthDesolous_Body_C": (cloth_of, "A059_DarthDesolous_Body_C", "A059_DarthDesolous_Body_C_N"), "A059_DarthDesolous_Head_C": (cloth_of, "A059_DarthDesolous_Head_C", "A059_DarthDesolous_Head_C_N"),
               "A059_DarthDesolous_Cape_C": (cloth_of, "A059_DarthDesolous_Cape_C", "A059_DarthDesolous_Cape_C_N"),
               "DesolousSaber_Main": (metal_of, "P_DesolousSaber", ""), "DesolousSaber_Cull": (metal_of, "P_DesolousSaber", "")},
         face=(5.0, 167, 6.8, 172), rim=(1.0, 0.2, 0.15), back=(96, 20, 24),
         md=voice(LEG, "darthdesolous", ("desolous_flinch1", "desolous_flinch2", "desolous_flinch3"), ("desolous_grunt1", "desolous_grunt2", "desolous_grunt3"), ("desolous_warcry",), ("desolous_death",),
                  ("taunt1", "taunt2"), ("taunt3", "anger1"), ("victory1", "victory2"), BLADE, "saber_on03", "saber_off01")),
    dict(his="LUK_LukeRot", rod="W066_LukSaber", code="luk", place=("261.0", "92.0", "0.0"), like="CDO", heard="LukeE6", say="Luke Skywalker",
         body="a001_costume_epviluke", hilt="W0072_EpVI_LukeSaber", donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="true", glow=("0.1", "1.0", "0.15", "1.0"),
         look={"A001_epVILukeHead": (body_of, "A001_epVILukeHead", "A001_epVILukeHead_N"), "A001_epVILukeBody": (cloth_of, "A001_epVILukeBody", "A001_epVILukeBody_N"),
               "A001_epVILukeLeather": (cloth_of, "A001_epVILukeBody", "A001_epVILukeBody_N"), "A001_epVILukeMetal": (cloth_of, "A001_epVILukeBody", "A001_epVILukeBody_N"),
               "A001_epVILukeHair1": (holed_of, "A001_epVILukeHead", "A001_epVILukeHead_N"), "A001_epVILukeHair2": (holed_of, "A001_epVILukeHead", "A001_epVILukeHead_N"),
               "EpVI_LSaber_Main": (metal_of, "P_EpVI_LukeSaber", "")},
         shown=("A001_epVILukeHead",), face=(5.6, 158, 6.9, 164.5), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=voice(OT, "luke_rotj", ("luke_flinch1", "luke_flinch2"), ("luke_grunt1", "luke_grunt2"), ("luke_grunt1", "luke_grunt2"), ("luke_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on01", "saber_off01")),
    dict(his="DKU_DookuSith", rod="W068_DkuSaber", code="dku", place=("232.0", "140.0", "0.0"), like="CDO", heard="DkuCt", say="Count Dooku",
         body="a001_costume_dooku", hilt="W0069_DookuSaber", tool=own_dooku_saber, donor="CDO_CountDooku", words="Dooku", own="cwfx_cdo_", prop="R_Prop2", good="false", glow=("1.0", "0.05", "0.05", "1.0"),
         look={"A001_Dooku_Body": (body_of, "A001_Dooku_Body", "A001_Dooku_Body_N"), "A001_Dooku_Head": (body_of, "A001_Dooku_Head", "A001_Dooku_Head_N"),
               "A001_Dooku_Shiny": (body_of, "A001_Dooku_Body", "A001_Dooku_Body_N"), "A001_Dooku_Cloth": (cloth_of, "A001_Dooku_Body", "A001_Dooku_Body_N"),
               "A001_Dooku_InCloth": (cloth_of, "A001_Dooku_Body", "A001_Dooku_Body_N"), "DookuSaber_Main": (metal_of, "P_DookuSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice(PT, "dooku", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "pushed1"), heavy=("pain100", "land1"), death=("death1", "death2"),
                     line_in=("taunt1", "taunt2"), line_t=("taunt3", "gloat1"), line_win=("victory1", "victory2")), "enemy_saber_on", "enemy_saber_off")),
    dict(his="MCE_MaceRot", front=-10.0, rod="W067_MceSaber", code="mce", place=("379.0", "92.0", "0.0"), like="CDO", heard="Mce3", say="Mace Windu",
         body="a001_costume_mace", hilt="W0068_MaceSaber", donor="WIN_MaceWindu", words="Mace", own="cwfx_win_", prop="R_Prop1", good="true", glow=("0.6", "0.25", "1.0", "1.0"),
         look={"A001_MaceWindu_Head": (body_of, "A001_Costume_Mace_head", "A001_Costume_Mace_head_N"), "A001_MaceWindu_Body": (cloth_of, "A001_Costume_Mace_body", "A001_Costume_Mace_body_N"),
               "A001_MaceWindu_Leather": (body_of, "A001_Costume_Mace_body", "A001_Costume_Mace_body_N"),
               "A001_MaceWindu_Cloth": (cloth_of, "A001_Costume_Mace_body", "A001_Costume_Mace_body_N"), "MaceSaber_Main": (metal_of, "P_MaceSaber", "")},
         face=(5.3, 160, 6.6, 167), rim=(0.75, 0.35, 1.0), back=(66, 30, 104),
         md=voice(PT, "mace_windu", ("mace_flinch1", "mace_flinch2"), ("mace_flinch1",), ("mace_grunt1", "mace_flinch2"), ("mace_death",),
                  ("taunt1", "taunt2"), ("taunt3", "taunt4"), ("victory1", "victory2"), BLADE, "saber_on01", "saber_off01")),
    dict(his="TCM_MaulClone", rod="W069_TcmSaber", code="tcm", place=("242.0", "310.0", "0.0"), like="CDO", heard="TcMaul", say="Maul (The Clone Wars)",
         mdbody="maul_cyber_tcw", body=mdbody.WHO["maul_cyber_tcw"], size=1.2, floor=-5.0, hilt="W0028_SaberHilt04", tool=half_saber, donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="false", glow=("1.0", "0.05", "0.05", "1.0"), metal=True,
         look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(110, 20, 20), md=clone_voice(),
         costumes=tuple(dict(mdbody="maul_tcw", skin=k + ".skin", size=1.0, floor=-0.5, metal=False, pace=(401, 243, 194, 214, 126))      # on his own legs: as tall as the film's
                        for k in ("model_default", "model_solo", "model_hood", "model_solo_hood"))),
    dict(his="SVO_SavageOpress", rod="W070_SvoSaber", code="svo", place=("320.0", "310.0", "0.0"), like="CDO", heard="Savo", say="Savage Opress",
         mdbody="savage_opress", body=mdbody.WHO["savage_opress"], size=1.2, hilt="W0028_SaberHilt04", tool=savage_saber, donor="WIN_MaceWindu", words="Mace",
         own="cwfx_win_", prop="R_Prop1", good="false", glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(96, 72, 20), md=savage_voice()),
    dict(his="RVN_DarthRevan", rod="W071_RvnSaber", code="rvn", place=("320.0", "310.0", "0.0"), like="SAB", heard="Revan", say="Darth Revan",
         mdbody="revan", body=mdbody.WHO["revan"], hilt="W0028_SaberHilt04", tool=revan_saber, donor="ASJ_Asajj", words="Asajj", own="cwfx_asj_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), left=("W072_RvnSaber2", revan_left, ("0.6", "0.15", "1.0", "1.0")), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20), md=revan_voice()),
    dict(his="RVL_RevanJedi", rod="W073_RvlSaber", code="rvl", place=("256.0", "187.0", "0.0"), like="CDO", heard="RevnJ", say="Revan",
         mdbody="revan_jedi", body=mdbody.WHO.get("revan_jedi"), hilt="W0028_SaberHilt04", tool=revan_left, donor="CDO_CountDooku", words="Dooku", own="cwfx_cdo_", prop="R_Prop2", good="true",
         glow=("0.6", "0.15", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.75, 0.35, 1.0), back=(66, 30, 104), md=revan_voice(True)),
    dict(his="MLK_DarthMalak", rod="W074_MlkSaber", code="mlk", place=("242.0", "310.0", "0.0"), like="CDO", heard="Malk", say="Darth Malak",    # heavy strokes with both hands
         mdbody="malak", body=mdbody.WHO.get("malak"), size=1.07, hilt="W0028_SaberHilt04", tool=md_saber("saber_malak", "W_MalakSaber_C", 1.07), donor="WIN_MaceWindu", words="Mace", own="cwfx_win_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice("MD_Models_KOTOR.pk3", "malak", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100", "pushed1"), death=("death1", "death3"),
                     line_in=("taunt5", "taunt2"), line_t=("taunt6", "gloat3"), line_win=("victory1", "victory3")), "enemy_saber_on", "enemy_saber_off")),
    dict(his="NHL_DarthNihilus", rod="W075_NhlSaber", code="nhl", place=("398.0", "310.0", "0.0"), like="CDO", heard="Nihil", say="Darth Nihilus",    # calm, one hand, lightning: as the Emperor
         mdbody="nihilus", body=mdbody.WHO.get("nihilus"), size=1.1, floor=-6.0, hilt="W0028_SaberHilt04", tool=md_saber("saber_nihilus", "W_NihilusSaber_C", 1.1), donor="CDO_CountDooku", words="Dooku", own="cwfx_cdo_", prop="R_Prop2", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice("MD_Models_KOTOR.pk3", "nihilus", dict(flinch=("gurp1", "gurp2", "jump1"), grunt=("land1", "jump1"), heavy=("pain100",), death=("death1",),
                     line_in=("deflect1", "deflect3"), line_t=("pushfail",), line_win=("victory2",)), "enemy_saber_on", "enemy_saber_off")),
    dict(his="SIO_DarthSion", rod="W076_SioSaber", code="sio", place=("284.0", "242.0", "0.0"), like="CDO", heard="DrSion", say="Darth Sion",    # wild and hard
         mdbody="sion", body=mdbody.WHO.get("sion"), size=1.04, hilt="W0028_SaberHilt04", tool=md_saber("saber_sion", "W_SionSaber_C", 1.04), donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice("MD_Models_KOTOR.pk3", "sion", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "gasp"), heavy=("pain100", "land1"), death=("death1",),
                     line_in=("taunt3", "anger2"), line_t=("taunt5", "combat2"), line_win=("victory1", "victory2")), "enemy_saber_on", "enemy_saber_off")),
    dict(his="KRA_KreiaTraya", rod="W077_KraSaber", code="kra", place=("355.0", "242.0", "0.0"), like="SAB", heard="Kreia", say="Kreia",    # one hand: she has only one
         mdbody="kreia", body=mdbody.WHO.get("kreia"), size=0.96, hilt="W0028_SaberHilt04", tool=md_saber("saber_revan", "W_KreiaSaber_C", 0.96), donor="CDO_CountDooku", words="Dooku", own="cwfx_cdo_", prop="R_Prop2", good="true",
         glow=("0.1", "1.0", "0.1", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=md_voice("MD_Models_KOTOR.pk3", "kreia", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100",), death=("death2", "death1"),
                     line_in=("taunt4", "taunt3"), line_t=("taunt2", "gloat2"), line_win=("victory1", "victory3")), "saberon", "saberoff")),
    dict(his="BST_BastilaShan", rod="W078_BstSaber", code="bst", place=("384.0", "187.0", "0.0"), like="SAB", heard="Bst", say="Bastila Shan",    # a saber with two blades, as Darth Maul
         mdbody="bastila", body=mdbody.WHO.get("bastila"), size=0.97, hilt="W0028_SaberHilt04", tool=md_saber("saber_bastila", "W_BastilaSaber_C", 0.97, two=True), donor="PLO_PloKoon", words="Plo", own="cwfx_plo_", prop="R_Prop1", good="true",
         glow=("1.0", "0.85", "0.1", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.85, 0.3), back=(104, 84, 24),
         md=md_voice("MD_Models_KOTOR.pk3", "bastila", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "pushed1"), heavy=("pain100",), death=("death1", "death3"),
                     line_in=("taunt1", "taunt3"), line_t=("taunt2", "taunt4"), line_win=("victory1", "victory2")), "saberon", "saberoff")),
    dict(his="VIZ_PreVizsla", rod="W079_VizSaber", code="viz", place=("398.0", "310.0", "0.0"), like="CDO", heard="Vizsla", say="Pre Vizsla",    # a warrior, hard strokes. There are only two sentences of his own: the voice is that of his Death Watch
         mdbody="vizsla", body=mdbody.WHO.get("vizsla"), hilt="W0028_SaberHilt04", tool=dark_saber, donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="false",
         glow=("0.45", "0.45", "0.5", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.6, 0.65, 0.8), back=(36, 44, 64),
         md=md_voice(PT, "mando_dw", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "pushed2"), heavy=("pain100", "land1"), death=("death1", "death2"),
                     line_in=("taunt2", "taunt4"), line_t=("gloat1", "gloat3"), line_win=("victory1", "victory2")), "darksaberon", "darksaberoff", ("darksaberhup1", "darksaberhup2", "darksaberhup3"), dict(hum="darksaberhum", block="darksaberblock1"))),
    dict(his="BOF_BarrissOffee", rod="W080_BofSaber", code="bof", place=("284.0", "242.0", "0.0"), like="ASO", heard="Bariss", say="Barriss Offee",    # a Padawan as Ahsoka
         mdbody="barriss", body=mdbody.WHO.get("barriss"), size=0.92, floor=-17.0, hilt="W0028_SaberHilt04", tool=md_saber("saber_barriss", "W_BarrissSaber_C", 0.92), donor="ASO_Ahsoka", words="Ahsoka", own="cwfx_aso_", prop="R_Prop1", good="true",
         glow=("0.1", "0.3", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=md_voice(PT, "barriss_offee", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100",), death=("death2", "death3"),
                     line_in=("taunt1", "taunt2"), line_t=("taunt3", "gloat1"), line_win=("victory1",)), "saberonquick", "saberoff")),
    dict(his="AAY_AaylaSecura", rod="W081_AaySaber", code="aay", place=("355.0", "242.0", "0.0"), like="KIT", heard="Aay", say="Aayla Secura",    # quick, leaps and turns
         mdbody="aayla", body=mdbody.WHO.get("aayla"), size=0.95, hilt="W0028_SaberHilt04", tool=md_saber("saber_aayla", "W_AaylaSaber_C", 0.95), donor="KIT_KitFisto", words="Kit", own="cwfx_kit_", prop="R_Prop1", good="true",
         glow=("0.1", "0.3", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=md_voice(PT, "aayla", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "pushed1"), heavy=("pain100",), death=("death1", "death3"),
                     line_in=("taunt1", "taunt3"), line_t=("taunt2", "gloat2"), line_win=("victory1", "victory3")), "saberon", "saberoff")),
    dict(his="SHT_ShaakTi", rod="W082_ShtSaber", code="sht", place=("256.0", "187.0", "0.0"), like="ASO", heard="ShkTii", say="Shaak Ti",    # a Togruta as Ahsoka; no sound of dying there: the nearest
         mdbody="shaak_ti", body=mdbody.WHO.get("shaak_ti"), size=1.04, hilt="W0028_SaberHilt04", tool=md_saber("saber_shaak_ti", "W_ShaakTiSaber_C", 1.04), donor="ASO_Ahsoka", words="Ahsoka", own="cwfx_aso_", prop="R_Prop1", good="true",
         glow=("0.1", "0.3", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=md_voice(PT, "shaak_ti", dict(flinch=("pain25", "pain50", "pain75"), grunt=("combat1", "combat2"), heavy=("pain100", "land1"), death=("choke1", "choke2"),
                     line_in=("taunt2", "taunt3"), line_t=("gloat1", "pushfail"), line_win=("victory",)), "saberon", "saberoff")),
    dict(his="ADI_AdiGallia", rod="W083_AdiSaber", code="adi", place=("320.0", "187.0", "0.0"), like="PLO", heard="Adi", say="Adi Gallia",    # of the council: calm, one hand
         mdbody="adi_gallia", body=mdbody.WHO.get("adi_gallia"), size=1.02, hilt="W0028_SaberHilt04", tool=md_saber("saber_shaak_ti", "W_AdiSaber_C", 1.02), donor="PLO_PloKoon", words="Plo", own="cwfx_plo_", prop="R_Prop1", good="true",
         glow=("0.1", "0.3", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=md_voice(PT, "adi_gallia", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100",), death=("death1", "death3"),
                     line_in=("taunt4", "taunt1"), line_t=("taunt2", "gloat3"), line_win=("victory1", "victory2")), "saberon", "saberoff")),
    dict(his="LUM_LuminaraUnduli", rod="W084_LumSaber", code="lum", place=("384.0", "187.0", "0.0"), like="OBI", heard="Lumina", say="Luminara Unduli",    # defends herself and waits, as Obi-Wan
         mdbody="luminara", body=mdbody.WHO.get("luminara"), size=0.98, floor=-10.0, hilt="W0028_SaberHilt04", tool=md_saber("saber_luminara", "W_LuminaraSaber_C", 0.98), donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="true",
         glow=("0.1", "1.0", "0.1", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=md_voice(PT, "luminara", dict(flinch=("pain25", "pain50", "pain75"), grunt=("combat1", "combat2"), heavy=("pain100", "pushed3"), death=("death1", "death2"),
                     line_in=("taunt1", "taunt2"), line_t=("gloat3", "combat3"), line_win=("victory2",)), "saberonquick", "saberoff")),
    dict(his="KNJ_KananJarrus", rod="W085_KnjSaber", code="knj", place=("284.0", "242.0", "0.0"), like="CDO", heard="KananJ", say="Kanan Jarrus",    # blind: defends himself and waits, as Obi-Wan
         mdbody="kanan", body=mdbody.WHO.get("kanan"), size=1.04, hilt="W0028_SaberHilt04", tool=md_saber("saber_kanan", "W_KananSaber_C", 1.04), donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="true",
         glow=("0.1", "0.3", "1.0", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104),
         md=md_voice(OT, "kanan", dict(flinch=("pain25", "pain75"), grunt=("jump1", "pain25"), heavy=("pain100",), death=("death1", "death3"), line_in=("taunt1", "taunt4"), line_t=("taunt2", "gloat2"), line_win=("victory1", "victory3")),
                     "saberon", "saberoff")),
    dict(his="EZR_EzraBridger", rod="W086_EzrSaber", code="ezr", place=("355.0", "242.0", "0.0"), like="ASO", heard="EzraBr", say="Ezra Bridger",    # the older one with the green saber
         mdbody="ezra", body=mdbody.WHO.get("ezra"), size=0.98, hilt="W0028_SaberHilt04", tool=md_saber("saber_ezra2", "W_EzraSaber_C", 0.98), donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="true",
         glow=("0.1", "1.0", "0.1", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44),
         md=md_voice(OT, "ezra", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100",), death=("death1", "death2"), line_in=("taunt1", "taunt2"), line_t=("taunt4", "gloat2"), line_win=("victory1", "victory2")),
                     "ezra_saber_on", "ezra_saber_off", ("ezrahup1", "ezrahup2", "ezrahup3"))),
    dict(his="AHR_AhsokaRebels", rod="W087_AhrSaber", code="ahr", place=("320.0", "187.0", "0.0"), like="SAB", heard="AhsRb", say="Ahsoka Tano",    # a white saber in each hand
         mdbody="ahsoka_rebels", body=mdbody.WHO.get("ahsoka_rebels"), size=1.0, hilt="W0028_SaberHilt04", tool=md_saber("saber_ahsoka3", "W_AhsokaSaber3_C"), donor="ASJ_Asajj", words="Asajj", own="cwfx_asj_", prop="R_Prop1", good="true",
         glow=("0.9", "0.9", "0.9", "1.0"), left=("W088_AhrSaber2", md_saber("saber_ahsoka4", "W_AhsokaSaber4_C"), ("0.9", "0.9", "0.9", "1.0")), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.9, 0.95, 1.0), back=(70, 78, 96),
         md=md_voice(OT, "ahsoka_rebels", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "pain25"), heavy=("pain100",), death=("death1", "death2"), line_in=("taunt1", "taunt2"), line_t=("taunt3", "gloat2"), line_win=("victory1", "victory3")),
                     "ahsoka_saber_on", "ahsoka_saber_off")),
    dict(his="MLR_MaulRebels", rod="W089_MlrSaber", code="mlr", place=("320.0", "310.0", "0.0"), like="CDO", heard="Mlr", say="Maul (Rebels)",    # two blades, on metal legs
         mdbody="maul_rebels", body=mdbody.WHO.get("maul_rebels"), size=1.06, hilt="W0028_SaberHilt04", tool=md_saber("saber_maul2", "W_MaulSaber2_C", 1.06, two=True), donor="KIT_KitFisto", words="Kit", own="cwfx_kit_", prop="R_Prop1", good="false", metal=True,
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=rebel_maul()),
    dict(his="GIQ_GrandInquisitor", rod="W090_GiqSaber", code="giq", place=("242.0", "310.0", "0.0"), like="CDO", heard="GrdInq", say="Grand Inquisitor",    # a ring with two blades
         mdbody="inquisitor", body=mdbody.WHO.get("inquisitor"), size=1.07, hilt="W0028_SaberHilt04", tool=md_saber("saber_inquisitor", "W_InquisSaber_C", 1.07, two=True), donor="OBI_ObiWan", words="Obi[wW]an", own="cwfx_obi_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice(OT, "inquisitor", dict(flinch=("pain25", "pain50", "pain75"), grunt=("pushed1", "pushed2"), heavy=("pain100",), death=("death2", "death3"), line_in=("taunt1", "taunt2"), line_t=("anger2", "gloat2"), line_win=("victory3", "victory1")),
                     "inqstr_saber_on", "inqstr_saber_off", ("inqstrhup1", "inqstrhup2", "inqstrhup3"))),
    dict(his="FFB_FifthBrother", rod="W091_FfbSaber", code="ffb", place=("398.0", "310.0", "0.0"), like="CDO", heard="FifB", say="Fifth Brother",    # heavy strokes with one blade
         mdbody="fifth", body=mdbody.WHO.get("fifth"), size=1.08, hilt="W0028_SaberHilt04", tool=md_saber("saber_inquisitor3_single", "W_InquisSaber3_C", 1.08), donor="WIN_MaceWindu", words="Mace", own="cwfx_win_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice(OT, "5thbrother", dict(flinch=("pain25", "pain50", "pain75"), grunt=("pushed1", "pushed2"), heavy=("pain100", "pushed3"), death=("death1", "death2"), line_in=("taunt1", "taunt3"), line_t=("gloat3", "anger1"), line_win=("victory1", "victory3")),
                     "inqstr_saber_on", "inqstr_saber_off", ("inqstrhup1", "inqstrhup2", "inqstrhup3"))),
    dict(his="SVS_SeventhSister", rod="W092_SvsSaber", code="svs", place=("256.0", "187.0", "0.0"), like="ASO", heard="SevSis", say="Seventh Sister",    # a ring with two blades
         mdbody="seventh", body=mdbody.WHO.get("seventh"), size=0.98, hilt="W0028_SaberHilt04", tool=md_saber("saber_inquisitor2", "W_InquisSaber2_C", 0.98, two=True), donor="ASO_Ahsoka", words="Ahsoka", own="cwfx_aso_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice(OT, "7thsister", dict(flinch=("pain25", "pain50", "pain75"), grunt=("jump1", "land1"), heavy=("pain100",), death=("death1", "death3"), line_in=("taunt2", "taunt1"), line_t=("gloat1",), line_win=("victory1", "victory2")),
                     "inqstr_saber_on", "inqstr_saber_off", ("inqstrhup1", "inqstrhup2", "inqstrhup3"))),
    dict(his="EGB_EighthBrother", rod="W093_EgbSaber", code="egb", place=("384.0", "187.0", "0.0"), like="ASO", heard="EigBro", say="Eighth Brother",    # a ring with two blades
         mdbody="eighth", body=mdbody.WHO.get("eighth"), size=1.0, hilt="W0028_SaberHilt04", tool=md_saber("saber_inquisitor4", "W_InquisSaber4_C", 1.0, two=True), donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(84, 16, 20),
         md=md_voice(OT, "8thbrother", dict(flinch=("pain25", "pain50", "pain75"), grunt=("pushed1", "pushed2"), heavy=("pain100", "pushed3"), death=("death1", "death2"), line_in=("taunt1", "taunt3"), line_t=("taunt2", "anger3"), line_win=("victory1", "victory3")),
                     "inqstr_saber_on", "inqstr_saber_off", ("inqstrhup1", "inqstrhup2", "inqstrhup3"))),
    # ---- The Force Unleashed II
    dict(his="SKL_StarkillerII", rod="W094_SklSaber", code="skl", place=("256.0", "187.0", "0.0"), like="SAB", heard="StkII", say="Starkiller (The Force Unleashed II)",    # a blue saber in each hand
         tfu2="apprentice_cato", hilt="W0028_SaberHilt04", tool=tfu2_saber("apprentice_cato", "W_SklSaber_C"), donor="ASJ_Asajj", words="Asajj", own="cwfx_asj_", prop="R_Prop1", good="true",
         glow=("0.1", "0.35", "1.0", "1.0"), left=("W095_SklSaber2", tfu2_saber("apprentice_cato", "W_SklSaber_C"), ("0.1", "0.35", "1.0", "1.0")), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.35, 0.55, 1.0), back=(28, 48, 104), md=starkiller_voice(False), costumes=(dict(tfu2="apprentice_light"),)),
    dict(his="SKD_DarkApprent", rod="W096_SkdSaber", code="skd", place=("320.0", "187.0", "0.0"), like="PLO", heard="SkDrk", say="The Dark Apprentice",    # a red saber in each hand
         tfu2="apprentice_dark", hilt="W0028_SaberHilt04", tool=tfu2_saber("apprentice_dark", "W_SkdSaber_C"), donor="ASJ_Asajj", words="Asajj", own="cwfx_asj_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), left=("W097_SkdSaber2", tfu2_saber("apprentice_dark", "W_SkdSaber_C"), ("1.0", "0.05", "0.05", "1.0")), look={"SaberHilt04_Main": (metal_of, "P_SaberHilt04", "")},
         face=(5.6, 158, 7.4, 163), rim=(1.0, 0.2, 0.15), back=(96, 18, 20), md=starkiller_voice(True)),
    dict(his="KTR_KotaRebel", rod="W098_KtrSaber", code="ktr", place=("384.0", "187.0", "0.0"), like="KIT", heard="KotR", say="General Kota (The Force Unleashed II)",
         tfu2="rham_kota_rebel", hilt="W0061_KotaSaber", tool=tfu2_saber("rham_kota_rebel", "W_KtrSaber_C"), donor="WIN_MaceWindu", words="Mace", own="cwfx_win_", prop="R_Prop1", good="true",
         glow=("0.1", "1.0", "0.15", "1.0"), look={"KotaSaber_Main": (metal_of, "P_KotaSaber", ""), "KotaSaber_CULL": (metal_of, "P_KotaSaber", "")},
         face=(5.6, 158, 7.4, 163), rim=(0.3, 1.0, 0.45), back=(26, 96, 44), md=kota_voice(), costumes=(dict(tfu2="rham_kota_arena"),)),
    dict(his="VDT_VaderKamino", rod="W099_VdtSaber", code="vdt", place=("320.0", "310.0", "0.0"), like="GEG", heard="VadrII", say="Darth Vader (The Force Unleashed II)",    # beside the one of the first download, not in his place
         tfu2="darthvader", size=1.11, hilt="W0055_VaderSaber", tool=tfu2_saber("darthvader", "W_VdtSaber_C", 1.0), donor=ANA, words="Anakin", own="cwfx_ana_", prop="R_Prop1", good="false",
         glow=("1.0", "0.05", "0.05", "1.0"), look={"VaderSaber_Main": (metal_of, "P_VaderSaber", ""), "VaderSaberCull": (metal_of, "P_VaderSaber", "")},
         face=(5.2, 160, 6.6, 166), rim=(1.0, 0.2, 0.15), back=(84, 16, 20), light=1.6, md=vader_voice()),
]


# How fast they go (running, sideways, on guard, sideways with a move of its own): as far as their own legs reach with the donor's steps. With his
# speed the shorter ones would slide over the ground. Those without a line are as long-legged as their donor.
PACE = {"skr": (373, 220, 176, 194, 130), "knt": (373, 220, 176, 194, 130), "ank": (365, 222, 178, 195, 130), "luk": (365, 222, 178, 195, 130),
        "dml": (365, 207, 166, 182, 130), "shg": (352, 195, 156, 172, 125), "sds": (416, 166, 133, 146, 81), "kta": (435, 193, 154, 170, 130),
        "mce": (435, 195, 156, 172, 130), "dsl": (400, 186, 149, 164, 126), "dku": (400, 165, 132, 145, 130), "qgj": (401, 243, 194, 214, 126),
        "obk": (401, 243, 194, 214, 126), "tcm": (474, 290, 232, 255, 142), "svo": (439, 248, 198, 218, 149), "rvn": (460, 227, 181, 200, 84),
        "rvl": (400, 165, 132, 145, 130), "mlk": (465, 209, 167, 184, 139), "nhl": (410, 242, 194, 213, 143), "sio": (380, 231, 185, 203, 135),
        "kra": (384, 158, 127, 139, 125), "bst": (354, 201, 161, 177, 126), "viz": (365, 222, 178, 195, 130),
        "bof": (330, 215, 172, 189, 126), "aay": (380, 177, 142, 156, 120), "sht": (373, 243, 194, 214, 142), "adi": (380, 224, 180, 198, 133), "lum": (393, 238, 190, 210, 123),
        "skl": (460, 227, 181, 200, 84), "skd": (460, 227, 181, 200, 84), "ktr": (435, 193, 154, 170, 130), "vdt": (390, 246, 198, 216, 144)}


def events(c):
    deep = c.get("deep", 1.0)                             # the lance: lower, as it is there
    swing = tuple(k for d in c["md"] for k in d if k.startswith("swing"))
    few = lambda *n: tuple(swing[k % len(swing)] for k in n) if swing else ()      # (the game has room for 4096 names of sounds in all its events together; what comes after them is silent)
    many = lambda k, d={**c["md"][0], **c["md"][1]}: tuple(n for n in d if n.startswith(k))
    say = lambda k: many("line_" + k, c["md"][1])
    e = {"SaberStrikeHoz": (255, 5000, 10000, 0.95, 1.05, swing[:3]), "SaberStrikeVert": (255, 5000, 10000, 0.92, 1.02, few(-1, -2)), "SaberStrikeSpecial": (255, 5000, 10000, 0.86, 0.94, few(2)),
         "SaberStab": (255, 5000, 10000, 1.0, 1.08, few(0)), "SaberReturnIdle": (110, 4000, 9000, 0.82, 0.92, few(1)), "SaberOn": (230, 0, 4000, 1.0, 1.0, ("on",)),
         "SaberOff": (230, 0, 4000, 1.0, 1.0, ("off",)), "Flinch": (255, 0, 4000, 0.98, 1.02, many("flinch")), "Grunt": (230, 0, 4000, 0.98, 1.02, tuple(n + ":0.12" for n in many("grunt"))),
         "HeavyGrunt": (255, 0, 4000, 0.98, 1.02, tuple(n + ":0.4" for n in many("heavy"))), "Death": (255, 0, 5000, 1.0, 1.0, many("death")),
         "Intro": (255, 0, 9000, 1.0, 1.0, say("in")), "Talk": (255, 0, 9000, 1.0, 1.0, say("t")), "Win": (255, 0, 9000, 1.0, 1.0, say("win"))}
    if "hum" in c["md"][1]: e["SaberHum"] = (110, 0, 5000, 1.0, 1.0, ("hum",))
    if "block" in c["md"][1]: e["BlockAttack"] = (255, 0, 5000, 0.94, 1.06, ("block",))      # (when blades meet: mag_sound in dol2c.py)
    return {c["heard"] + k: v[:3] + (v[3] * deep, v[4] * deep) + v[5:] if k.startswith("Saber") else v for k, v in e.items()}


# The sabers as they sound in Movie Duels: switching on, off, the hum, and the strokes (there without their own: the usual ones).
SABERS = {"skr": ("enemy_saber_on", "enemy_saber_off", "saberhum9", ""), "qgj": ("saberon", "enemy_saber_off", "saberhum6", ""), "shg": ("guard_saber_on", "guard_saber_off", "saberhum7", "guardhup123"),
          "sds": ("enemy_saber_on", "enemy_saber_off", "saberhum6", "sidihup123"), "dml": ("enemy_saber_on", "enemy_saber_off", "saberhummaul", "maulhup456"), "kta": ("saberon", "saberoff", "saberhum5", ""),
          "ank": ("saberon", "enemy_saber_off", "saberhumanakin", ""), "obk": ("saberon", "saberoff", "saberhum2", ""), "knt": ("saberon", "saberoff", "saberhum1", ""), "dsl": ("saberonquick", "saberoffquick", "saberhum3", ""),
          "dku": ("dooku_saber_on", "enemy_saber_off", "saberhum3", ""), "luk": ("saberon3", "luke_saber_off", "saberhumluke", "lukehup123"), "mce": ("saberon", "saberoff", "saberhum4", ""), "tcm": ("enemy_saber_on", "enemy_saber_off", "saberhummaul", "maulhup456"),
          "svo": ("savage_saber_on", "savage_saber_off", "saberhumsavage", "savagehup123"), "rvn": ("enemy_saber_on", "enemy_saber_off", "saberhumkotor", ""), "rvl": ("saberon", "saberoff", "saberhumkotor", ""),
          "mlk": ("enemy_saber_on", "enemy_saber_off", "saberhumkotor", ""), "nhl": ("enemy_saber_on", "enemy_saber_off", "saberhumkotor", ""), "sio": ("enemy_saber_on", "enemy_saber_off", "saberhumkotor", ""),
          "kra": ("saberon", "saberoff", "saberhumkotor", ""), "bst": ("saberon", "saberoff", "saberhumkotor", ""), "bof": ("saberonquick", "saberoff", "saberhum5", ""), "aay": ("saberon", "saberoff", "saberhum2", ""),
          "sht": ("saberon", "saberoff", "saberhum4", ""), "adi": ("saberon", "saberoff", "saberhum3", ""), "lum": ("saberonquick", "saberoff", "saberhum1", ""), "knj": ("saberon", "saberoff", "saberhumanakin", "classichup146"),
          "ezr": ("ezra_saber_on", "ezra_saber_off", "saberhum8", "ezrahup123"), "ahr": ("ahsoka_saber_on", "ahsoka_saber_off", "saberhumahsoka", "ezrahup123"), "mlr": ("enemy_saber_on", "enemy_saber_off", "saberhummaul", "maulhup456"),
          "skl": ("saberon", "saberoff", "saberhum2", ""), "skd": ("enemy_saber_on", "enemy_saber_off", "saberhum9", ""), "ktr": ("saberon", "saberoff", "saberhum5", ""), "vdt": ("vader_saber_on", "saberoff", "saberhumvader", "vaderhup123"),
          **{k: ("inqstr_saber_on", "inqstr_saber_off", "saberhuminqstr", "inqstrhup123") for k in ("giq", "ffb", "svs", "egb")}}


def md_sabers():
    s = ("MD_Hilts.pk3", "sound/weapons/saber/")
    for c in FIGHTERS:
        if "md" not in c or c["code"] not in SABERS: continue
        on, off, hum, swing = SABERS[c["code"]]
        name = swing.rstrip("0123456789") or "saberhup"
        out = lambda k: k in ("on", "off", "hum") or k.startswith("swing")
        a, b = c["md"]
        c["md"] = ({k: v for k, v in a.items() if not out(k)}, dict({k: v for k, v in b.items() if not out(k)}, on=(s, on), off=(s, off), hum=(s, hum),
                   **{"swing%02d" % (i + 1): (s, name + k) for i, k in enumerate(swing[len(name):] or "1234")}))


def with_values(new, work):
    """Runs work() while magnaguard.py has some other values."""
    old = {k: getattr(M, k) for k in new}
    for k, v in new.items(): setattr(M, k, v)
    try: return work()
    finally:
        for k, v in old.items(): setattr(M, k, v)


md_sabers()


def sounds(t, c, say):
    a, b = c["md"]
    lines = with_values(dict(FROM_MD=b, VOICE=next(iter(b.values()))[0], RATE=12000), lambda: M.md_sounds(say))
    M.RATES.update({k: 12000 for k in lines})             # his voice there: whole sentences: at a lower rate, for the room in memory
    if "hum" in lines:                                    # once round is enough: its end goes over into its beginning
        one, f = lines["hum"][:min(len(lines["hum"]) // 14, 24000)], 240      # (two seconds: some there are half a minute long)
        n = (len(one) - f) // 14 * 14
        lines["hum"] = [int(one[k] * k / f + one[n + k] * (1 - k / f)) if k < f else one[k] for k in range(n)]
    for k in a: M.RATES.pop(k, None)                      # (Darth Maul's are all from there: the next one's must not get their rate)
    return dict(wii_sounds(t, a), **lines)


def bodies(r, t, c, donor, move=None):
    """His bones, his model (this game's kind, and a plain one for his picture)."""
    n = c["body"] if c["body"] + ".anm" in t.e else "a001_pcjedi"     # costumes have the bones of the hero
    him = Anim(t.get(n + ".anm"), t.get(n + ".ang"))
    a, g = t.get(c["body"] + ".mdl"), t.get(c["body"] + ".mdg")
    if len(him.bones) != struct.unpack_from(">H", a, 8)[0]: raise ValueError("other bones than expected")
    if c.get("robe"): a, g = own_cloth(*close_robe(a, g, him))
    him.size = c.get("size", 1.0)
    if him.size != 1: a, g = sized(a, g, him.size)
    for i, b in enumerate(him.bones): b["head"] = list(struct.unpack_from(">3f", a, u32(a, 0x5C) + 16 * i)) + list(b["head"][3:])
    like = {}
    for n in ("a001_pcjedi", V.WHO):                      # the turns of the bones stand only in this game's files: these two have the same skeletons
        x, m = Anim(r.get(n + ".anm"), r.get(n + ".ang")), r.get(n + ".mdl")
        like[n] = (x, {b["name"][7:].lower(): m[u32(m, 0x5C) + 64 * i:u32(m, 0x5C) + 64 * i + 48] for i, b in enumerate(x.bones)})
    x, turns = like["a001_pcjedi" if him.bones[0]["name"].lower().startswith("z_a000") else V.WHO]
    if c.get("arms"): a, g = raise_arms(a, g, him, x)
    rot = lambda i: turns.get(him.bones[i]["name"][7:].lower())
    at = {b["name"][7:].lower(): b for b in him.bones}
    hold = c.get("hold") or next(struct.unpack_from(">3f", a, o) for n, o in spots(a).items() if n.lower() in ("r_weapon01", "r_weapon_01", "r_a065_weapon01"))
    if c.get("fist"): hold = tuple(p + q for p, q in zip(at["handr"]["head"], c["fist"]))
    down = 0.0
    if move:
        few = [(move.frames * (2 * k + 1) // 48,) * 2 for k in range(24)]
        down = lower(moved(move, him, few, c["prop"], hold), move, c["prop"])
        hold = sub(hold, (0, 0, down))
        hold = tuple(p + q for p, q in zip(hold, grip(moved(move, him, few, c["prop"], hold), move, c["prop"])))
    extra = [at[on]["head"] for _, on in missing(him)]
    mdl, mdg = convert(a, g, rot, extra)
    return him, named_spots(mdl, donor, (hold[0], hold[1], hold[2] + down)), mdg, convert(a, g, rot, extra, True)[1], (a, g), hold


def drawn(c, t, a, g, flat):
    """The parts of a body with their pictures, for M.portrait."""
    look, had = [], {}
    old = [n for _, n in sorted(lists(a, g))]
    at, seen = 32, []
    for o in sorted({o for o, _ in lists(a, g)}):         # the same order as convert() writes them
        seen.append(at)
        at += 32 + sum(struct.unpack_from(">4I", flat, at + 16))
    for o, n in zip(seen, old):
        kind, pic, _ = next((v for k, v in c["look"].items() if k.lower() == n.lower()))
        if pic not in had: had[pic] = M.picture(filled(t.get(pic + ".tex")) if pic in c.get("solid", ()) + c.get("shown", ()) else t.get(pic + ".tex"))
        look.append((o, had[pic], c.get("light", 1.15), 0.12, 10))
    return look


def pictures(c, t, a, g, flat):
    """His pictures: (small, big)."""
    look = drawn(c, t, a, g, flat)
    s1, y1, s2, y2 = c["face"]
    if "size" in c: s1, y1, s2, y2 = s1 / c["size"], y1 * c["size"], s2 / c["size"], y2 * c["size"]
    key = (1.0, 1.0, 1.05)
    small = M.portrait(flat, look, 256, s1, (0, y1), math.pi + 0.4, key, c["rim"])
    big = M.portrait(flat, look, 256, s2, (0, y2 - 5), math.pi - 0.3, key, c["rim"])
    return (M.tex_ca(M.framed(small, 256, 120, 112, True, 55.0, 6.5, M.WHITE), 120, 112), M.tex_full(M.framed(big, 256, 128, 128, False, 62.0, 1.5, c["back"]), 128, 128, 4))


def sections(g, c, there, worn=()):
    has = lambda **k: {a: [c["heard"] + b] for a, b in k.items() if c["heard"] + b in there}
    his, base = c["his"], c.get("base", c["donor"])
    def pace_of(x):
        pace = {k: ["%d" % v] for k, v in zip(("RunSpeed", "strafeSpeed", "blockingSpeed", "animatedStrafeSpeed", "WalkSpeed"), x.get("pace") or PACE.get(c["code"], ()))}
        return {spelled.get(k.lower(), k): v for k, v in pace.items()}
    spelled = {g.key(i).lower(): g.key(i) for i in g.section(base) if g.key(i)}      # (some sections write them otherwise)
    for name, x in [(his, c)] + [(his + str(k + 2), x) for k, x in enumerate(worn)]:      # each costume with a body of its own is a whole entry: it has its own bones, moves and speed
        g.add_section(name, g.changed(g.section(base), **{"alias": ["a001_PCJedi"], "modelName": [name], "animScriptName": [name], "RightHandWeapon": [c["rod"]], **({"LeftHandWeapon": [c["left"][0]]} if "left" in c else {}), "jediIniName": [his],
                                                     "characterAIIniName": [his], "bIsGoodGuy": [c["good"]], **pace_of(x), **has(FlinchSound="Flinch", GruntSound="Grunt", HeavyGruntSound="HeavyGrunt")}))
    for k in range(2 + len(worn), 6): g.add_section(his + str(k), g.changed([], alias=[his]))
    g.add_section(c["rod"], g.changed(g.section(WEAPON), model=[c["rod"]], lightSaberGlowColor=list(c["glow"]), **(dict(numBlades=["2"]) if c.get("tool") in (maul_saber, savage_saber) or getattr(c.get("tool"), "two", False) else {}), **has(OnSound="SaberOn", OffSound="SaberOff", HumSound="SaberHum")))
    if "left" in c: g.add_section(c["left"][0], g.changed(g.section(WEAPON), model=[c["left"][0]], lightSaberGlowColor=list(c["left"][2]), **has(OnSound="SaberOn", OffSound="SaberOff", HumSound="SaberHum")))


def brought(r, t, say, x):
    """The other game's archive with his body in it, from Movie Duels or The Force Unleashed II; None if it isn't on this PC."""
    if x.get("tfu2"): at, who = tfu2body.with_body(r, t, say, x["tfu2"]), tfu2body.WHO[x["tfu2"]]
    else: at, who = mdbody.with_body(r, t, say, x["mdbody"], **({"skin": x["skin"]} if "skin" in x else {})), mdbody.WHO[x["mdbody"]]
    if at: at.who = who
    return at or None


def costumes(r, t, c, new, say, known):
    """His other clothes, those that can be made. Each is a body with bones and moves of its own, so it can be of another size; weapon, voice, pictures and
    strength are his. c["costumes"]: for each what is different from him. How many there are the game sees by the names of their packs (mag_look in dol2c.py)."""
    done = []
    for k, over in enumerate(c.get("costumes", ())[:4]):
        x, at, more = dict(c, **over), t.t if isinstance(t, mdbody.Also) else t, dict(new)
        x.update(say="%s, costume %d" % (c["say"], k + 2), look=over.get("look", c.get("own_look", c["look"])))
        try:
            if x.get("mdbody") or x.get("tfu2"):
                at = brought(r, at, say, x)
                if at is None: continue
                x.update(body=over.get("body", at.who), look=dict(mdbody.look_of(types.SimpleNamespace(**globals()), at), **x["look"]))
            fighter(r, at, x, more, {}, say, len(done) + 2, known)
        except Exception as e:
            say("%s could not be made (%r)" % (x["say"], e))
            continue
        new.update(more)
        done.append(x)
    return done


def in_menu(r):
    """The MagnaGuard's moves in the character select screen for a saber with two blades: off while they stand there, on when they are chosen, as all others have it.
    (His staff burns all the time.)"""
    acts = {"Intro_SaberOn_03": ("rSaberOn", 2440, 2440), "AttackIdle01": ("rSaberOn", 0xFFFE, 0xFFFFFFFE), "AttackIdle_to_SelectionIdle": ("rSaberOff", 235, 235)}
    return M.write_bbi(M.Bbi(r.get(ANA + "_UI.bbi")), {k: dict(a=a, z=z, acts=[acts.get(k, ("rSaberOff", 0xFFFE, 0xFFFFFFFE))], sounds=[]) for k, (_, a, z) in M.SHOW.items()}, M.HIS + "_UI")


def fighter(r, t, c, new, same, say, wear=1, known=None):
    """wear: which costume; known: from the first one, his sounds and which of them there are."""
    his, donor, base, rod = c["his"], c["donor"], c.get("base", c["donor"]), c["rod"]
    if his[-1].isdigit(): raise ValueError("%s: the films between two rounds take a number at the end for the costume's and look for %s" % (his, his[:-1]))
    as_ = his + (str(wear) if wear > 1 else "")           # the name of this body
    get = lambda n: new[n] if n in new else r.get(n)      # the MagnaGuard's files are made just before
    move = Anim(get(donor + ".anm"), get(donor + ".ang"))
    list_, show = get(donor + ".bbi"), get(donor + "_UI.bbi") if donor != M.HIS else in_menu(r)
    stance = upright if c.get("upright") else lambda b: b
    him, mdl, mdg, flat, raw, hold = bodies(r, t, c, get(donor + ".mdl"), move)
    spans = sorted([(0, 1)] + [(m["a"], m["z"]) for m in M.Bbi(list_).moves])
    tail = him.raw[u32(him.raw, 0x14):]
    slid = []                                             # how far along the hilt he holds it from where the donor does: the same in the menu
    def fist(b, d, s):
        b, a = held(b, d, c["prop"], s, slid[0] if slid else None, c.get("front", -6.0))
        slid.append(a)
        return b
    hands = lambda b, d, s: both_hands(fist(b, d, s), d, c["prop"], s)
    if "left" in c:                                       # a saber in each hand
        few = [(move.frames * (2 * k + 1) // 48,) * 2 for k in range(24)]
        mdl, other = left_spot(mdl, moved(move, him, few, c["prop"], hold), move, get(donor + ".mdl"), hold)
        hands = lambda b, d, s: left_hand(fist(b, d, s), d, s, other)
    anm, ang = M.write_anim(on_floor(hands(stance(moved(move, him, spans, c["prop"], hold)), move, spans), mdl, mdg, spans, c.get("floor", -2.5)), move.frames, tail, len(move.raw) + 100000)
    ui = Anim(get(donor + "_UI.anm"), get(donor + "_UI.ang"))
    seen = sorted([(0, 1)] + [(m["a"], m["z"]) for m in M.Bbi(show).moves])
    uanm, uang = M.write_anim(on_floor(hands(stance(moved(ui, him, seen, c["prop"], hold)), ui, seen), mdl, mdg, seen, c.get("floor", -2.5)), ui.frames, tail, len(ui.raw) + 60000)
    say("%s: moves %d + %d bytes (%s %d + %d), in the menu %d + %d" % (c["say"], len(anm), len(ang), donor, len(move.raw), len(get(donor + ".ang")), len(uanm), len(uang)))
    md = known[0] if known else sounds(t, c, say) if "md" in c else {}
    there = known[1] if known else {k: v for k, v in (events(c) if md else {}).items() if any(w.split(":")[0] in md for w in v[5])}
    metal = any(x.get("metal") for x in (c,) + tuple(c.get("costumes", ())))
    if metal and not known: there.update({c["heard"] + k: v for k, v in METAL.items()})
    def word(m):
        k = c["heard"] + m[2].decode()
        return k.encode() if k in there and (c.get("metal") or m[2].decode() not in METAL) else (c["instead"].encode() if "instead" in c else m[1]) + m[2]
    words = lambda b: re.sub(b"(?<=\0)(%s)([A-Z][A-Za-z]+)(?=\0)" % c["words"].encode(), word, b)
    named = lambda b, n: n.encode().ljust(32, b"\0") + b[32:]
    bbi = named(words(list_), as_)
    if len(bbi) != len(list_) or len(words(show)) != len(show):       # the list finds its names by their places: a longer word would move all behind it, and the game no longer finds his moves
        raise ValueError("%s is not as long as %s" % (c["heard"], c["words"]))
    if "base" in c: bbi = bbi[:bbi.rindex(donor.encode() + b"\0")]  # his list ends with the MagnaGuard's name (own_rig)
    bbi, show = M.own_rig(bbi, as_), named(words(show), as_ + "_UI")
    small, big = pictures(c, t, *raw, flat) if wear == 1 else (new["ui_player_%s_CA.tex" % his[:3]], new["UI_%s.tex" % his])      # one picture for all he wears, as this game has it
    old, own_name = b"ui_ana_anakin\0", b"UI_%s\0" % his.encode()
    sign = r.get("UI_ANA_Anakin.min")[4:].replace(old + bytes(len(own_name) - len(old)), own_name)
    sign = struct.pack("<I", zlib.crc32(sign)) + sign
    skin = dressed(r, t, c["look"], c.get("solid", ()))
    own_tool = c["tool"](r, say) if "tool" in c else None
    if own_tool:
        hm, hg = own_tool[:2]
        skin = [p for p in skin if not p[0].lower().startswith(c["hilt"][6:-5].lower())] + own_tool[2]
    else:
        hm, hg = convert(t.get(c["hilt"] + ".mdl"), t.get(c["hilt"] + ".mdg"))
        hm = hm.replace(b"P_LSBlade\0", b"LS_Blade\0\0")     # one hilt calls its blade by the picture's name
    if not own_tool and hm.count(b"LS_Blade\0") != 1: raise ValueError("another hilt than expected")
    tool = [(rod + ".mdl", hm.replace(b"LS_Blade\0", b"LSBlade\0\0")), (rod + ".mdg", hg)]
    if "left" in c:
        more = c["left"][1](r, say)
        if not more: raise ValueError("no saber for his left hand")
        tool += [(c["left"][0] + ".mdl", more[0]), (c["left"][0] + ".mdg", more[1])]
        skin += [p for p in more[2] if p[0] not in dict(skin)]
    own = [(as_ + ".mdl", mdl), (as_ + ".mdg", mdg), (as_ + ".anm", anm), (as_ + ".ang", ang), (as_ + ".bbi", bbi), (his + ".ini.bni", get(donor + ".ini.bni")),
           (his + ".cai.bni", get(donor + ".cai.bni")), ("UI_%s.min" % his, sign), ("UI_%s.tex" % his, big)]
    foot = [(n, r.get(n)) for n in (base[:3] + "_FootPrint.min", base[:3] + "_FootPrint.tex")]
    fight = M.new_pack(r.get(base + ".BPK"), own + skin + tool + foot)
    flag = lambda n: ("+" if n.endswith(".min") else "#" if n.endswith((".tex", ".bni", rod + ".mdg", c["left"][0] + ".mdg" if "left" in c else rod + ".mdg")) else "") + n + "\r\n"
    lines = "".join(flag(n) for n, _ in own + skin + tool + foot).encode()
    new.update(own + [p for p in skin if p[0].lower() not in r.e] + tool)
    for n in (his, his + "2") if wear == 1 else (as_,): new.update({n + ".BPK": fight, n + ".pkg": lines})      # (he against himself: the second one gets a 2)
    new.update({"ui_player_%s_CA.tex" % his[:3]: small})
    ends = ((1, "_UI"), (2, "_UI2"))
    of = lambda end: [(as_ + end + ".mdl", mdl), (as_ + end + ".mdg", mdg), (as_ + end + ".anm", uanm), (as_ + end + ".ang", uang)]
    both = M.new_pack(r.get("playerselect_%s_1.BPK" % base[:3]), of("_UI") + of("_UI2") + [(as_ + "_UI.bbi", show)] + skin + tool)   # one pack for both players
    for k, end in ends:
        me = of(end) + [(as_ + "_UI.bbi", show)]
        new.update(me)
        pack = "playerselect_%s_%s" % (his[:3], k if wear == 1 else "abcdefgh"[2 * wear - 5 + k])      # costume 2: a for the first player, b for the second; 3: c and d ...
        new[pack + ".BPK"] = both
        new[pack + ".pkg"] = "".join("+%s\r\n" % n for n, _ in me + skin + tool).encode()
    if wear > 1:
        say("%s: pack %d bytes, in the menu %d" % (c["say"], len(fight), len(both)))
        return
    worn = costumes(r, t, c, new, say, (md, there))
    banks = ("", "2", "3", "4", "5")[:max(2, 1 + len(worn))]
    new["global.model.bni"] = M.grown(new["global.model.bni"], lambda g: sections(g, c, there, worn))
    new["playerselect.ui.bni"] = with_values(dict(CODE=c["code"], PLACE=c["place"]), lambda: M.grown(new["playerselect.ui.bni"], lambda g: M.new_select(g, his[:3], c["like"])))
    if not md:
        same.update({"sfx_%s%s.gsb" % (his, k): "sfx_%s.gsb" % base for k in banks})
        return
    own_sound = "cwfx_%s_" % his[:3]
    keep = [v for k, v in M.sounds_in(r.get("sfx_%s.gsb" % base)).items() if not k.startswith(c["own"]) and not k.endswith("_wii")]
    bank = with_values(dict(OWN=own_sound, FROM_GAME=STEPS if metal else {}), lambda: M.new_bank(r, md, dict(enumerate(keep))))
    def put(g):
        add = g.add_section
        g.add_section = lambda name, what: add(his[4:] + "PC", what)
        try: M.new_sounds(md, {})(g)
        finally: del g.add_section
    new.update({"sfx_%s%s.gsb" % (his, k): bank for k in banks})
    new.update({"global.sound.bni": with_values(dict(OWN=own_sound, EVENTS=there, INSTEAD={}), lambda: M.grown(new["global.sound.bni"], put))})
    say("%s: %d sounds, bank %d bytes, pack %d bytes" % (c["say"], len(md), len(bank), len(fight)))


HEARD = {"flinch01": "vader_flinch1", "flinch02": "vader_flinch2", "flinch03": "vader_flinch3", "grunt01": "vader_grunt1", "grunt02": "vader_grunt2", "heavy01": "vader_grunt1",
         "death01": "vader_death", "swing01": BLADE[0], "swing02": BLADE[1], "swing03": BLADE[2], "swing04": BLADE[3], "spin": BLADE[2], "on": "saber_on03", "off": "saber_off01",
         "hum": "saber_lp", "breath": "vader_breath"}
VADER = {"A002_Darthvader_Body": (cloth_of, "A002_DarthVader", "A002_DarthVader_N"), "A002_Cloth": (cloth_of, "A002_DarthVader", "A002_DarthVader_N"),
         "A002_Head": (shine_of, "A002_DarthVader", "A002_DarthVader_N"), "A002_Darthvader_Metal": (shine_of, "A002_DarthVader", "A002_DarthVader_N"),
         "A002_eyes": (shine_of, "A002_DarthVader", "A002_DarthVader_N"), "A002_Darthvader_Leather": (body_of, "A002_Darthvader_Leather", "A002_Darthvader_Leather_N"),
         "A002_ControlPanel": (body_of, "A002_DarthVader", "A002_DarthVader_N"), "A002_zChain": (cloth_of, "A002_DarthVader", "A002_DarthVader_N"),
         "VaderSaber_Main": (metal_of, "P_VaderSaber", ""), "VaderSaberCull": (metal_of, "P_VaderSaber", "")}


def real(r, t, say=print):
    """Darth Vader's own body with the fine relief, and his own surfaces; None if this copy has them not."""
    try:
        a, g = t.get(V.WHO + ".mdl"), t.get(V.WHO + ".mdg")
        him, m = Anim(r.get(V.WHO + ".anm"), r.get(V.WHO + ".ang")), r.get(V.WHO + ".mdl")
        rot = lambda i: m[u32(m, 0x5C) + 64 * i:u32(m, 0x5C) + 64 * i + 48]
        mdl, mdg = convert(a, g, rot)
        if len(mdl) != len(m) or len(him.bones) != struct.unpack_from(">H", a, 8)[0]: raise ValueError("another body than expected")
        flat, slid = convert(a, g, rot, (), True)[1], []
        def arms(b, d, prop, spans):
            b, along = held(b, d, prop, spans, *slid[:1])
            slid.append(along)
            return on_floor(both_hands(b, d, prop, spans), mdl, mdg, spans)
        return dict(arms=arms, mdl=mdl, mdg=mdg, flat=flat, look=drawn(dict(look=VADER, light=1.3), t, a, g, flat), skin=dressed(r, t, VADER),
                    md=wii_sounds(t, HEARD), like=("GEG",), place=("291.0", "140.0", "0.0"))
    except Exception as e:
        say("Darth Vader keeps his plain surfaces (%r)" % e)
        return None


def turner(new):
    """The button that turns the page: two arrows, drawn here. The game (rt_roster in dol2c.py) then shows the ten, those of The Force Unleashed, of The Clone Wars, of Knights of the Old Republic, of Rebels or of The Force Unleashed II."""
    def arrow(x, y, way):                                 # is a point on an arrow to the right (1) or to the left (-1)?
        x *= way
        return abs(y) < 9 and -62 < x < 30 or 26 < x < 66 and abs(y) < (66 - x) * 0.75
    shot = [(36, 44, 70) if arrow(x - 128, y - 100, 1) or arrow(x - 128, y - 156, -1) else None for y in range(256) for x in range(256)]
    new["ui_player_PAG_CA.tex"] = M.tex_ca(M.framed(shot, 256, 120, 112, True, 55.0, 6.5, M.WHITE), 120, 112)
    new["playerselect.ui.bni"] = with_values(dict(CODE="pag", PLACE=("448.0", "187.0", "0.0")), lambda: M.grown(new["playerselect.ui.bni"], lambda g: M.new_select(g, "PAG")))


PACK = dict({k: "tcw" for k in ("tcm", "svo", "viz", "bof", "aay", "sht", "adi", "lum")}, **{k: "kotor" for k in ("rvn", "rvl", "mlk", "nhl", "sio", "kra", "bst")}, **{k: "rebels" for k in ("knj", "ezr", "ahr", "mlr", "giq", "ffb", "svs", "egb")}, **{k: "tfu2" for k in ("skl", "skd", "ktr", "vdt")})      # all others: "tfu"


def wanted():
    """Those whose download is there."""
    return [c for c in FIGHTERS if PACK.get(c["code"], "tfu") in M.packs()]


def add(r, t, new, same, say=print):
    """All of them; one that can't be made is left out, the others stay."""
    done = 0
    for c in wanted():
        more, also, at = dict(new), dict(same), t
        try:
            if c.get("mdbody") or c.get("tfu2"):          # his body is not on the disc
                at = brought(r, t, say, c)
                if at is None: continue
                c = dict(c, body=at.who, own_look=c["look"], look=dict(mdbody.look_of(types.SimpleNamespace(**globals()), at), **c["look"]))
            fighter(r, at, c, more, also, say)
        except Exception as e:
            say("%s could not be made (%r). The game runs without." % (c["say"], e))
            continue
        new.clear(); new.update(more)
        same.clear(); same.update(also)
        done += 1
    if done: turner(new)
    return done
