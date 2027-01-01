"""glm2wii.py - turns a saber hilt of Movie Duels (.glm and its picture) into a weapon of Lightsaber Duels (.mdl, .mdg, .tex).
Both are only read on this PC, and what comes out stays here. The game's own two-bladed saber (Asajj's) is the pattern: its two blades
are kept and moved to the ends of the new hilt.
  weapon(glm, mdl, mdg, picture, scale=2.48, blade=87.5) -> (mdl, mdg), and .hilt/.ends tell what was made
  picture(jpg or tga bytes, ffmpeg, size=256) -> .tex"""
import math, struct, subprocess
from collections import defaultdict

def cstr(b): return b[:b.index(b"\0")].decode("latin1")


def load_model(b):
    if b[:4] != b"2LGM" or struct.unpack_from("<i", b, 4)[0] != 6: raise ValueError("not a .glm model")
    anim, bones, lods, at, n, tree, end = struct.unpack_from("<7i", b, 136)
    info, o = [], tree
    for _ in range(n):
        name, flags, shader = cstr(b[o:o + 64]), struct.unpack_from("<I", b, o + 64)[0], cstr(b[o + 68:o + 132])
        si, parent, kids = struct.unpack_from("<3i", b, o + 132)
        info.append((name, flags, shader)); o += 144 + 4 * kids
    out, base = [], at + 4
    for i in range(n):                                    # the first, finest set
        s = base + struct.unpack_from("<i", b, base + 4 * i)[0]
        _, which, _, nv, ov, nt, ot, nb, ob, _ = struct.unpack_from("<10i", b, s)
        v = [struct.unpack_from("<6f", b, s + ov + 32 * k) for k in range(nv)]
        uv = [struct.unpack_from("<2f", b, s + ov + 32 * nv + 8 * k) for k in range(nv)]
        tri = [struct.unpack_from("<3i", b, s + ot + 12 * k) for k in range(nt)]
        name, flags, shader = info[which]
        out.append(dict(name=name, flags=flags, shader=shader, normal=[x[:3] for x in v], place=[x[3:] for x in v], uv=uv, tri=tri))
    return out


SCALE = 2.48                                              # Anakin's hilt: 28.2 long in the game, 11.4 in Movie Duels
u32 = lambda b, o: struct.unpack_from(">I", b, o)[0]
full = lambda b: bytes(b) + bytes(-len(b) % 32)


def strips(tris):
    """Triangles -> long strips (GX: every second triangle of a strip is turned round)."""
    left, by = set(range(len(tris))), defaultdict(list)
    for i, t in enumerate(tris):
        for k in range(3): by[t[k], t[(k + 1) % 3]].append(i)
    def grow(i, r, take):
        t = tris[i]; s, used = [t[r], t[(r + 1) % 3], t[(r + 2) % 3]], {i}
        while True:
            a, b = s[-2], s[-1]
            edge = (b, a) if len(s) % 2 else (a, b)       # the next triangle has this side
            n = next((j for j in by[edge] if j in left and j not in used), None)
            if n is None: break
            used.add(n); q = tris[n]; s.append(next(q[(k + 2) % 3] for k in range(3) if (q[k], q[(k + 1) % 3]) == edge))
        if take: left.difference_update(used)
        return s
    out = []
    while left:
        i = min(left)
        best = max(range(3), key=lambda r: len(grow(i, r, False)))
        out.append(grow(i, best, True))
    return out


