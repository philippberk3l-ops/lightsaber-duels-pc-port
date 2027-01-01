"""Test: the MagnaGuard as a fighter of his own, with his own place in the character select screen.

Reads your own disc (files/data_wi.rkv) and writes native_magnaguard.bin beside the game: new files for the game's big archive,
and a new table of contents that names them. The game sees them while it reads; nothing on the disc is changed, and nothing
from the game is part of this file.

What is his own: the body, the staff, every move that MOVES below names, his pictures (drawn here from his own model), his
pack, his weapon and his entry in the game's lists. What is borrowed: all other moves are Anakin's, bone by bone (both
skeletons use the same bone names and the same T-pose, so the turns fit as they are), and so is his strength.
His sounds: droid steps from the game itself; voice and staff from the mod Movie Duels, if it is on this PC (only read, never copied here).
"""
import array
import importlib.util
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib

ANA, MAG, WEAPON, STAFFW = "ANA_Anakin", "MAG_MagnaGuard", "W001_AnakinSaber", "W022_MagnaGuardStaff"
HIS = "MGP_MagnaGuard"                                    # the fighter's files. MAG_... are the game's own: droids standing in an arena and in film scenes use them
ONE = 16383.0


def u32(b, o): return struct.unpack_from(">I", b, o)[0]
def text(b, o): return b[o:b.index(b"\0", o)].decode("latin1")
def pad(b, n): return b + b"\0" * (-len(b) % n)


def u32le(b, o): return struct.unpack_from("<I", b, o)[0]


class Rkv:
    """The big archive: names, places and sizes (little end first)."""
    def __init__(self, path):
        self.f = open(path, "rb")
        h = self.f.read(28)
        n, nl = struct.unpack_from("<II", h, 4)
        meta = struct.unpack_from("<I", h, 0x14)[0]
        self.f.seek(meta)
        d = self.f.read(n * 20 + nl)
        self.e, self.table = {}, (meta, n, d)
        for i in range(n):
            nm, _, size, off, crc = struct.unpack_from("<5I", d, i * 20)
            q = n * 20 + nm
            self.e[d[q:d.index(b"\0", q)].decode("latin1").lower()] = (off, size, crc)

    def get(self, name):
        off, size, _ = self.e[name.lower()]
        self.f.seek(off)
        return self.f.read(size)


# ---------------------------------------------------------------- moves: .anm (keys) and .ang (table of turns and places)

class Anim:
    """Bones with keys (frame, place or None, turn) - places as the game's 8 bytes, turns as 4 numbers."""
    def __init__(self, anm, ang):
        self.raw, self.frames, self.bones = anm, struct.unpack_from(">H", anm, 6)[0], []
        cell = lambda i: ang[16 + 8 * i:24 + 8 * i]
        for i in range(anm[4]):
            o = 0x20 + 32 * i
            *head, nm, count, parent, flag, at, kind = struct.unpack_from(">fffIIHBBII", anm, o)
            keys = []
            for k in range(count):
                if kind == 512:
                    f, x, y, z = struct.unpack_from(">Hhhh", anm, at + 8 * k)
                    keys.append((f, None, (x, y, z, round(math.sqrt(max(0.0, ONE * ONE - x * x - y * y - z * z)))), None))
                elif kind == 256:
                    f, q = struct.unpack_from(">HH", anm, at + 4 * k)
                    keys.append((f, None, struct.unpack(">4h", cell(q)), None))
                elif kind == 0:
                    f, p, q, s = struct.unpack_from(">4H", anm, at + 8 * k)
                    keys.append((f, cell(p), struct.unpack(">4h", cell(q)), cell(s)))
                else:
                    raise ValueError("unknown kind of keys %d" % kind)
            self.bones.append(dict(name=text(anm, nm), head=head, parent=parent, flag=flag, kind=kind, keys=keys))
        self.by = {b["name"]: b for b in self.bones}

    def at(self, bone, frame):
        k = self.by[bone]["keys"]
        return max((x for x in k if x[0] <= frame), key=lambda x: x[0])


NOTHING, SCALE1 = bytes(8), bytes.fromhex("0000000000003def")


def write_anim(bones, frames, name_tail, room):
    cells, table = {NOTHING: 0}, [NOTHING]
    def cell(b):
        if b not in cells:
            cells[b] = len(table)
            table.append(b)
        return cells[b]
    still = struct.pack(">4h", 0, 0, 0, 16383)
    cell(still); cell(SCALE1)
    # the turns 0 and 2 are fixed places in the game's own tables: nothing, no turn, size 1
    kinds = {512: [], 256: [], 0: []}
    data, heads, at = b"", [], 0x20 + 32 * len(bones)
    parts = []
    over = sum(8 * len(b["keys"]) for b in bones) + at + 8192 - room    # turns in the table take half the place in the .anm
    for b in bones:
        keys = b["keys"]
        kind = 0 if any(k[1] is not None for k in keys) else 256 if len({k[2] for k in keys}) * 3 < len(keys) * 1 else 512
        if kind == 512 and over > 0 and len(keys) > 200:
            kind = 256
        if kind == 256:
            over -= 4 * len(keys)
        out = bytearray()
        for f, p, q, s in keys:
            if kind == 0:
                out += struct.pack(">4H", f, cell(p or NOTHING), cell(struct.pack(">4h", *q)), cell(s or SCALE1))
            elif kind == 256:
                out += struct.pack(">HH", f, cell(struct.pack(">4h", *q)))
            else:
                x, y, z, w = q
                out += struct.pack(">Hhhh", f, *((-x, -y, -z) if w < 0 else (x, y, z)))
        parts.append(bytes(out))
        heads.append((kind, at, len(keys)))
        at += len(out)
    if len(table) > 65535:
        raise ValueError("too many turns: %d" % len(table))
    names, name_at = bytearray(), at
    body = bytearray()
    for b, (kind, a, n) in zip(bones, heads):
        body += struct.pack(">fffIIHBBII", *b["head"], name_at + len(names), n, b["parent"], b["flag"], a, kind)
        names += b["name"].encode() + b"\0"
    names += b"\0" * (-(name_at + len(names)) % 4)
    tail = name_at + len(names)
    head = b"3MNA" + bytes([len(bones), 1]) + struct.pack(">H", frames) + bytes(12) + struct.pack(">I", tail) + bytes(8)
    anm = head[:0x20] + bytes(body) + b"".join(parts) + bytes(names) + name_tail
    return anm, b"ANG3" + bytes(12) + b"".join(table)


GRIP = ["z_A000_R_%s%02d" % (f, i) for f in ("Index", "Middle", "Ring", "Pinky", "Thumb", "SecondThumb") for i in (1, 2, 3)]
IDLE = 240                                                # a frame of his AttackIdle: how he holds the staff


def needed(keys, spans):
    """Only the keys that some move really uses: those in its frames, and the one before and after."""
    keep, k = set(), 0
    f = [x[0] for x in keys]
    for a, z in spans:                                    # (in order)
        while k + 1 < len(f) and f[k + 1] <= a: k += 1
        i = k
        while i < len(f):
            keep.add(i)
            if f[i] >= z: break
            i += 1
    return [x for i, x in enumerate(keys) if i in keep or i == 0 or i == len(keys) - 1]


def merge(ana, mag, spans):
    """His skeleton, Anakin's frames first (same numbers as before, only those in `spans`), then his own."""
    off, bones = ana.frames, []
    for m in mag.bones:
        nm, a = m["name"], ana.by.get(m["name"])
        hold = mag.at(nm, IDLE)
        if nm in GRIP or a is None:
            first = m["keys"][0]
            keys = [first, (1,) + first[1:], (2,) + hold[1:], (off - 1,) + hold[1:]]
        elif nm == "z_A000_R_Prop1":                       # the staff: turned like Anakin's sword, held where his own hand is
            keys = [k if k[0] < 2 else (k[0], hold[1], k[2], k[3]) for k in a["keys"]]
        else:
            keys = list(a["keys"])
        if a is not None and nm not in GRIP:
            keys = needed(keys, spans)
        own = [(k[0] + off,) + k[1:] for k in m["keys"]]
        if any(k[1] is not None for k in keys + own):
            keys = [(f, p or NOTHING, q, s or SCALE1) for f, p, q, s in keys + own]
        else:
            keys = keys + own
        bones.append(dict(name=nm, head=m["head"], parent=m["parent"], flag=m["flag"], keys=keys))
    return bones, off + mag.frames, off


# ---------------------------------------------------------------- .bbi: which frames a move has, and what happens in them

class Bbi:
    def __init__(self, b):
        self.b, self.moves = b, []
        for i in range(struct.unpack_from(">H", b, 0x40)[0]):
            v = struct.unpack_from(">IHHHHHHIHHIIIIII", b, 0x48 + 48 * i)
            ev = lambda at, n: [(text(b, u32(b, at + 16 * k)),) + struct.unpack_from(">HHIHH", b, at + 16 * k + 4) for k in range(n)]
            self.moves.append(dict(i=i, name=text(b, v[0]), len=v[1], loop=v[3], a=v[4], z=v[5], acts=ev(v[7], v[6]), sounds=ev(v[10], v[8])))
        self.by = {m["name"]: m for m in self.moves}


