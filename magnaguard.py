"""Test: the MagnaGuard as a full fighter in Anakin's place.

Reads your own disc (files/data_wi.rkv) and writes native_magnaguard.bin beside the game: one ready-made fighter pack
per Anakin costume. The game lays it over the real pack while F6 is on; nothing on the disc is changed, and nothing
from the game is part of this file.

What is his own: the body, the staff, and every move that MOVES below names. What is borrowed: all other moves are
Anakin's, bone by bone (both skeletons use the same bone names and the same T-pose, so the turns fit as they are).
"""
import math
import os
import struct
import zlib

ANA, MAG, WEAPON = "ANA_Anakin", "MAG_MagnaGuard", "W001_AnakinSaber"
ONE = 16383.0


def u32(b, o): return struct.unpack_from(">I", b, o)[0]
def text(b, o): return b[o:b.index(b"\0", o)].decode("latin1")
def pad(b, n): return b + b"\0" * (-len(b) % n)


class Rkv:
    """The big archive: names, places and sizes (little end first)."""
    def __init__(self, path):
        self.f = open(path, "rb")
        h = self.f.read(28)
        n, nl = struct.unpack_from("<II", h, 4)
        meta = struct.unpack_from("<I", h, 0x14)[0]
        self.f.seek(meta)
        d = self.f.read(n * 20 + nl)
        self.e = {}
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