def list_of(parts, scale, mid, flip):
    """The visible parts as one drawing list: header and the four blocks (drawing list, colours, places, texture places)."""
    place, uv, corners, tris = {}, {}, {}, []
    num = lambda d, k: d.setdefault(k, len(d))
    for p in parts:
        c = []
        for q, n, t in zip(p["place"], p["normal"], p["uv"]):
            l = math.sqrt(sum(x * x for x in n)) or 1
            q = tuple(struct.unpack(">f", struct.pack(">f", (x - m) * scale))[0] for x, m in zip(q, mid))
            c.append(num(corners, (num(place, q), tuple(round(64 * x / l) for x in n), num(uv, tuple(max(-32768, min(32767, round(4096 * x))) for x in t)))))
        for a, b, d in p["tri"]:
            t = (c[a], c[d], c[b]) if flip else (c[a], c[b], c[d])
            if len(set(t)) == 3: tris.append(t)
    corner, st, dl = list(corners), strips(tris), bytearray()
    if len(place) > 65535 or len(uv) > 65535: raise ValueError("too many points")
    for s in st:
        dl += struct.pack(">BH", 0x98, len(s))
        for i in s: (a, n, t) = corner[i]; dl += struct.pack(">HbbbHH", a, *n, 0, t)
    blocks = [full(dl + b"\0"), full(b"\xff" * 4), full(b"".join(struct.pack(">3f", *p) for p in place)), full(b"".join(struct.pack(">2h", *t) for t in uv))]
    n = sum(map(len, st))
    return struct.pack(">HHHHHHI4I", n, n - 2 * len(st), 2, len(st), 0xFFFF, 1, 0, *map(len, blocks)) + b"".join(blocks), list(place), (n, n - 2 * len(st), 2, len(st)), len(tris)


def part(g, o):
    h, at, out = struct.unpack_from(">HHHHHHI4I", g, o), o + 32, []
    for n in h[7:]: out.append(g[at:at + n]); at += n
    return h, out


def used(d):
    """How many places a drawing list uses (the block behind it is filled up with zeros)."""
    top, p = 0, 0
    while p + 3 <= len(d) and d[p] == 0x98:
        n = struct.unpack_from(">H", d, p + 1)[0]
        top = max([top] + [struct.unpack_from(">H", d, p + 3 + 9 * i)[0] + 1 for i in range(n)]); p += 3 + 9 * n
    return top


def weapon(model, mdl, mdg, name, scale=SCALE, blade=87.5, room=1.5):
    """`name`: the picture's name. The middle of the hilt becomes the place where the hand holds it."""
    all_ = load_model(model)
    seen = [p for p in all_ if not p["flags"] & 1 and p["tri"]]
    tags = [p for p in all_ if p["name"].startswith("*blade")]
    if len(tags) != 2: raise ValueError("a hilt with two blades was expected")
    ends = [p["place"][2] for p in tags]                # the third corner of a blade marker is where the blade starts
    ends.sort(key=lambda p: p[2])
    mid = tuple((a + b) / 2 for a, b in zip(*ends))
    low, high = ((e[2] - mid[2]) * scale for e in ends)
    if struct.unpack_from(">6H", mdl, 4) != (3, 2, 0, 4, 2, 3) or len(mdl) != 784: raise ValueError("another weapon than expected")
    subs, tab = u32(mdl, 0x50), u32(mdl, 0x68)
    lists = [u32(mdl, tab + 4 * i) for i in range(6)]     # for each surface: where each part's list is
    if lists[:2] != [0, 0] or lists[5]: raise ValueError("another weapon than expected")
    out, at, where, total, boxes = bytearray(mdg[:32]), 0, [], [0] * 4, []
    for k, start in ((0, low + room), (1, high - room)):  # the game's own blades, each to its end of the hilt
        h, b = part(mdg, lists[3 + k])
        p = [struct.unpack_from(">3f", b[2], 12 * i) for i in range(used(b[0]))]
        cx, cy = ((min(q[i] for q in p) + max(q[i] for q in p)) / 2 for i in (0, 1))
        z = max(q[2] for q in p) if k == 0 else min(q[2] for q in p)
        p = [(x - cx, y - cy, w - z + start) for x, y, w in p]
        where.append(len(out)); boxes.append(p)
        out += mdg[lists[3 + k]:lists[3 + k] + 32] + b[0] + b[1] + full(b"".join(struct.pack(">3f", *q) for q in p)) + b[3]
        total = [x + y for x, y in zip(total, h[:4])]
    d, p, count, tris = list_of(seen, scale, mid, FLIP)
    hilt = len(out); out += d; boxes.append(p); total = [x + y for x, y in zip(total, count)]
    m = bytearray(mdl)
    size = lambda p: ([min(q[i] for q in p) for i in range(3)], [max(q[i] for q in p) for i in range(3)])
    def box(o, p):
        lo, hi = size(p); c = [(a + b) / 2 for a, b in zip(lo, hi)]
        struct.pack_into(">7f", m, o, *lo, max(math.dist(c, q) for q in p), *(b - a for a, b in zip(lo, hi)))
    box(0x30, sum(boxes, []))
    for i, p in enumerate(boxes): box(subs + 64 * i, p)
    struct.pack_into(">H", m, 12, 1)                      # no list for a shadow of its own
    struct.pack_into(">2I2H", m, 0x14, total[0], total[1], total[2], total[3])
    struct.pack_into(">6I", m, tab, 0, 0, hilt, where[0], where[1], 0)
    m[0x1F0:0x200] = bytes(16); m[0x220:0x228] = bytes(8)
    old, new = b"W_AsajjSaberHilt_C\0", name.encode() + b"\0"
    if len(new) > len(old) or m.count(old) != 1: raise ValueError("the picture's name is too long")
    i = m.index(old); m[i:i + len(old)] = new.ljust(len(old), b"\0")
    for nm, z in (("R_TrailBase00", low), ("R_TrailTip00", low - blade), ("R_TrailBase01", high), ("R_TrailTip01", high + blade)):
        s = m.index(nm.encode() + b"\0")
        o = next(u32(m, u32(m, 0x58) + 4 * k) for k in range(4) if u32(m, u32(m, u32(m, 0x58) + 4 * k) + 16) == s)
        struct.pack_into(">3f", m, o, 0, 0, z)
    for nm in (b"M_Blade00\0", b"R_TrailBase00\0", b"R_TrailTip00\0"):   # a weapon that is held by itself counts its blades from 1
        if m.count(nm) != 1: raise ValueError("another weapon than expected")
        i = m.index(nm); m[i:i + len(nm)] = nm[:-2] + b"2\0"
    return bytes(m), full(out), dict(triangles=tris, corners=count[0], strips=count[3], places=len(p), ends=(low, high))