def write_bbi(ana, change, name):
    """Anakin's list, exactly as long as before, with the moves in `change` pointing somewhere else."""
    b, words = bytearray(ana.b), {}
    b[:32] = name.encode().ljust(32, b"\0")
    at = first = 0x48 + 48 * len(ana.moves)
    rows, end = [], max(struct.unpack_from(">I", ana.b, 0x48 + 48 * m["i"] + 32)[0] for m in ana.moves)
    for m in ana.moves:
        v = struct.unpack_from(">IHHHHHHIHHIIIIII", ana.b, 0x48 + 48 * m["i"])
        acts, sounds = ana.b[v[7]:v[7] + 16 * v[6]], ana.b[v[10]:v[10] + 16 * v[8]]
        for o in list(range(v[7], v[7] + 16 * v[6], 16)) + list(range(v[10], v[10] + 16 * v[8], 16)):
            words[text(ana.b, u32(ana.b, o))] = u32(ana.b, o)
        rows.append((m, acts, sounds))
    out = bytearray()
    for m, acts, sounds in rows:
        c, a, z = change.get(m["name"]), m["a"], m["z"]
        if c:
            a, z = c["a"], c["z"]
            acts = b"".join(struct.pack(">IIII", words[k], x, 0xFFFFFFFF, y) for k, x, y in c["acts"])
            sounds = b"".join(struct.pack(">IIII", words[k], 0x10000 | x, 0xFFFFFFFF, x) for k, x in c["sounds"])
        p, q, e = at, at + len(acts), at + len(acts) + len(sounds)
        struct.pack_into(">HHHHHHIHHIIIIII", b, 0x48 + 48 * m["i"] + 4, z - a, 0, m["loop"], a, z, len(acts) // 16, p, len(sounds) // 16, 0, q, 0, e, 0, p, 0)
        out += acts + sounds
        at = e
    if at > end:
        raise ValueError("too many events: %d bytes over" % (at - end))
    b[first:at] = out
    return bytes(b)


# Anakin's move: (his move, first frame, last frame, [windows in which the staff hits]); frames as in his own list.
SWING, SPIN = "AnakinSaberStrikeHoz", "AnakinSaberStrikeVert"
MOVES = {
    "AttackIdle01": ("AttackIdle", 230, 269, []),
    "BlockHoz1": ("BlockHoz1", 1040, 1063, []),
    "BlockVert1": ("BlockVert1", 1090, 1113, []),
    "Combo_B": ("Attack_String02", 430, 478, [(440, 446), (456, 462), (466, 472)]),
    "Combo_B_Return": ("Attack_String02", 478, 492, []),
    "Combo_F": ("Attack_String03", 530, 590, [(533, 538), (551, 557), (566, 570), (581, 586)]),
    "Combo_F_Return": ("Attack_String03", 590, 612, []),
    "Combo_D": ("Attack_String05", 750, 832, [(752, 757), (766, 771), (784, 790), (796, 800), (817, 821), (825, 830)]),
    "Combo_D_Return": ("Attack_String05", 832, 860, []),
    "StrafeBack": ("StrafeBack", 1980, 2010, []), "StrafeForward": ("StrafeForward", 2030, 2060, []),
    "StrafeLeft": ("StrafeLeft", 2080, 2104, []), "StrafeRight": ("StrafeRight", 2130, 2154, []),
    "FlinchBackSmall": ("FlinchBackSmall", 1590, 1605, []), "FlinchBackLarge": ("FlinchBackLarge", 1550, 1570, []),
    "FlinchForwardLarge": ("FlinchForwardLarge", 2722, 2740, []),
    "AttackIdle_Turn_Left": ("TurnLeft", 2310, 2341, []), "AttackIdle_Turn_Right": ("TurnRight", 2370, 2401, []),
    "Win_Taunt": ("Victory_Pose", 2430, 2525, []),
    "DodgeLeft": ("DodgeLeft", 1390, 1420, []), "DodgeRight": ("DodgeRight", 1440, 1470, []),
    "DodgeBackwards": ("DodgeBack", 1340, 1367, []),
    "Death": ("Death01", 1490, 1516, []), "DeathIdle": ("Death01", 1515, 1516, []),
}
ALSO = {"DodgeLeft": [("DodgeDustKickup", 1392)], "DodgeRight": [("DodgeDustKickup", 1442)], "DodgeBackwards": [("DodgeDustKickup", 1342)],
        "Death": [("SlamDustKickup", 1501), ("rSaberOff", 1510)]}
HEAR = {"MGStaffSpin": SPIN, "MGStaffMelee": SWING, "MGStepLeft": "AnakinStepLeft", "MGStepRight": "AnakinStepRight", "MGLand": "AnakinLand", "MGFall": "AnakinFall"}


def changes(ana, mag, off):
    out = {}
    for name, (his, a, z, hits) in MOVES.items():
        if name not in ana.by or his not in mag.by:
            raise ValueError("no such move: %s = %s" % (name, his))
        acts = [("rSaberAttack", x + off, y + off) for x, y in hits]
        if name in ("AttackIdle01", "DeathIdle"):
            acts = [("rSaberOn" if name == "AttackIdle01" else "rSaberOff", 0xFFFE, 0xFFFFFFFE)]
        acts += [(k, x + off, x + off) for k, x in ALSO.get(name, [])]
        sounds = sorted((HEAR[e[0]], e[2] + off) for e in mag.by[his]["sounds"] if e[0] in HEAR and a <= e[2] <= z)
        if name == "Death":
            sounds = [("AnakinDeath", a + 1 + off)] + sounds
        out[name] = dict(a=a + off, z=z + off, acts=acts, sounds=sounds)
    return out


# ---------------------------------------------------------------- the body: a place for the weapon

def body(mdl, prop):
    """r_Melee01 becomes r_Weapon01, in his fist: that is where the game hangs a fighter's weapon."""
    b = bytearray(pad(mdl, 4))
    n, table = struct.unpack_from(">H", b, 0x0A)[0], u32(b, 0x58)
    for k in range(n):
        o = u32(b, table + 4 * k)
        if text(b, u32(b, o + 16)) == "r_Melee01":
            struct.pack_into(">4f", b, o, *prop, 2.46)
            b[o + 20] = 76                                # z_A000_R_Prop1
            struct.pack_into(">I", b, o + 16, len(b))
            b.extend(b"r_Weapon01\0\0")
            return bytes(b)
    raise ValueError("no r_Melee01")


# ---------------------------------------------------------------- the weapon: lightning on both ends of the staff

STAFF = 0                                                 # the staff is the first part of his body
ENDS = [(-80.0, -56.0), (62.0, 87.0)]                     # along the staff, from his fist: where the lightning burns
PURPLE = [(190, 70, 255, 255), (130, 40, 255, 255), (225, 150, 255, 255)]


def part(g, o):
    """One part of a .mdg: its header and the four blocks (drawing list, colours, places, texture places)."""
    h, at, out = struct.unpack_from(">HHHHHHI4I", g, o), o + 32, []
    for n in h[7:]:
        out.append(g[at:at + n])
        at += n
    return h, out


def staff_line(mdl, mdg, hand):
    """Two points on the middle of the staff, seen from his fist: it does not lie quite straight in his hand."""
    n = struct.unpack_from(">H", mdl, 6)[0]
    tab = u32(mdl, 0x68)
    o = next(u32(mdl, tab + 4 * i) for i in range(STAFF, 99, 1) if u32(mdl, tab + 4 * i))
    po = part(mdg, o)[1][2]
    pts = [p for p in (struct.unpack_from(">3f", po, 12 * k) for k in range(len(po) // 12)) if p != (0.0, 0.0, 0.0)]
    pts = [tuple(a - b for a, b in zip(p, hand)) for p in pts]
    mid = lambda q: tuple(sum(p[i] for p in q) / len(q) for i in range(3))
    zs = sorted(p[2] for p in pts)
    low, high = [p for p in pts if p[2] < zs[0] + 25], [p for p in pts if p[2] > zs[-1] - 25]
    a, b = mid(low), mid(high)
    return lambda z: tuple(a[i] + (b[i] - a[i]) * (z - a[2]) / (b[2] - a[2]) for i in range(3))


def lightning(line):
    """Strips along each end and rings around it, drawn from both sides. The picture has four bolts, one below the other, running
    from left to right without a seam, and the game keeps it moving to the side: so it crackles along the strips and around the rings."""
    strips = []                                           # each: [(place, colour, (u, v))...]
    for e, (z0, z1) in enumerate(ENDS):
        for k in range(8):
            w, r = math.pi * k / 8 + 0.3 * e, (13.0, 19.0)[k % 2]
            c, s = r * math.cos(w), r * math.sin(w)
            st = []
            for i in range(5):
                t = i / 4
                x, y, z = line(z0 - 9 + (z1 - z0 + 18) * t)
                u = 0.3 * k + 0.45 * t
                st += [((x - c, y - s, z), k % 3, (u, k % 4 / 4)), ((x + c, y + s, z), k % 3, (u, k % 4 / 4 + 0.25))]
            strips.append(st)
        for turn, r, col in ((1, 7.0, 2), (-1, 11.0, 0)):
            st = []
            for i in range(13):
                w = 2 * math.pi * i / 12
                for t, z in ((0.0, z0 - 2), (1.0, z1 + 2)):
                    x, y, z = line(z)
                    st.append(((x + r * math.cos(w), y + r * math.sin(w), z), col, (turn * i / 12 + 0.4 * e + 1, t)))
            strips.append(st)
    return strips


def write_part(strips, colours, mat):
    place, uv, dl = [], [], bytearray()
    for st in strips:
        for back in (0, 1):
            q = st if not back else [st[i ^ 1] for i in range(len(st))]
            dl += struct.pack(">BH", 0x98, len(q))
            for p, c, t in q:
                if p not in place: place.append(p)
                if t not in uv: uv.append(t)
                dl += struct.pack(">HbbbHH", place.index(p), 0, 0, 64, c, uv.index(t))
    n = sum(len(x) for x in strips) * 2
    full = lambda b: b + bytes(-len(b) % 32)
    blocks = [full(bytes(dl) + b"\0"), full(b"".join(bytes(c) for c in colours)), full(b"".join(struct.pack(">3f", *p) for p in place)),
              full(b"".join(struct.pack(">2h", *(round(4096 * x) for x in t)) for t in uv))]
    return struct.pack(">HHHHHHI4I", n, len(place), 2, len(strips) * 2, 0xFFFF, mat, 0, *map(len, blocks)) + b"".join(blocks), place


def weapon(mdl, mdg, line, material="FX_LightningAnim0"):
    """A new weapon in Anakin's file: no hilt, but the lightning, and two blades (the game draws those itself, from Base to Tip),
    one on each end of the staff. The game hides the part M_Blade0x and takes the first part if there is none with that name: so
    an empty one comes first, else the lightning would be hidden. The file keeps its length."""
    names, start = bytearray(b"\0"), 0x1B0
    def name(t):
        names.extend(t.encode() + b"\0")
        return start + len(names) - len(t) - 1
    d, place = write_part(lightning(line), PURPLE, 1)
    subs, n = u32(mdl, 0x50), struct.unpack_from(">H", mdl, 4)[0]
    if (subs, n, len(mdl)) != (0x70, 2, 576):
        raise ValueError("another weapon than expected")
    part = {text(mdl, u32(mdl, subs + 64 * i + 0x30)): mdl[subs + 64 * i:subs + 64 * i + 64] for i in range(n)}
    m = bytearray(mdl[:0x70]) + bytes(len(mdl) - 0x70)
    struct.pack_into(">6H", m, 4, 2, 1, 0, 4, 1, 2)       # parts, materials, bones, places, lists, ...
    struct.pack_into(">6I", m, 0x50, 0x70, 0xF0, 0x100, 0, 0x190, 0)
    struct.pack_into(">I", m, 0x68, 0x1A0)
    lo, hi = [min(p[i] for p in place) for i in range(3)], [max(p[i] for p in place) for i in range(3)]
    for o, old, nm in ((0x70, "M_Blade", "M_Blade01"), (0xB0, "M_Hilt", "M_Hilt")):
        m[o:o + 64] = part[old]
        struct.pack_into(">II", m, o + 0x30, name(nm), start)
    for o in (0x30, 0x70, 0xB0):                          # how big it is, else it vanishes at the edge of the picture
        struct.pack_into(">7f", m, o, *lo, max(map(abs, lo + hi)) + 10, *(b - a for a, b in zip(lo, hi)))
    struct.pack_into(">I", m, 0xF0, name(material))
    (a0, a1), (b0, b1) = ENDS
    for k, (nm, z) in enumerate((("R_TrailTip01", a0), ("R_TrailBase01", a1), ("R_TrailTip02", b1), ("R_TrailBase02", b0))):
        o = 0x110 + 32 * k
        struct.pack_into(">I", m, 0x100 + 4 * k, o)
        struct.pack_into(">4fIHHIHH", m, o, *line(z), 5.0, name(nm), 0xFFFF, 3, 0, 0xFFFF, 0)
    struct.pack_into(">4I", m, 0x190, 0x30000, 0x110, 4, 0)
    struct.pack_into(">2I", m, 0x1A0, 0, 0x20)            # where each part lies in the other file: none, the lightning
    if len(names) > len(m) - start:
        raise ValueError("no room for the names")
    m[start:start + len(names)] = names
    return bytes(m), pad(mdg[:0x20] + d, 32)


# ---------------------------------------------------------------- what the game knows about the weapon (global.model.bni)

class Bni:
    """A tree of settings: 16 bytes for each (how many values, child, its name, its first value), then the values, then the words."""
    def __init__(self, b):
        self.b, self.n = b, u32(b, 0x24)
        self.values, self.words = u32(b, 0x30) + 0x44, u32(b, 0x2C) + 0x44

    def word(self, i): return text(self.b, self.words + 4 * i)
    def node(self, i): return struct.unpack_from(">4H", self.b, 0x44 + 16 * i)
    def value(self, i): return struct.unpack_from(">H", self.b, self.values + 2 * i)[0]


def grown(b, more):
    """The same file with new settings behind the old ones. Nothing moves: the game finds sections by a sorted list of names.
    `more` gets a Grow and does the changes."""
    g = Grow(b)
    more(g)
    return g.bytes()


class Grow(Bni):
    def __init__(self, b):
        super().__init__(b)
        self.nodes = [b[0x44 + 16 * i:0x54 + 16 * i] for i in range(self.n)]
        t1, n1, t2, n2 = struct.unpack_from(">4I", b, 0x34)
        self.vals = list(struct.unpack_from(">%dH" % ((self.words - self.values) // 2), b, self.values))
        self.text = bytearray(b[self.words:t1 + 0x44 if n1 or n2 else len(b)])
        self.hash = struct.unpack_from(">%dH" % n1, b, t1 + 0x44)
        self.sort = list(struct.unpack_from(">%dH" % n2, b, t2 + 0x44))
        self.new, self.top = {}, []

    def add_word(self, w):
        if w not in self.new:
            self.text += b"\0" * (-len(self.text) % 4)
            self.new[w] = len(self.text) // 4
            self.text += w.encode() + b"\0"
        return self.new[w]

    def child(self, i): return struct.unpack_from(">H", self.nodes[i], 8)[0]
    def key(self, i): return self.word(self.node(i)[2]) if self.node(i)[2] != 0xFFFF and self.node(i)[0] != 0xFFFF else None
    def all(self, i): return [self.word(self.value(self.node(i)[3] + k)) for k in range(self.node(i)[0])]

    def section(self, name):
        """The settings in [name]: their numbers."""
        i = next(i for i in range(self.n) if self.node(i)[1] != 0xFFFF and self.node(i)[2] == 0xFFFF and self.node(i)[0] == 0 and self.word(self.node(i)[1]) == name)
        return self.run(i + 1)

    def run(self, i):
        """The settings from i on, until something else begins."""
        out = []
        while self.node(i)[0] != 0xFFFF and self.node(i)[1] == 0xFFFF:
            out.append(i)
            i += 1
        return out

    def setting(self, name, values, child=0xFFFF):
        at = len(self.vals)
        self.vals += [self.add_word(v) for v in values]
        return struct.pack(">6H", len(values), 0xFFFF, self.add_word(name), at, child, 0xFFFF) + bytes(4)

    def put(self, nodes):
        """A new list of settings behind all others: where it begins."""
        at = len(self.nodes)
        self.nodes += nodes + [struct.pack(">H", 0xFFFF) + bytes(14)]
        return at

    def changed(self, i, **new):
        """The settings with the numbers i, some with new values, None = without it."""
        out, new = [], dict(new)
        for k in i:
            if self.key(k) in new:
                v = new.pop(self.key(k))
                if v is not None:
                    out.append(self.setting(self.key(k), v))
            else:
                out.append(self.nodes[k])
        return out + [self.setting(k, v) for k, v in new.items() if v is not None]

    def add_section(self, name, nodes):
        self.top.append((name, self.put([struct.pack(">6H", 0, self.add_word(name), 0xFFFF, 0, 0xFFFF, 0xFFFF) + bytes(4)] + nodes)))

    def bytes(self):
        if self.top and not self.sort:
            raise ValueError("a file without a list of its sections")
        named = {i: self.word(self.node(i)[1]).lower() for i in self.sort}
        for name, i in self.top:
            named[i] = name.lower()
        order = sorted(named, key=lambda i: named[i])
        if [i for i in order if i in set(self.sort)] != self.sort:
            order = list(self.sort)                       # their order is another one: put each new one where it belongs
            for name, i in self.top:
                k = next((k for k, j in enumerate(order) if named[j] > name.lower()), len(order))
                order.insert(k, i)
        if max(len(self.nodes), len(self.vals)) > 65535:
            raise ValueError("too many settings")
        nodes, vals = b"".join(self.nodes), struct.pack(">%dH" % len(self.vals), *self.vals)
        words = bytes(self.text) + b"\0" * (len(self.text) & 1)
        a = len(nodes)
        w = a + len(vals)
        t1 = w + len(words)
        t2 = t1 + 2 * len(self.hash)
        head = bytearray(self.b[:0x44])
        struct.pack_into(">8I", head, 0x24, len(self.nodes), t2 + 2 * len(order), w, a, t1, len(self.hash), t2, len(order))
        return bytes(head) + nodes + vals + words + struct.pack(">%dH" % len(self.hash), *self.hash) + struct.pack(">%dH" % len(order), *order)


def new_model(g):
    """Him and his staff in the game's list of models: like Anakin, but with files of his own; two purple blades."""
    me = g.changed(g.section(ANA), **{"alias": ["a001_PCJedi"], "modelName": [HIS], "animScriptName": [HIS], "RightHandWeapon": [STAFFW],
                                      "jediIniName": [HIS], "characterAIIniName": [HIS], "*KDCloth": None,
                                      "RunSpeed": ["385"], "StrafeSpeed": ["225"], "BlockingSpeed": ["180"], "animatedStrafeSpeed": ["198"],   # his steps are shorter
                                      "FlinchSound": ["MagGrdFlinch"], "GruntSound": ["MagGrdGrunt"], "HeavyGruntSound": ["MagGrdHeavyGrunt"]})
    g.add_section(HIS, me)
    for c in range(2, 6):                                 # the game asks for five costumes of everybody
        g.add_section(HIS + str(c), g.changed([], alias=[HIS]))
    g.add_section(STAFFW, g.changed(g.section(WEAPON), model=[STAFFW], lightSaberGlowColor=["0.6", "0.25", "1.0", "1.0"], numBlades=["2"],
                                    HumSound=["MagGrdHum"], OnSound=["MagGrdSaberOn"], OffSound=["MagGrdSaberOff"]))


CODE, PLACE = "mgp", ("409.0", "140.0", "0.0")            # beside the droids and Dooku


def new_select(g, who="MGP", like="GEG"):
    """One more button in the character select screen: like the one of Grievous (or somebody else, for the size), with his picture."""
    ids = {g.all(i)[0].lower(): i for i in range(g.n) if g.key(i) == "id" and g.all(i)}
    geg, group = g.run(ids[like.lower() + "_button"]), ids["buttons"]
    kids = []
    for i in geg:
        if g.key(i) != "UIImage":
            continue
        pic = g.run(g.child(i))
        if g.all(next(k for k in pic if g.key(k) == "texture"))[0].lower() == "ui_player_%s_ca" % like.lower():
            kids.append(g.setting("UIImage", [], g.put(g.changed(pic, texture=["ui_player_%s_CA" % who]))))
        else:
            kids.append(g.nodes[i])
    mine = [n for i, n in zip(geg, g.changed(geg, id=["%s_Button" % who], position=PLACE, characterCode=[CODE],
            unlockableScript=["isanyunlocked Char_ANA Char_ANA2 Char_ANA3 Char_ANA4 Char_ANA5"]))
            if g.key(i) != "UIImage"]
    button = g.setting("PlayerSelectButton", [], g.put(mine + kids))
    all_ = g.run(group)
    last = max(k for k, i in enumerate(all_) if g.key(i) == "PlayerSelectButton")
    at = g.put([g.nodes[i] for i in all_[:last + 1]] + [button] + [g.nodes[i] for i in all_[last + 1:]])
    up = [i for i in range(g.n) if g.node(i)[0] != 0xFFFF and g.child(i) == group]
    if len(up) != 1:
        raise ValueError("the list of buttons isn't where expected")
    g.nodes[up[0]] = g.nodes[up[0]][:8] + struct.pack(">H", at) + g.nodes[up[0]][10:]


# ---------------------------------------------------------------- his pictures: drawn from his own model

def picture(t):
    """A picture of the game with four colours for each 4x4 points: width, height, a function for the colour of a point."""
    kind, w, h = struct.unpack_from(">3I", t, 0)
    if kind != 0x4C:
        raise ValueError("another kind of picture than expected")
    rgb = lambda c: ((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31)
    def at(x, y):
        x, y = x % w, y % h
        o = 32 + 32 * (y // 8 * (w // 8) + x // 8) + 8 * ((y >> 2 & 1) * 2 + (x >> 2 & 1))
        a, b, bits = struct.unpack_from(">HHI", t, o)
        k = bits >> (30 - 2 * ((y & 3) * 4 + (x & 3))) & 3
        p, q = rgb(a), rgb(b)
        if k < 2: return q if k else p
        if a > b: return tuple(((2, 1)[k - 2] * i + (1, 2)[k - 2] * j) // 3 for i, j in zip(p, q))
        return tuple((i + j) // 2 for i, j in zip(p, q))
    return w, h, at


def portrait(mdg, parts, size, scale, middle, turn, key, rim, tilt=0.0):
    """Head and shoulders like the game's own small pictures: strong light from the upper left, a coloured one from behind on the right,
    and shine. parts: (place in the .mdg, picture (w, h, colour), brightness of the picture, how much it shines, how small the shine is)."""
    ca, sa, ct, st = math.cos(turn), math.sin(turn), math.cos(tilt), math.sin(tilt)
    out, deep = [None] * (size * size), [-1e9] * (size * size)
    unit = lambda v: tuple(c / math.sqrt(sum(d * d for d in v)) for c in v)
    front, back, half = unit((-0.55, 0.6, 0.6)), unit((0.95, 0.25, -0.1)), unit((-0.3, 0.36, 0.9))
    def look(x, y, z):
        x, z = x * ca + z * sa, z * ca - x * sa
        return x, y * ct - z * st, z * ct + y * st
    for o, (tw, th, colour), light, shine, small in parts:
        dl, _, po, uv = part(mdg, o)[1]
        at = 0
        while at < len(dl) and dl[at] == 0x98:
            n = struct.unpack_from(">H", dl, at + 1)[0]
            pts = []
            for k in range(n):
                p, nx, ny, nz, _, t = struct.unpack_from(">HbbbHH", dl, at + 3 + 9 * k)
                x, y, z = struct.unpack_from(">3f", po, 20 * p)
                x, y, z = look(x, y - middle[1], z)
                pts.append((((x - middle[0]) * scale + size / 2, size / 2 - y * scale, z) + look(nx, ny, nz) + tuple(c / 4096 for c in struct.unpack_from(">2h", uv, 4 * t))))
            at += 3 + 9 * n
            for k in range(n - 2):
                a, b, c = pts[k:k + 3]
                d = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
                if abs(d) < 1e-9:
                    continue
                for y in range(max(0, int(min(a[1], b[1], c[1]))), min(size, int(max(a[1], b[1], c[1])) + 2)):
                    for x in range(max(0, int(min(a[0], b[0], c[0]))), min(size, int(max(a[0], b[0], c[0])) + 2)):
                        g = ((b[0] - a[0]) * (y - a[1]) - (x - a[0]) * (b[1] - a[1])) / d
                        f = ((x - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (y - a[1])) / d
                        e = 1 - f - g
                        if min(e, f, g) < -1e-6:
                            continue
                        z = e * a[2] + f * b[2] + g * c[2]
                        if z <= deep[y * size + x]:
                            continue
                        m = [e * i + f * j + g * q for i, j, q in zip(a[3:], b[3:], c[3:])]
                        nx, ny, nz = unit(m[:3]) if any(m[:3]) else (0, 0, 1)
                        if nz < 0: nx, ny, nz = -nx, -ny, -nz
                        dot = lambda v: max(0.0, nx * v[0] + ny * v[1] + nz * v[2])
                        lit, edge = 0.28 + 0.95 * dot(front), dot(back) ** 1.5 * (1.3 - nz)
                        spot = shine * (dot(half) ** small + 0.35 * dot(front) ** 4)
                        own = colour(int(m[3] * tw), int(m[4] * th))
                        deep[y * size + x] = z
                        out[y * size + x] = tuple(min(255, int(q * light * (lit * i + 0.9 * edge * j) + 255 * (spot * i + (0.12 + 0.6 * shine) * edge * j))) for q, i, j in zip(own, key, rim))
    return out


def inside(x, y, r, tall):
    """How far inside a hexagon around 0,0 (points): tall = with a corner above."""
    x, y = abs(x), abs(y)
    if tall: x, y = y, x
    s = math.sqrt(3) / 2
    return r * s - max(y, x * s + y * 0.5)


WHITE = (240, 241, 245)                                   # behind the heads in the character select, as the game has it


def framed(shot, size, w, h, tall, r, border, back):
    """The shot in a hexagon with a border: w x h points (r, g, b, a), each the middle of what lies there in the shot."""
    out, sy, sx = [], size / max(w, h), size / max(w, h)
    for y in range(h):
        for x in range(w):
            c = [0.0] * 4
            for j in range(3):
                for i in range(3):
                    fx, fy = (x + (i + 0.5) / 3) - w / 2, (y + (j + 0.5) / 3) - h / 2
                    deep = inside(fx, fy, r, tall)
                    if deep <= 0:
                        continue
                    if deep < border:
                        q = ((158, 160, 164) if deep < border * 0.55 else (250, 250, 252)) if tall else (38, 42, 60)
                    else:
                        q = shot[min(size - 1, int(size / 2 + fy * sy)) * size + min(size - 1, int(size / 2 + fx * sx))] or tuple(int(k * (0.94 - 0.12 * fy / h if back is WHITE else 0.55 + 0.45 * fy / h)) for k in back)
                    for k in range(3): c[k] += q[k]
                    c[3] += 1
            out.append(tuple(int(k / c[3]) for k in c[:3]) + (int(c[3] * 255 / 9),) if c[3] else (127, 127, 127, 0))
    return out


def small_blocks(px, w, h):
    """4x4 points in 8 bytes: two colours and the steps between (px: r, g, b)."""
    out = bytearray()
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            for q in range(4):
                p = [px[min(h - 1, y + (q >> 1) * 4 + k // 4) * w + min(w - 1, x + (q & 1) * 4 + k % 4)] for k in range(16)]
                lum = [2 * c[0] + 5 * c[1] + c[2] for c in p]
                a, b = p[lum.index(max(lum))], p[lum.index(min(lum))]
                i, j = (c[0] >> 3 << 11 | c[1] >> 2 << 5 | c[2] >> 3 for c in (a, b))
                if i < j: i, j, a, b = j, i, b, a
                bits = 0
                if i != j:
                    pal = [a, b, tuple((2 * s + t) // 3 for s, t in zip(a, b)), tuple((s + 2 * t) // 3 for s, t in zip(a, b))]
                    for c in p:
                        bits = bits << 2 | min(range(4), key=lambda k: sum((s - t) ** 2 for s, t in zip(pal[k], c)))
                out += struct.pack(">HHI", i, j, bits)
    return bytes(out)


def tex_ca(px, w, h):
    """The game's kind of picture for the screens: the colours, then a second picture that says where one can see through."""
    a, b = small_blocks([c[:3] for c in px], w, h), small_blocks([(c[3],) * 3 for c in px], w, h)
    return struct.pack(">8I", 0x4C, w, h, len(a), 0, 0, 0x10, 0) + a + struct.pack(">8I", 0x4C, w, h, len(b), 0, 0, 0, 0) + b


def tex_full(px, w, h, small):
    """... and the kind with 4 bytes for each point, with `small` smaller copies behind it."""
    out = bytearray()
    for k in range(small + 1):
        for y in range(0, h, 4):
            for x in range(0, w, 4):
                p = [px[min(h - 1, y + i // 4) * w + min(w - 1, x + i % 4)] for i in range(16)]
                out += b"".join(bytes((c[3], c[0])) for c in p) + b"".join(bytes(c[1:3]) for c in p)
        half = lambda x, y: tuple(sum(px[(2 * y + j) * w + 2 * x + i][c] for i in (0, 1) for j in (0, 1)) // 4 for c in range(4))
        w0, h0 = w // 2, h // 2
        px, w, h = [half(x, y) for y in range(h0) for x in range(w0)], w0, h0
    w, h = w << small + 1, h << small + 1
    return struct.pack(">8I", 0, w, h, len(out), 0, small << 16, 0, 0) + bytes(out)


# ---------------------------------------------------------------- packs, and the archive's new table

# ---------------------------------------------------------------- his sounds: the game's own droid sounds, voice and staff from Movie Duels

MD = r"steamapps\common\Jedi Academy\GameData\MD"         # a mod for Jedi Academy; only read, and only if it is on this PC
VOICE, POLE = ("MD_Models_PT.pk3", "sound/chars/magnaguard/misc/"), ("MD_Hilts.pk3", "sound/weapons/electrostaff/")
FROM_MD = {"flinch01": (VOICE, "pushed1"), "flinch02": (VOICE, "pushed2"), "flinch03": (VOICE, "pushed3"), "flinch04": (VOICE, "choke1"),
           "grunt01": (VOICE, "combat1"), "grunt02": (VOICE, "combat2"), "grunt03": (VOICE, "combat3"),
           "heavy01": (VOICE, "anger1"), "heavy02": (VOICE, "anger2"), "death01": (VOICE, "death1"), "death02": (VOICE, "death2"), "death03": (VOICE, "death3"),
           "jump": (VOICE, "jump1"), "hit": (POLE, "hit"),
           "block01": (POLE, "block1"), "block02": (POLE, "block2"), "block03": (POLE, "block3"), "block04": (POLE, "block4"),
           "bounce01": (POLE, "bounce1"), "bounce02": (POLE, "bounce2"), "hum": (POLE, "hum"),
           # what he says instead of a sentence: when he comes in, in the fight, and when he has won (dol2c.py plays them)
           "taunt1": (VOICE, "taunt1"), "taunt2": (VOICE, "taunt2"), "taunt3": (VOICE, "taunt3"), "taunt4": (VOICE, "taunt4"),
           "won1": (VOICE, "victory1"), "won2": (VOICE, "victory2"), "won3": (VOICE, "victory3")}
FROM_GAME = {"sfx_GEG_GeneralGrievous.gsb": ("cwfx_batdroid_step1", "cwfx_batdroid_step2", "cwfx_batdroid_step3", "cwfx_batdroid_step4", "cwfx_gonk_droid_frag03"),
             "sfx_B2_Chunk_Env.gsb": ("cwfx_bd_frag02", "cwfx_bd_frag03"),
             "sfx_ANA_Anakin.gsb": ("cwfx_evade_roll_02", "cwfx_evade_roll_03", "cwfx_force_dash_01", "cwfx_force_jump_01")}
OWN = "cwfx_MGP_"
# The game's own list has sounds for him, but only his steps, his falls and three of his staff are on the disc, those three in a film scene's bank;
# voice, hits and hum are "placeholder" there, and the other swings are missing.
PIKE = ("media_wi.rkv", "CSDL_01.gsb")
SWINGS = ("cwfx_MG_pike_spin01", "cwfx_MG_pike_spin02", "cwfx_MG_pike_spin03")
# event: (loudness, near, far, lowest, highest pitch, sounds); the names are as long as Anakin's, so his list of moves only needs other letters
EVENTS = {
    "MagGrdStepLeft": (204, 0, 5000, 0.80, 0.85, ("cwfx_batdroid_step1", "cwfx_batdroid_step3")),
    "MagGrdStepRight": (204, 0, 5000, 0.80, 0.85, ("cwfx_batdroid_step2", "cwfx_batdroid_step4")),
    "MagGrdJump": (200, 0, 4000, 0.95, 1.05, ("jump",)),
    "MagGrdLand": (220, 0, 5000, 0.92, 0.98, ("cwfx_gonk_droid_frag03",)),
    "MagGrdFall": (220, 0, 5000, 0.95, 1.05, ("cwfx_bd_frag02", "cwfx_bd_frag03")),
    "MagGrdFlinch": (255, 0, 4000, 0.97, 1.03, ("flinch01", "flinch02", "flinch03", "flinch04")),
    "MagGrdGrunt": (230, 0, 4000, 0.97, 1.03, ("grunt01:0.12", "grunt02:0.12", "grunt03:0.12")),
    "MagGrdHeavyGrunt": (255, 0, 4000, 0.97, 1.03, ("heavy01:0.4", "heavy02:0.4")),
    "MagGrdDeath": (255, 0, 5000, 1.0, 1.0, ("death01", "death02", "death03")),
    "MagGrdSaberOn": (230, 0, 4000, 1.0, 1.0, ("bounce01",)),
    "MagGrdSaberOff": (200, 0, 4000, 0.8, 0.8, ("bounce02",)),
    "MagGrdSaberStrikeHoz": (255, 5000, 10000, 0.92, 1.08, SWINGS),
    "MagGrdSaberStrikeVert": (255, 5000, 10000, 0.85, 1.0, SWINGS),
    "MagGrdSaberReturnIdle": (110, 4000, 9000, 0.75, 0.90, SWINGS),
    "MagGrdSaberStrikeSpecial": (255, 5000, 10000, 0.78, 0.9, SWINGS),
    "MagGrdSaberStab": (255, 5000, 10000, 1.05, 1.15, SWINGS),
    "MagGrdSlide": (255, 0, 4000, 0.95, 1.05, ("cwfx_hero_slide",)),
    "MagGrdSpin": (204, 3000, 7000, 0.95, 0.95, ("cwfx_evade_roll_02", "cwfx_evade_roll_03")),
    "MagGrdForceJump": (255, 3000, 7000, 0.95, 1.05, ("cwfx_force_jump_01",)),
    "MagGrdForceDash": (255, 3000, 7000, 0.95, 1.05, ("cwfx_force_dash_01",)),
    "MagGrdHum": (90, 0, 5000, 1.0, 1.0, ("hum",)),
    "MagGrdIntro": (255, 0, 9000, 0.98, 1.02, ("taunt1", "taunt3")),
    "MagGrdTalk": (255, 0, 9000, 0.98, 1.02, ("taunt2", "taunt4")),
    "MagGrdWin": (255, 0, 9000, 0.98, 1.02, ("won1", "won2", "won3")),
    # dol2c.py plays these in place of the lightsabers' LS...: his hits, and whatever meets his staff
    "MGPImpact": (255, 0, 8000, 0.92, 1.08, ("hit",)),
    "MGPBlockAttack": (255, 0, 5000, 0.94, 1.06, ("block01", "block02", "block03", "block04")),
    "MGPDeflect": (200, 0, 5500, 0.94, 1.06, ("bounce01", "bounce02")),
}
INSTEAD = {SWINGS[0]: "cwfx_LS_hoz_strike01", SWINGS[1]: "cwfx_LS_hoz_strike02", SWINGS[2]: "cwfx_LS_special_attk01", "hum": "cwfx_LS_1_lp",
           "hit": "cwfx_LS_hit1", "block01": "cwfx_LS_clash_2", "bounce01": "cwfx_LS_deflect_1"}      # without Movie Duels: no voice at all


def md_folder():
    roots = [os.path.join(os.environ.get(k, ""), "Steam") for k in ("ProgramFiles(x86)", "ProgramFiles")]
    for root in list(roots):
        try:
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
                roots += [x.replace("\\\\", "\\") for x in re.findall(r'"path"\s+"([^"]+)"', f.read())]
        except OSError:
            pass
    return next((os.path.join(x, MD) for x in roots if os.path.isfile(os.path.join(x, MD, VOICE[0]))), None)


RATE = 24000
RATES = {n: 16000 for n in FROM_MD if n[:-1] in ("taunt", "won")}     # the long ones are kept at a lower rate, for the room in memory


def md_sounds(say):
    """{name: samples}, without the silence around them, all about as loud as the game's."""
    where, tool = md_folder(), shutil.which("ffmpeg")
    if not where or not tool:
        say("no Movie Duels or no ffmpeg on this PC: he has no voice, and the staff sounds like a lightsaber")
        return {}
    out, books = {}, {}
    for name, ((pk, path), nm) in FROM_MD.items():
        try:
            if pk not in books:
                z = books[pk] = zipfile.ZipFile(os.path.join(where, pk))
                z.by = {i.filename.lower(): i for i in z.infolist()}
            z = books[pk]
            info = next(z.by[path + nm + e] for e in (".wav", ".mp3") if path + nm + e in z.by)
            raw = subprocess.run([tool, "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(RATES.get(name, RATE)), "pipe:1"], input=z.read(info), capture_output=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except Exception as e:                            # a sound less, whatever is wrong with that file
            say("without %s: %r" % (nm, e))
            continue
        a = array.array("h", raw[:len(raw) & ~1])
        top = max(map(abs, a), default=0)
        if top < 100:
            continue
        if name != "hum":
            loud = [i for i, x in enumerate(a) if abs(x) > top * 0.03]
            a = a[max(0, loud[0] - 120):loud[-1] + 480]
        power = math.sqrt(sum(x * x for x in a) / len(a))
        k = min(27000 / top, (7000 if path == VOICE[1] else 9000) / power)
        a = [int(x * k) for x in a]
        if name == "hum":
            a = a * 14                                    # whole blocks of 14 samples: it begins again without a click
        else:
            for i in range(min(400, len(a))):
                a[-1 - i] = a[-1 - i] * i // 400
        out[name] = a
    return out


def adpcm(a):
    """The console's own format: 14 samples in 8 bytes. Returns (its 16 numbers, the bytes)."""
    frames = [a[i:i + 14] + [0] * (14 - len(a[i:i + 14])) for i in range(0, len(a), 14)]
    ways, last = [], [0, 0]
    for f in frames:                                      # how does each block follow from the two samples before?
        x = last + f
        r = [sum(x[i] * x[i - d] for i in range(2, 16)) for d in (0, 1, 2)]
        s11, s22, s12 = sum(x[i - 1] ** 2 for i in range(2, 16)), sum(x[i - 2] ** 2 for i in range(2, 16)), sum(x[i - 1] * x[i - 2] for i in range(2, 16))
        det = s11 * s22 - s12 * s12
        if det > 1e-3 * s11 * s22 and r[0]:
            p, q = (r[1] * s22 - r[2] * s12) / det, (r[2] * s11 - r[1] * s12) / det
            if abs(q) < 1 and abs(p) < 1 - q:
                ways.append((p, q))
        last = f[-2:]
    ways.sort()
    mid = [ways[(2 * k + 1) * len(ways) // 16] for k in range(8)] if len(ways) >= 8 else [(0, 0), (0.9, 0), (1.8, -0.85), (1.5, -0.6), (1.2, -0.3), (0.5, 0), (1.9, -0.92), (1, -0.5)]
    for _ in range(6):                                    # the eight most useful ways
        near = [[] for _ in mid]
        for w in ways:
            near[min(range(8), key=lambda k: (w[0] - mid[k][0]) ** 2 + (w[1] - mid[k][1]) ** 2)].append(w)
        mid = [(sum(w[0] for w in n) / len(n), sum(w[1] for w in n) / len(n)) if n else m for n, m in zip(near, mid)]
    coef = [(round(p * 2048), round(q * 2048)) for p, q in mid]
    out, h1, h2 = bytearray(), 0, 0
    for f in frames:
        x = [h2, h1] + f
        guess = sorted(range(8), key=lambda k: max(abs(x[i] * 2048 - coef[k][0] * x[i - 1] - coef[k][1] * x[i - 2]) for i in range(2, 16)))[:2]
        best = None
        for k in guess:
            p, q = coef[k]
            far = max(abs(x[i] * 2048 - p * x[i - 1] - q * x[i - 2]) for i in range(2, 16)) / 2048
            s = 0
            while s < 12 and far > 7.5 * (1 << s):
                s += 1
            for s in range(max(0, s - 1), min(12, s + 1) + 1):
                a1, a2, err, ns = h1, h2, 0, []
                for v in f:
                    base = p * a1 + q * a2
                    n = max(-8, min(7, round((v * 2048 - base) / (2048 << s))))
                    y = max(-32768, min(32767, ((n << s) * 2048 + 1024 + base) >> 11))
                    err += (v - y) ** 2
                    ns.append(n & 15)
                    a1, a2 = y, a1
                if best is None or err < best[0]:
                    best = (err, k << 4 | s, ns, a1, a2)
        _, head, ns, h1, h2 = best
        out.append(head)
        out += bytes(ns[i] << 4 | ns[i + 1] for i in range(0, 14, 2))
    return [v for c in coef for v in c], bytes(out)


def sounds_in(b):
    """A bank of sounds: {name: (its 96 bytes, its samples)}"""
    n, out = u32(b, 4), {}
    for i in range(n):
        e = b[0x20 + 96 * i:0x80 + 96 * i]
        at = 0x20 + 96 * n + u32(e, 32)
        out[text(e, 0).lower()] = (e, b[at:at + u32(e, 40)])
    return out


def pikes(files, say):
    """The three sounds of his staff that are on the disc, as they are."""
    try:
        have = sounds_in(Rkv(os.path.join(files, PIKE[0])).get(PIKE[1]))
        return {n: have[n.lower()] for n in SWINGS}
    except (OSError, KeyError, ValueError, IndexError, struct.error) as e:
        say("without the game's own staff sounds: %r" % e)
        return {}


def new_bank(r, md, own):
    rows = list(own.values())
    for bank, names in FROM_GAME.items():
        have = sounds_in(r.get(bank))
        rows += [have[n.lower()] for n in names]
    for name, a in md.items():
        coef, d = adpcm(a)
        e = (OWN + name).encode().ljust(32, b"\0") + struct.pack(">IIIHHBB16hHHhhHhh", 0, len(a), len(d), RATES.get(name, RATE), 0x80, 3, name == "hum", *coef, 0, d[0], 0, 0, d[0], 0, 0)
        rows.append((e, d))
    rows.sort(key=lambda q: text(q[0], 0).lower())
    head, body = b"", bytearray()
    for e, d in rows:
        head += e[:32] + struct.pack(">I", len(body)) + e[36:]
        body += pad(d, 32)
    return struct.pack(">4sII", b"SB01", len(rows), len(body)).ljust(32, b"\0") + head + bytes(body)


def new_sounds(md, own):
    """The game reads this file from its first event to its end: his come last, without a gap."""
    def more(g):
        g.nodes.pop()
        out = []
        for name, (loud, near, far, low, high, what) in EVENTS.items():
            what = [(w.split(":") + [""])[:2] for w in what]
            what = [(w if w in own or w.startswith("cwfx_") and w not in INSTEAD else OWN + w if w in md else INSTEAD.get(w), c) for w, c in what]
            what = [(w, c) for w, c in what if w] or [("silencio", "1")]
            out += [g.setting("SoundEvent", [name]), g.setting("Volume", [str(loud)])] + ([g.setting("MinRange", [str(near)])] if near else [])
            out += [g.setting("Range", [str(far)]), g.setting("Material", ["0", "MID_None"]), g.setting("MinPitch", ["%.2f" % low]), g.setting("MaxPitch", ["%.2f" % high])]
            for w, c in what:
                out += [g.setting("Sound", [w]), g.setting("Chance", [c or "%.2f" % (1 / len(what))])]
        g.add_section("MagnaGuardPC", out)
    return more


def own_rig(bbi, name):
    """The big scenes load model and moves by the names behind the list, not by the one in front: with Anakin's name there they hang
    another body on Anakin's bones, and it is torn apart."""
    b = bytearray(bbi)
    struct.pack_into(">I", b, 0x28, u32(b, 0x28) + len(name) + 1)    # how long it is
    struct.pack_into(">II", b, 0x38, len(b), len(b))
    return bytes(b) + name.encode() + b"\0"


def his_words(bbi):
    """AnakinJump -> MagGrdJump: the names of the sounds in a list of moves."""
    return re.sub(rb"(?<=\0)Anakin(?=[A-Z][A-Za-z]+\0)", b"MagGrd", bbi)


def new_pack(like, parts):
    """Files in one piece, with a table of their names: [(name, bytes)]. The game compares sizes and checksums with the big archive."""
    parts = sorted(parts, key=lambda p: p[0].lower())
    names, rows = b"", []
    for nm, d in parts:
        rows.append([len(names), 0, len(d), 0, zlib.crc32(d)])
        names += nm.encode() + b"\0"
    at = (0x80 + 20 * len(rows) + len(names) + 63) & ~31
    body = bytearray()
    lies = {}                                             # the same bytes under two names lie there once
    for r, (_, d) in zip(rows, parts):
        if d not in lies:
            lies[d] = at + len(body)
            body += d + bytes(-len(d) % 32)
        r[3] = lies[d]
    head = bytearray(like[:0x80])
    struct.pack_into("<II", head, 4, len(rows), len(names))
    struct.pack_into("<I", head, 0x18, at - 0x80)          # so much the game reads of the table: too little, and it looks for names in what lay there before
    top = bytes(head) + b"".join(struct.pack("<5I", *r) for r in rows) + names
    return top + bytes(at - len(top)) + bytes(body)


SPARES = tuple("cap%d_image" % k for k in range(1, 5))    # pictures of another game that nobody asks for: their place in the archive is used
# More leftovers of that other game: no file of this one and not its program names them (all were searched).
LEFT = re.compile(r"(a067_proxy|a055_juno|p0085_fueltrap|p0119_jawagenerator|q5_viz|q5_startplatform|fx0016_electricstream|p500[05]_box|p0210_holocroncollectable|p0228_sfeffect|p0277_fceffect|p0695_mortarmissile|v108_lowrestiefighter|w00(2[6-9]|3[0-4])_saberhilt|v10[15]_|v204_kota|p0(?!379|971|257|091|166|180|292|411|459_tc_rubblepanel1)\d{3}_(ns|rp2?|cc|tc|ka|ds|deadstorm|small|large|imp))")


def room_for(spare, ent):
    """The places in the archive where only spare files lie: [[from, to]...]."""
    free = []
    for e in sorted(spare, key=lambda e: e[3]):
        if free and e[3] - free[-1][1] < 64: free[-1][1] = max(free[-1][1], e[3] + e[2])
        else: free.append([e[3], e[3] + e[2]])
    mine = {id(e) for e in spare}
    if any(a < e[3] + e[2] and e[3] < z for e in ent if id(e) not in mine and e[2] for a, z in free):
        raise ValueError("something else lies between the spare pictures")
    return free


def new_table(r, files, same):
    """files: {name: bytes}, new ones or in place of old ones; same: {new name: old name}. Returns [(place in the archive, bytes)]."""
    meta, n, d = r.table
    rows, name = [struct.unpack_from("<5I", d, 20 * i) for i in range(n)], lambda o: d[20 * n + o:d.index(b"\0", 20 * n + o)].decode("latin1")
    ent = [[name(e[0]), name(e[1]) if e[1] else None, e[2], e[3], e[4]] for e in rows]
    by, spare = {e[0].lower(): e for e in ent}, sorted((e for e in ent if e[0].lower().startswith(SPARES)), key=lambda e: e[3])
    asked = {e[1].lower() for e in ent if e[1] and not LEFT.match(e[0].lower())}
    left = sorted((e for e in ent if LEFT.match(e[0].lower()) and e[0].lower() not in asked), key=lambda e: e[0].lower())
    old = [by[k.lower()] for k in files if k.lower() in by and k.lower() not in asked]   # files that get another content: their old place is free too
    mine = {id(e) for e in spare + left + old}
    used = sorted((e[3], e[3] + e[2]) for e in ent if id(e) not in mine and e[2])     # (the same bytes can have a second name: then they stay)
    free = room_for(spare + [e for e in left + old if e[2] and not any(a < e[3] + e[2] and e[3] < z for a, z in used)], ent)
    out, put, fresh = [], {}, []
    for b in sorted(set(files.values()), key=lambda b: (-len(b), b)):     # the big ones first
        lies = next((at + k for at, whole in out for k in [whole.find(b)] if k >= 0 and (at + k) % 32 == 0), None) if len(b) > 2048 else None
        if lies is not None:                              # these bytes are in one of the packs already
            put[b] = lies
            continue
        place = next((f for f in free if f[0] + len(b) <= f[1]), None)
        if not place:
            raise ValueError("no room for %d bytes" % len(b))
        put[b] = place[0]
        out.append((place[0], b))
        place[0] = (place[0] + len(b) + 63) & ~31
    for nm, b in files.items():
        e = by.get(nm.lower())
        if e: e[2:] = len(b), put[b], zlib.crc32(b)
        else: fresh.append([nm, None, len(b), put[b], zlib.crc32(b)])
    fresh += [[nm, None] + by[old.lower()][2:] for nm, old in same.items()]
    lines = spare + left                                  # their lines in the list: ours come there
    if len(fresh) > len(lines):
        raise ValueError("more new files than spare names: %d, %d" % (len(fresh), len(lines)))
    away = {id(e) for e in lines[:len(fresh)]}
    ent = [e for e in ent if id(e) not in away] + fresh
    rest = {id(e) for e in lines}
    for k, e in enumerate(e for e in ent if id(e) in rest):    # shorter names for the rest of them: room for ours
        e[0] = "_%x" % k
    ent.sort(key=lambda e: e[0].lower())
    if len({e[0].lower() for e in ent}) != n:
        raise ValueError("a name twice")
    where, names = {None: 0}, bytearray()
    for e in ent:
        where[e[0]] = len(names)
        names += e[0].encode("latin1") + b"\0"
    room = len(d) - 20 * n
    if len(names) > room:
        raise ValueError("the names don't fit: %d bytes over" % (len(names) - room))
    head = b"".join(struct.pack("<5I", where[e[0]], where.get(e[1], 0), *e[2:]) for e in ent)
    out.append((meta, head + bytes(names) + bytes(room - len(names))))
    return out, sum(max(0, z - a) for a, z in free)


def long_table(r, files, same):
    """Like new_table, but nothing of the disc gives up its place: what is new comes behind the end of the archive, and the list with it.
    The game itself (disc_longer in dol2c.py) then says that the archive is that long. Returns ([(place, bytes)], [new length, place of the list, files])."""
    r.f.seek(0, 2)
    end = (r.f.tell() + 63) & ~31
    r.f.seek(0)
    head = bytearray(r.f.read(32))
    (meta, n, d), nl = r.table, u32le(head, 8)
    r.f.seek(meta)
    rest = r.f.read(u32le(head, 0x18))[20 * n + nl:]      # where the files once came from: goes with the list
    name = lambda o: d[20 * n + o:d.index(b"\0", 20 * n + o)].decode("latin1")
    ent = [[name(e[0]), name(e[1]) if e[1] else None, *e[2:]] for e in (struct.unpack_from("<5I", d, 20 * i) for i in range(n))]
    by, body, put, packs = {e[0].lower(): e for e in ent}, bytearray(), {}, []
    for b in sorted(set(files.values()), key=lambda b: (-len(b), b)):     # the big ones first
        lies = next((at + k for at, whole in packs for k in [whole.find(b)] if k >= 0 and (at + k) % 32 == 0), None) if len(b) > 2048 else None
        if lies is None:
            lies = end + len(body)
            body += b + bytes((-len(b) % 32) or 32)
            if len(b) > 200000: packs.append((lies, b))
        put[b] = lies                                     # else: these bytes are in one of the packs already
    for nm, b in files.items():
        e = by.get(nm.lower())
        if e: e[2:] = len(b), put[b], zlib.crc32(b)
        else: ent.append([nm, None, len(b), put[b], zlib.crc32(b)])
    ent += [[nm, None] + by[old.lower()][2:] for nm, old in same.items()]
    ent.sort(key=lambda e: e[0].lower())
    if len({e[0].lower() for e in ent}) != len(ent): raise ValueError("a name twice")
    where, names = {None: 0}, bytearray()
    for e in ent:
        where[e[0]] = len(names)
        names += e[0].encode("latin1") + b"\0"
    names += bytes(-len(names) % 4)
    table = b"".join(struct.pack("<5I", where[e[0]], where.get(e[1], 0), *e[2:]) for e in ent) + bytes(names) + rest
    place = end + len(body)
    whole = bytes(body) + table + bytes(-len(table) % 32)
    struct.pack_into("<2I", head, 4, len(ent), len(names))
    struct.pack_into("<2I", head, 0x14, place, len(whole) - len(body))
    if end + len(whole) >= 1 << 31: raise ValueError("the archive would be too long")
    return [(0, bytes(head[:28])), (end, whole)], [end + len(whole), place, len(ent)]


IDLE_ON = ("AttackIdle", 230, 269)
SHOW = {"SelectionIdle01": IDLE_ON, "AttackIdle01": IDLE_ON, "AttackIdle_to_SelectionIdle": ("AttackIdle", 230, 269),   # in the character select screen
        "SelectionIdle02": ("Victory_Pose", 2430, 2525), "Skin_Selection": ("Victory_Pose", 2430, 2525), "Intro_SaberOn_03": ("Victory_Pose", 2430, 2525)}


def load_beside(*names):
    """Files beside this one that say "import magnaguard". The released launcher loads this file by its place, not by its name: there
    a plain import finds neither. It gets a magnaguard of its own, because it changes some values in it while it works."""
    def load(name, where):
        spec = importlib.util.spec_from_file_location(name, where)
        m = importlib.util.module_from_spec(spec)
        sys.modules[name] = m
        spec.loader.exec_module(m)
        return m
    was = {k: sys.modules.get(k) for k in ("magnaguard",) + names}
    try:
        load("magnaguard", os.path.abspath(__file__))
        return [load(k, beside(k)) for k in names]
    finally:
        for k, m in was.items():
            sys.modules.pop(k, None)
            if m: sys.modules[k] = m


def beside(name): return os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")


def other_game(files):
    """The big archive of The Force Unleashed, where tfu_wii.txt says so (for roster.py); None without both."""
    if not (os.path.isfile(beside("roster")) and os.path.isfile(beside("vader"))): return None
    try: return load_beside("vader", "glm2wii", "mdbody", "tfu2body", "roster")[4].tfu(files)
    except Exception: return None


def packs():
    """Which downloads of new fighters are there: every one brings the same program files and a mark of its own. No mark: The Force Unleashed Mod Pack as it first was."""
    return [k for k in ("tfu", "tcw", "kotor", "rebels", "tfu2") if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pack_%s.txt" % k))] or ["tfu"]


def made_of(files):
    """What the finished file depends on, as one line: another disc, another version of this, or Movie Duels put on the PC later make it anew."""
    here = os.path.dirname(os.path.abspath(__file__))
    seen, where = [open(os.path.join(here, x), "rb").read() for x in ("magnaguard.py", "vader.py", "roster.py", "glm2wii.py", "mdbody.py", "tfu2body.py", "arena.py") if os.path.isfile(os.path.join(here, x))], md_folder()
    with open(os.path.join(files, "data_wi.rkv"), "rb") as f:
        head = f.read(32)
        f.seek(struct.unpack_from("<I", head, 20)[0])
        seen += [head, f.read(1 << 20)]
    seen.append(repr(packs()).encode())
    more = other_game(files)
    if more: seen.append(repr((more, os.path.getsize(more), int(os.path.getmtime(more)))).encode())
    if "tfu2" in packs() and more:                        # the files of The Force Unleashed II, where tfu2_wii.txt says so
        two = load_beside("vader", "glm2wii", "mdbody", "tfu2body")[3].folder(files)
        seen.append(repr([(x, os.path.getsize(os.path.join(two, x)), int(os.path.getmtime(os.path.join(two, x)))) for x in ("WIIMODEL.POD", "WIIART.POD") if os.path.isfile(os.path.join(two, x))] if two else 0).encode())
    seen.append(repr([shutil.which("ffmpeg") is not None and where, [os.path.getsize(os.path.join(where, x)) for x in (VOICE[0], POLE[0], "MD_Models_KOTOR.pk3", "MD_Models_OT-ST.pk3", "MD_Hilts.pk3")
                      if os.path.isfile(os.path.join(where, x))] if where else 0, os.path.isfile(os.path.join(files, PIKE[0]))]).encode())
    return "%08x" % zlib.crc32(b"".join(seen))


def make(files, out, say=print):
    r = Rkv(os.path.join(files, "data_wi.rkv"))
    ana, mag = Anim(r.get(ANA + ".anm"), r.get(ANA + ".ang")), Anim(r.get(MAG + ".anm"), r.get(MAG + ".ang"))
    his = Bbi(r.get(ANA + ".bbi"))
    spans = sorted([(0, 1)] + [(m["a"], m["z"]) for m in his.moves if m["name"] not in MOVES])
    bones, frames, off = merge(ana, mag, spans)
    nm = u32(mag.raw, 0x14)
    bbi = own_rig(his_words(write_bbi(his, changes(his, Bbi(r.get(MAG + ".bbi")), off), HIS)), HIS)
    p = mag.by["z_A000_R_Prop1"]["head"]
    mdl, mdg = body(r.get(MAG + ".mdl"), p[:3]), r.get(MAG + ".mdg")
    if other_game(files):                                 # with the download of the new fighters: lying on the ground, not in it, as they do
        try: bones = load_beside("vader", "glm2wii", "mdbody", "tfu2body", "roster")[4].on_floor(bones, mdl, mdg, sorted([(0, 1)] + [(m["a"], m["z"]) for m in Bbi(bbi).moves]))
        except Exception as e: say("the MagnaGuard keeps his plain moves (%r)" % e)
    anm, ang = write_anim(bones, frames, mag.raw[nm:], len(ana.raw) + 60000)
    say("moves %d + %d bytes (Anakin %d + %d), %d frames; list %d" % (len(anm), len(ang), len(r.get(ANA + ".anm")), len(r.get(ANA + ".ang")), frames, len(bbi)))
    wm, wg = weapon(r.get(WEAPON + ".mdl"), r.get(WEAPON + ".mdg"), staff_line(mdl, mdg, p[:3]))
    show = Bbi(r.get(ANA + "_UI.bbi"))
    show = write_bbi(show, {k: dict(a=a, z=z, acts=[("rSaberOn", 0xFFFE, 0xFFFFFFFE)], sounds=[]) for k, (_, a, z) in SHOW.items()}, HIS + "_UI")

    tab, lists = u32(mdl, 0x68), struct.unpack_from(">H", mdl, 0x0C)[0]
    parts = [o for o in (u32(mdl, tab + 4 * i) for i in range(STAFF + 1, 2 * lists)) if o]      # his body: all but the staff
    look = picture(r.get("A_MagnaGuard_C.tex"))
    own, key, rim = [(o, look, 0.72, 0.18, 12) for o in parts], (1.0, 1.0, 1.06), (0.75, 0.35, 1.0)
    face = portrait(mdg, own, 256, 4.6, (0, 176), math.pi + 0.3, key, rim)
    small = tex_ca(framed(face, 256, 120, 112, True, 55.0, 6.5, WHITE), 120, 112)
    face = portrait(mdg, own, 256, 7.4, (0, 184), math.pi - 0.3, key, rim)
    big = tex_full(framed(face, 256, 128, 128, False, 62.0, 1.5, (96, 60, 150)), 128, 128, 4)
    old, new = b"ui_ana_anakin\0", b"UI_%s\0" % HIS.encode()
    sign = r.get("UI_ANA_Anakin.min")                      # how the game draws it: with the other picture's name in it
    sign = sign[4:].replace(old + bytes(len(new) - len(old)), new)
    sign = struct.pack("<I", zlib.crc32(sign)) + sign

    skin = [(n, r.get(n)) for n in ("A_MagnaGuard_C.tex", "a_MagnaGuard_G.min", "A_MagnaGuardStaff_C.tex")]
    rod = [(STAFFW + ".mdl", wm), (STAFFW + ".mdg", wg)]
    own = [(HIS + ".mdl", mdl), (HIS + ".mdg", mdg), (HIS + ".anm", anm), (HIS + ".ang", ang), (HIS + ".bbi", bbi),
           (HIS + ".ini.bni", r.get(ANA + ".ini.bni")), (HIS + ".cai.bni", r.get(ANA + ".cai.bni")),
           ("UI_%s.min" % HIS, sign), ("UI_%s.tex" % HIS, big)] + rod
    fight = new_pack(r.get(ANA + ".BPK"), own + skin + [(n, r.get(n)) for n in ("ANA_FootPrint.min", "ANA_Footprint.tex")])
    flag = lambda n: ("+" if n.endswith(".min") else "#" if n.endswith((".tex", ".bni", "W022_MagnaGuardStaff.mdg")) else "") + n + "\r\n"
    lines = lambda q: "".join(flag(n) for n, _ in q).encode()
    new = {n: d for n, d in own}
    new.update({HIS + ".BPK": fight, HIS + "2.BPK": fight, HIS + ".pkg": lines(own + skin), HIS + "2.pkg": lines(own + skin), "ui_player_MGP_CA.tex": small})
    for k, end in ((1, "_UI"), (2, "_UI2")):
        me = [(HIS + end + ".mdl", mdl), (HIS + end + ".mdg", mdg), (HIS + end + ".anm", mag.raw), (HIS + end + ".ang", r.get(MAG + ".ang")), (HIS + "_UI.bbi", show)]
        new.update(me)
        new["playerselect_MGP_%d.BPK" % k] = new_pack(r.get("playerselect_ANA_%d.BPK" % k), me + skin + rod)
        new["playerselect_MGP_%d.pkg" % k] = "".join("+%s\r\n" % n for n, _ in me + skin + rod).encode()
    new["global.model.bni"] = grown(r.get("global.model.bni"), new_model)
    new["playerselect.ui.bni"] = grown(r.get("playerselect.ui.bni"), new_select)
    md = md_sounds(say)
    own_staff = pikes(files, say)
    bank = new_bank(r, md, own_staff)
    new.update({"sfx_%s.gsb" % HIS: bank, "sfx_%s2.gsb" % HIS: bank, "global.sound.bni": grown(r.get("global.sound.bni"), new_sounds(md, own_staff))})
    say("%d staff sounds from the game, %d sounds from Movie Duels, bank %d bytes (Anakin's %d)" % (len(own_staff), len(md), len(bank), len(r.get("sfx_%s.gsb" % ANA))))
    same = {}
    second = other_game(files)
    if os.path.isfile(beside("vader")):                   # a download of its own: Darth Vader beside him, and with roster.py three more
        try:
            more, also = dict(new), dict(same)            # copies: if it goes wrong, the MagnaGuard is still whole
            if second:
                vader, _, _, _, roster = load_beside("vader", "glm2wii", "mdbody", "tfu2body", "roster")
                t = Rkv(second)
                if "tfu" in packs(): vader.add(r, more, also, say, roster.real(r, t, say))
                say("%d of %d new fighters made" % (roster.add(r, t, more, also, say), len(roster.wanted())))
                if "tfu" in packs() and os.path.isfile(beside("arena")): load_beside("arena")[0].add(r, t, more, also, say)
            elif "tfu" in packs():
                load_beside("vader")[0].add(r, more, also, say)
            new, same = more, also
        except Exception as e:
            say("The extra fighters could not be made (%r). The game runs without them." % e)
    if second:                                            # many fighters: more than there is room for
        writes, longer = long_table(r, new, same)
        say("%d new files, %d bytes behind the end of the archive" % (len(new) + len(same), len(writes[1][1])))
    else:
        (writes, left), longer = new_table(r, new, same), None
        say("%d new files in %d pieces; %d bytes of room left; his pack %d bytes" % (len(new) + len(same), len(writes), left, len(fight)))
    with open(out + ".tmp", "wb") as f:                   # "MAG3" (or "MAG4": see long_table), where the names of the archive begin, how many files it has, how many pieces, then: place in the archive, size, the bytes
        f.write((b"MAG4" if longer else b"MAG3") + struct.pack("<3I", r.table[0] + 20 * r.table[1], r.table[1], len(writes)))
        if longer: f.write(struct.pack("<3I", *longer))
        for at, d in writes:
            f.write(struct.pack("<II", at, len(d)) + d)
    os.replace(out + ".tmp", out)
    return len(writes)


if __name__ == "__main__":
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    make(os.path.join(base, "files"), os.path.join(base, "native_magnaguard.bin"))