def write_bbi(ana, change):
    """Anakin's list, exactly as long as before (the game reads no more than that), with the moves in `change` pointing somewhere else."""
    b, words = bytearray(ana.b), {}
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
PURPLE = [(205, 110, 255, 255), (150, 60, 255, 255), (235, 190, 255, 255)]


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
        for k in range(4):
            w, r = math.pi * k / 4 + 0.3 * e, 11.0
            c, s = r * math.cos(w), r * math.sin(w)
            st = []
            for i in range(5):
                t = i / 4
                x, y, z = line(z0 - 5 + (z1 - z0 + 10) * t)
                u = 0.3 * k + 0.45 * t
                st += [((x - c, y - s, z), k % 3, (u, k / 4)), ((x + c, y + s, z), k % 3, (u, (k + 1) / 4))]
            strips.append(st)
        for turn, r, col in ((1, 6.0, 2), (-1, 8.5, 0)):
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
    one on each end of the staff. The file keeps its order and its length, only one part and one material are left."""
    names = bytearray(b"\0")
    def name(t):
        names.extend(t.encode() + b"\0")
        return 0x1D0 + len(names) - len(t) - 1
    d, place = write_part(lightning(line), PURPLE, 0)
    subs = u32(mdl, 0x50)
    n = struct.unpack_from(">H", mdl, 4)[0]
    if (subs, n, len(mdl)) != (0x70, 2, 576):
        raise ValueError("another weapon than expected")
    hilt = next(subs + 64 * i for i in range(n) if text(mdl, u32(mdl, subs + 64 * i + 0x30)) == "M_Hilt")
    tail = u32(mdl, 0x184)                                # the shadow
    m = bytearray(mdl[:0x1D0]) + bytes(len(mdl) - 0x1D0)
    struct.pack_into(">6H", m, 4, 1, 1, 0, 4, 1, 1)       # parts, materials, bones, places, ...
    m[0x70:0xB0] = mdl[hilt:hilt + 64]
    m[0xB0:0x170] = bytes(0xC0)
    struct.pack_into(">I", m, 0x180, name("S_Hilt"))
    struct.pack_into(">II", m, 0x70 + 0x30, name("M_Hilt"), 0x1D0)
    struct.pack_into(">I", m, 0x70 + 0x3C, 0)
    struct.pack_into(">6I", m, 0x50, 0x70, 0xB0, 0xC0, 0, 0x150, 0)
    struct.pack_into(">I", m, 0x68, 0x170)
    struct.pack_into(">I", m, 0xB0, name(material))
    (a0, a1), (b0, b1) = ENDS
    for k, (nm, z) in enumerate((("R_TrailTip01", a0), ("R_TrailBase01", a1), ("R_TrailTip02", b1), ("R_TrailBase02", b0))):
        o = 0xD0 + 32 * k
        struct.pack_into(">I", m, 0xC0 + 4 * k, o)
        struct.pack_into(">4fIHHIHH", m, o, *line(z), 5.0, name(nm), 0xFFFF, 3, 0, 0xFFFF, 0)
    struct.pack_into(">8I", m, 0x150, 0x30000, 0xD0, 4, 0, 0x80000, 0x180, 1, 0)
    struct.pack_into(">4I", m, 0x170, 0x20, 0, 0, 0)
    if len(names) > len(m) - 0x1D0:
        raise ValueError("no room for the names")
    m[0x1D0:0x1D0 + len(names)] = names
    lo, hi = [min(p[i] for p in place) for i in range(3)], [max(p[i] for p in place) for i in range(3)]
    for o in (0x30, 0x70):                                # how big it is, else it vanishes at the edge of the picture
        struct.pack_into(">7f", m, o, *lo, max(map(abs, lo + hi)) + 10, *(b - a for a, b in zip(lo, hi)))
    g = bytearray(mdg[:0x20] + d + mdg[tail:])
    struct.pack_into(">I", m, 0x184, 0x20 + len(d))
    for k in (8, 12):                                     # the shadow's two lists: their places in the file moved along
        struct.pack_into(">I", g, 0x20 + len(d) + k, u32(mdg, tail + k) + 0x20 + len(d) - tail)
    return bytes(m), pad(bytes(g), 32)


# ---------------------------------------------------------------- what the game knows about the weapon (global.model.bni)

class Bni:
    """A tree of settings: 16 bytes for each (how many values, child, its name, its first value), then the values, then the words."""
    def __init__(self, b):
        self.b, self.n = b, u32(b, 0x24)
        self.values, self.words = u32(b, 0x30) + 0x44, u32(b, 0x2C) + 0x44

    def word(self, i): return text(self.b, self.words + 4 * i)
    def node(self, i): return struct.unpack_from(">4H", self.b, 0x44 + 16 * i)
    def value(self, i): return struct.unpack_from(">H", self.b, self.values + 2 * i)[0]


def settings(b, weapon_name):
    """Two purple blades for this weapon: pieces of the file to look for in the game's memory, and what to put there."""
    t, out = Bni(b), []
    colour = name = None
    for i in range(1, t.n):
        count, _, nm, v = t.node(i)
        if count == 1 and t.word(nm) == "model" and t.word(t.value(v)) == weapon_name:
            top = i
            break
    else:
        raise ValueError("the weapon is not in the game's list")
    at = {}
    for i in range(top + 1, top + 7):
        at.setdefault(t.word(t.node(i)[2]), i)
    glow, blade = t.node(at["lightSaberGlowColor"])[3], at["bladeMatName"]
    find = {}                                             # words that are there already
    o = t.words
    while o < len(b) and len(find) < 4:
        w = text(b, o)
        if (o - t.words) % 4 == 0 and w in ("0.6", "0.25", "1.0", "2"):
            find.setdefault(w, (o - t.words) // 4)
        o += 4
    def change(o, new, before=0, after=0):                # with enough around it to be the only one
        old = b[o - before:o + len(new) + after]
        if b.count(old) != 1:
            raise ValueError("not the only one")
        out.append((old, b[o - before:o] + new + b[o + len(new):o + len(new) + after]))
    change(t.values + 2 * glow, struct.pack(">3H", *(find[x] for x in ("0.6", "0.25", "1.0"))), 12, 2)
    spare = "a001_PCJedi_UnleashedFX"                     # a leftover from another game of theirs: its place is long enough for a new word
    w = b.index(spare.encode() + b"\0")
    change(w, b"numBlades\0", 0, 14)
    change(0x44 + 16 * blade + 4, struct.pack(">H", (w - t.words) // 4), 4, 6)
    change(t.values + 2 * t.node(blade)[3], struct.pack(">H", find["2"]), 0, 14)
    return out


# ---------------------------------------------------------------- the pack

def pack(old, parts, drop):
    """A new pack of the same size: the parts keep the sizes and checksums of the ones they stand for in its table (the game
    compares those with the big archive and else throws the part away), but lie where there is room."""
    n, nl = struct.unpack_from("<II", old, 4)
    meta = struct.unpack_from("<I", old, 0x14)[0]
    ent, names = [struct.unpack_from("<5I", old, meta + 20 * i) for i in range(n)], old[meta + 20 * n:meta + 20 * n + nl]
    out, rows, at = bytearray(len(old)), [], (meta + 20 * n + nl + 127) & ~127
    out[:meta] = old[:meta]
    left = dict(parts)
    for nm, x, size, off, crc in sorted(ent, key=lambda e: e[3]):
        s = names[nm:names.index(b"\0", nm)].decode("latin1").lower()
        if s in drop:
            continue
        d = left.pop(s, None)
        if d is None:
            d = old[off:off + size]
        if len(d) > size:                                 # it reads as much as the table says
            raise ValueError("%s is too long: %d of %d" % (s, len(d), size))
        if at + len(d) > len(old):
            raise ValueError("the pack is full")
        out[at:at + len(d)] = d
        rows.append((nm, x, size, at, crc))
        at = (at + max(len(d), size if s not in parts else 0) + 63) & ~31
    if left:
        raise ValueError("not in the pack: %s" % ", ".join(left))
    order = {e[0]: i for i, e in enumerate(ent)}
    rows.sort(key=lambda e: order[e[0]])
    k = len(rows)                                         # fewer entries: the names move up, so the table stays in one piece
    struct.pack_into("<I", out, 4, k)
    for i, e in enumerate(rows):
        struct.pack_into("<5I", out, meta + 20 * i, *e)
    out[meta + 20 * k:meta + 20 * k + nl] = names
    return bytes(out), at


def make(files, out, say=print):
    r = Rkv(os.path.join(files, "data_wi.rkv"))
    ana, mag = Anim(r.get(ANA + ".anm"), r.get(ANA + ".ang")), Anim(r.get(MAG + ".anm"), r.get(MAG + ".ang"))
    his = Bbi(r.get(ANA + ".bbi"))
    spans = sorted([(0, 1)] + [(m["a"], m["z"]) for m in his.moves if m["name"] not in MOVES])
    bones, frames, off = merge(ana, mag, spans)
    nm = u32(mag.raw, 0x14)
    anm, ang = write_anim(bones, frames, mag.raw[nm:], len(ana.raw))
    bbi = write_bbi(his, changes(his, Bbi(r.get(MAG + ".bbi")), off))
    p = mag.by["z_A000_R_Prop1"]["head"]
    mdl, mdg = body(r.get(MAG + ".mdl"), p[:3]), r.get(MAG + ".mdg")
    say("moves %d + %d bytes (Anakin %d + %d), %d frames; list %d" % (len(anm), len(ang), len(r.get(ANA + ".anm")), len(r.get(ANA + ".ang")), frames, len(bbi)))
    wm, wg = r.get(WEAPON + ".mdl"), r.get(WEAPON + ".mdg")
    wm, wg = weapon(wm, wg, staff_line(mdl, mdg, p[:3]))
    packs = []
    for c in range(1, 6):
        who = ANA + (str(c) if c > 1 else "")
        if who.lower() + ".bpk" not in r.e:
            continue
        old = r.get(who + ".BPK")
        n, nl = struct.unpack_from("<II", old, 4)
        meta = struct.unpack_from("<I", old, 0x14)[0]
        names = [x.decode("latin1").lower() for x in old[meta + 20 * n:meta + 20 * n + nl].split(b"\0") if x]
        pick = lambda end: next(x for x in ((who + end).lower(), (ANA + end).lower()) if x in names)
        parts = {pick(".anm"): anm, pick(".ang"): ang, pick(".bbi"): bbi, pick(".mdl"): mdl, pick(".mdg"): mdg,
                 WEAPON.lower() + ".mdl": wm, WEAPON.lower() + ".mdg": wg}
        drop = {x for x in names if x.endswith("_n.tex")}
        new, used = pack(old, parts, drop)
        say("%s: %d of %d bytes used, without %s" % (who, used, len(old), ", ".join(sorted(drop))))
        packs.append((r.e[who.lower() + ".bpk"][0], new))
    with open(out + ".tmp", "wb") as f:                   # "MAGP", how many, then: place in the archive, size, the pack
        f.write(b"MAGP" + struct.pack("<I", len(packs)))
        for at, d in packs:
            f.write(struct.pack("<II", at, len(d)) + d)
        more = settings(r.get("global.model.bni"), WEAPON)
        # then: the place of the weapon's own file (whoever reads that wants Anakin's), how many changes in memory, each: length, old, new
        f.write(struct.pack("<II", r.e[WEAPON.lower() + ".mdl"][0], len(more)))
        for old, new in more:
            f.write(struct.pack("<I", len(old)) + old + new)
    os.replace(out + ".tmp", out)
    return len(packs)


if __name__ == "__main__":
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    make(os.path.join(base, "files"), os.path.join(base, "native_magnaguard.bin"))