FLIP = True                                               # the front of a triangle is the other way round in the game


def blocks(px, w, h):
    """4x4 points in 8 bytes, 8x8 at a time; px: bytes r g b."""
    out = bytearray()
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            for q in range(4):
                p = []
                for k in range(16):
                    o = 3 * (min(h - 1, y + (q >> 1) * 4 + k // 4) * w + min(w - 1, x + (q & 1) * 4 + k % 4)); p.append(px[o:o + 3])
                lum = [2 * c[0] + 5 * c[1] + c[2] for c in p]
                a, b = p[lum.index(max(lum))], p[lum.index(min(lum))]
                i, j = (c[0] >> 3 << 11 | c[1] >> 2 << 5 | c[2] >> 3 for c in (a, b))
                if i < j: i, j, a, b = j, i, b, a
                bits = 0
                if i != j:
                    pal = [a, b, [(2 * s + t) // 3 for s, t in zip(a, b)], [(s + 2 * t) // 3 for s, t in zip(a, b)]]
                    for c in p: bits = bits << 2 | min(range(4), key=lambda k: sum((s - t) ** 2 for s, t in zip(pal[k], c)))
                out += struct.pack(">HHI", i, j, bits)
    return bytes(out)


def picture(data, ffmpeg="ffmpeg", size=256):
    """Any picture ffmpeg can read -> the game's kind, with its smaller copies."""
    out, w, small = b"", size, -1
    while w >= 8:
        px = subprocess.run([ffmpeg, "-v", "error", "-i", "-", "-vf", "scale=%d:%d:flags=area" % (w, w), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            input=data, stdout=subprocess.PIPE, check=True).stdout
        if len(px) != 3 * w * w: raise ValueError("the picture could not be read")
        out += blocks(px, w, w); w //= 2; small += 1
    return struct.pack(">8I", 0x4C, size, size, len(out), 0, small << 16, 0, 0) + out
