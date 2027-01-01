"""One more place to fight, for the same download as roster.py: the Emperor's throne room on the Death Star, the duel arena of The Force Unleashed.
It is put together on your PC from two of your own Wii discs: the room, what one can stand on and its surfaces from The Force Unleashed (only
read), the camera, the sounds and the stars from this game. Nothing of either game is in here, and what comes out stays on your PC.

Everything that makes a place in Lightsaber Duels is in files (levels.ini, a pack for the surroundings, one for the place, levelselect.ui), and the
game makes room for as many places as the list has. So this is a new line in the list and nothing is lost. Only its name on the screen is
no file's business here: rt_roster in dol2c.py says it (see SAYS). add(..., instead="RH") puts the room in the place of another one."""
import math, re, struct
import magnaguard as M
from magnaguard import u32

CODE, ROOM, SOLID, CELLS = "DS", "DM_RDE_001", "DM_RDE_C", "Q6_Portal"
ENV, SET, PORTAL, SKY = "DS_Chunk_Env", "DS_Chunk_SetA", "DS_Portal", "TU_StarField"
SAYS = {"TEXT_LEVEL_DS": "Death Star", "TEXT_INFO_MULTIPLAYER_DS": "The Emperor's throne room, high above the reactor shaft."}
LIKE = "RH"                                               # the place whose list entry, camera, starts and sounds are the pattern
PICTURE_OF = {"RDE_002_Light": "RDE_002", "RDE_005_Double": "RDE_005"}     # surfaces without a picture of their own name
BOTH = ("RDE_005_Double",)                                # ... and one that is seen from both sides
THERE = (0.0, 110.0, -1950.0)                             # the middle of the fight: the wide floor before the shaft
HALL = (1325.0, -3625.0)                                  # how wide (to each side) and how deep that floor is
SHAFT = 1040.0                                            # so far from the middle of the room its edge is
MUSIC = "VB_Music"
# What stands in the room, only to look at: (thing, place, turned by). The list may be empty.
THINGS = [("P9107_EmperorChair", (0.46, 522.83, 3784.57), 0.0), ("P0039_ImpControlPanel", (-753.40, 417.46, 2764.51), 0.0), ("P0039_ImpControlPanel", (753.36, 417.46, 2763.89), 0.0),
          ("P0197_TC_Pillar02", (-3338.24, 522.83, 649.64), math.pi), ("P0197_TC_Pillar02", (-3340.45, 522.83, -647.56), math.pi),
          ("P0197_TC_Pillar02", (3334.32, 522.83, 650.93), 0.0), ("P0197_TC_Pillar02", (3338.85, 522.83, -649.01), 0.0)]
DRAWN_AS = {"ImpPanel01Overlay": "P_ImpControlPanel"}     # a surface of theirs that is only another shine on this picture


# ---------------------------------------------------------------- lists of settings: a whole file from [(name, values, children or None)]; "[Name]" is a section

def tree(b):
    g = M.Bni(b)
    def run(i):
        out = []
        while i < g.n and g.node(i)[0] != 0xFFFF:
            count, sect, key, at = g.node(i)
            child = struct.unpack_from(">H", b, 0x44 + 16 * i + 8)[0]
            if sect != 0xFFFF and key != 0xFFFF: raise ValueError("a section on another one")
            name = "[%s]" % g.word(sect) if sect != 0xFFFF else g.word(key)
            only = struct.unpack_from(">H", b, 0x44 + 16 * i + 10)[0]      # some hold on one console only ("WI", "PC"): it goes along behind the name
            if only != 0xFFFF: name += "\0" + g.word(only)
            out.append((name, [g.word(g.value(at + k)) for k in range(count)], run(child) if child != 0xFFFF else None))
            i += 1
        return out
    return run(0)


def packed(top, like):
    nodes, vals, words, text = [], [], {}, bytearray()
    def word(w):
        if w not in words:
            text.extend(b"\0" * (-len(text) % 4))
            words[w] = len(text) // 4
            text.extend(w.encode("latin1") + b"\0")
        return words[w]
    def put(kids):
        at = len(nodes)
        nodes.extend([None] * len(kids) + [struct.pack(">H", 0xFFFF) + bytes(14)])
        for k, (name, values, more) in enumerate(kids):
            first = len(vals) if values else 0
            vals.extend(word(v) for v in values)
            name, _, only = name.partition("\0")
            sect = name.startswith("[")
            w = word(name.strip("[]"))
            nodes[at + k] = (len(values), w if sect else 0xFFFF, 0xFFFF if sect else w, first, put(more) if more is not None else 0xFFFF, word(only) if only else 0xFFFF)
        return at
    put(top)
    if max(len(nodes), len(vals), len(text) // 4) > 65000: raise ValueError("too many settings")
    names = [n[1:-1] for n, _, _ in top] if top[0][0].startswith("[") else []
    find = [0xFFFF] * (len(names) * 4 // 3)               # the game looks sections up by a sum of their letters ...
    for i, n in enumerate(names):
        s = 0
        for c in n.encode("latin1"): s = s * 17 + (c | 0x20) & 0xFFFFFFFF
        s %= len(find)
        while find[s] != 0xFFFF: s = (s + 1) % len(find)
        find[s] = i
    order = sorted(range(len(names)), key=lambda i: names[i].lower())      # ... or in a sorted list
    body = b"".join(n if isinstance(n, bytes) else struct.pack(">6H", *n) + bytes(4) for n in nodes)
    v = struct.pack(">%dH" % len(vals), *vals)
    t = bytes(text) + b"\0" * (len(text) & 1)
    a, w = len(body), len(body) + len(v)
    t1 = w + len(t)
    t2 = t1 + 2 * len(find)
    head = bytearray(like[:0x44])
    struct.pack_into(">8I", head, 0x24, len(nodes), t2 + 2 * len(order), w, a, t1, len(find), t2, len(order))
    return bytes(head) + body + v + t + struct.pack(">%dH" % len(find), *find) + struct.pack(">%dH" % len(order), *order)


def got(kids, name): return next(v for k, v, _ in kids if k.lower() == name.lower())
def sett(kids, **new):
    """The settings with other values: name=[...]; what isn't there yet comes last."""
    new = {k.lower(): (k, v) for k, v in new.items()}
    out = [(k, new.pop(k.lower())[1], c) if k.lower() in new else (k, v, c) for k, v, c in kids]
    return out + [(k, v, None) for k, v in new.values()]
def nums(v): return ["%.3f" % x for x in v]


# ---------------------------------------------------------------- the room: the other game draws walls as this one does

def pad(b): return b + bytes(-len(b) % 32)


def twice(h, dl):
    """A drawing list that shows both sides: every strip once more, begun with its first corner twice (that turns it round)."""
    wide, at, out, n_all = {0x98: 9, 0x9A: 15}, 0, bytearray(), 0
    while at < len(dl) and dl[at] in wide:
        w, n = wide[dl[at]], struct.unpack_from(">H", dl, at + 1)[0]
        whole = dl[at + 3:at + 3 + w * n]
        out += dl[at:at + 3] + whole + struct.pack(">BH", dl[at], n + 1) + whole[:w] + whole
        n_all += 2 * n + 1
        at += 3 + w * n
    return [2 * h[0], 2 * h[1], n_all - 2 * h[0], 2 * h[3]] + list(h[4:6]), pad(bytes(out))


def still(a, g, both=()):
    """The .mdl and .mdg without the list of moving pieces (all of them stand still; no place in this game has one)."""
    a, new = bytearray(a), bytearray(g[:32])
    ob, mt, tab, mats = *struct.unpack_from(">2H", a, 4), u32(a, 0x68), u32(a, 0x54)
    struct.pack_into(">H", a, 8, 0)
    struct.pack_into(">I", a, 0x5C, 0)
    for i in range(ob * mt):
        o = u32(a, tab + 4 * i)
        if not 0 < o < len(g): continue
        h, bl = M.part(g, o)
        if h[4] != 0xFFFF: raise ValueError("a wall that moves")
        six = list(h[:6])
        if M.text(a, u32(a, mats + 4 * (i // ob))) in both: six, bl[0] = twice(six, bl[0])
        struct.pack_into(">I", a, tab + 4 * i, len(new))
        new += struct.pack(">6HI4I", *six, 0, *map(len, bl)) + b"".join(bl)
    return bytes(a), bytes(new)


def standing(a, g, spot, turn, there, dim=0.4):
    """A thing of the other game as a piece of the room: carried to its spot. Surfaces without a picture (there: is there one?) are left out: they were
    its shine and what one can touch. Its colours are the full ones, for a lamp of its own; in here it is darker."""
    a, g = bytearray(a), bytearray(g)
    c, s = math.cos(turn), math.sin(turn)
    def way(x, y, z): return x * c + z * s + spot[0], y + spot[1], z * c - x * s + spot[2]
    ob, mt, tab, mats = *struct.unpack_from(">2H", a, 4), u32(a, 0x68), u32(a, 0x54)
    names = [DRAWN_AS.get(m, m) for m in materials(a)]
    good = next(i for i, m in enumerate(names) if there(m))
    low, high = [1e9] * 3, [-1e9] * 3
    for i in range(ob * mt):
        o = u32(a, tab + 4 * i)
        if not 0 < o < len(g): continue
        if not there(names[i // ob]):
            struct.pack_into(">I", a, tab + 4 * i, 0)
            continue
        h, (dl, co, po, _) = M.part(g, o)
        if h[4] != 0xFFFF: raise ValueError("a thing that moves")
        used = {struct.unpack_from(">H", dl, q)[0] for q in corners(dl)}
        at = o + 32 + len(dl)
        for k in range(0, len(co) - 3, 4): g[at + k:at + k + 3] = bytes(int(x * dim) for x in co[k:k + 3])
        at += len(co)
        for k in used:
            p = way(*struct.unpack_from(">3f", po, 12 * k))
            struct.pack_into(">3f", g, at + 12 * k, *p)
            low, high = [min(x, y) for x, y in zip(low, p)], [max(x, y) for x, y in zip(high, p)]
    for i, m in enumerate(names):
        struct.pack_into(">I", a, mats + 4 * i, u32(a, mats + 4 * (materials(a).index(m) if there(m) else good)))
    size = [y - x for x, y in zip(low, high)]
    around = struct.pack(">7f", *low, math.sqrt(sum(x * x for x in size)) / 2, *size)     # how big it is: for the whole and for each piece
    a[0x30:0x4C] = around
    for i in range(ob): a[0x70 + 64 * i:0x8C + 64 * i] = around
    return still(bytes(a), bytes(g))


def corners(dl):
    """Where in a drawing list the corners are."""
    at, wide = 0, {0x98: 9, 0x9A: 15}
    while at < len(dl) and dl[at] in wide:
        w, n = wide[dl[at]], struct.unpack_from(">H", dl, at + 1)[0]
        yield from range(at + 3, at + 3 + w * n, w)
        at += 3 + w * n


SHADE = bytes((0x2C, 0x2B, 0x38, 0xFF))                   # the floor's own light, as in the other game's room: it falls on who stands there
GROUND = ["CM_METAL", "CM_WORLDOUTWALL", "CM_WORLDOUTFLOOR", "CM_CAMERANOCOLLIDE"]      # this game's own names: a floor or wall; who is thrown through
                                                          # or onto it is out; what stops fighters but not the camera


def touched(b):
    """The triangles of a .cgr: [(three places, number of the surface)]."""
    grid, tri, ver = struct.unpack_from(">3I", b, 0xC4)
    tri, ver, seen_, out = 0xD0 + tri, 0xD0 + tri + ver, set(), []
    for c in range(math.prod(struct.unpack_from(">3I", b, 4))):
        first, n = struct.unpack_from(">2H", b, 0xD0 + grid + 4 * c)
        for i in range(first, first + n):
            *v, w = struct.unpack_from(">4H", b, tri + 14 * i + 6)
            if (*v, w >> 8) in seen_: continue
            seen_.add((*v, w >> 8))
            out.append(([struct.unpack_from(">3f", b, ver + 16 * k) for k in v], w >> 8))
    return out


def ground(tris, names, like, cell=300.0):
    """A .cgr from triangles: the space is cut into boxes, and each box has a list of what is in it."""
    places, corner = [], {}
    def at(p):
        if p not in corner:
            corner[p] = len(places)
            places.append(p)
        return corner[p]
    tris = [([at(struct.unpack(">3f", struct.pack(">3f", *p))) for p in t], m) for t, m in tris]
    low = [min(p[k] for p in places) - 0.01 for k in range(3)]
    high = [max(p[k] for p in places) + 0.01 for k in range(3)]
    count = [max(1, round((h - l) / cell)) for l, h in zip(low, high)]
    size = [(h - l) / n for l, h, n in zip(low, high, count)]
    boxes = [[] for _ in range(math.prod(count))]
    for v, m in tris:
        p, q, r_ = (places[i] for i in v)
        d, e = [y - x for x, y in zip(p, q)], [y - x for x, y in zip(p, r_)]
        n = [abs(d[1] * e[2] - d[2] * e[1]), abs(d[2] * e[0] - d[0] * e[2]), abs(d[0] * e[1] - d[1] * e[0])]
        if max(n) < 1e-6: continue
        way = n.index(max(n))                             # where it looks most
        a = [(min(x) - l) / s for x, l, s in zip(zip(p, q, r_), low, size)]
        z = [(max(x) - l) / s for x, l, s in zip(zip(p, q, r_), low, size)]
        first, last = [[min(max(int(x), 0), c - 1) for x, c in zip(y, count)] for y in (a, z)]
        for y in range(first[1], last[1] + 1):
            for w in range(first[2], last[2] + 1):
                for x in range(first[0], last[0] + 1):
                    here = (x, y, w)
                    near = bytes(int(min(max(b - c, 0), 1) * 255) for side in (a, z) for b, c in zip(side, here))
                    old = sum(16 << k for k in range(3) if here[k] > first[k])       # it was in a box before this one
                    boxes[x + count[0] * (w + count[2] * y)].append(near + struct.pack(">4H", *v, m << 8 | old | way))
    total = sum(map(len, boxes))
    if total > 65535 or len(places) > 65535 or len(names) > 32: raise ValueError("too much floor")
    full = lambda b: b + b"X" * (-len(b) % 16)
    grid, n = bytearray(), 0
    for b in boxes:
        grid += struct.pack(">2H", n, len(b))
        n += len(b)
    grid = full(bytes(grid))
    lists = full(b"".join(x for b in boxes for x in b))
    spots = b"".join(struct.pack(">3f", *p) + SHADE for p in places)
    head = bytearray(like[:0xD0])
    struct.pack_into(">3I", head, 4, *count)
    for o, v in ((0x10, size), (0x20, low), (0x30, high)): struct.pack_into(">3f", head, o, *v)
    struct.pack_into(">I", head, 0x40, len(names))
    for i in range(32): struct.pack_into(">I", head, 0x44 + 4 * i, len(spots) + 32 * i)
    struct.pack_into(">3I", head, 0xC4, 0, len(grid), len(lists))
    return pad(bytes(head) + grid + lists + spots + b"".join(x.encode().ljust(32, b"\0") for x in names) + bytes(32 * (32 - len(names))))


def solid(a, cgr, like):
    """What one can stand on and run into. In the other game one fights around the shaft, with a wall nobody sees before the hall. Here that wall
    is open to the hall, and the hall has a floor and walls. Who is thrown into the shaft is out."""
    tris = []
    for t, _ in touched(cgr):
        tall = max(p[1] for p in t) - min(p[1] for p in t) > 2500
        if max(p[1] for p in t) < 60: continue            # deep in the shaft, and the ring's underside: the game would stand the fighters on that one
        if tall and max(p[2] for p in t) < -900: continue                                                # the wall before the hall
        tris.append((t, 3 if tall else 0))
    def four(p, q, r_, s, m): tris.extend([((p, q, r_), m), ((p, r_, s), m)])
    def wall(x0, z0, x1, z1, y0, y1, m): four((x0, y0, z0), (x0, y1, z0), (x1, y1, z1), (x1, y0, z1), m)
    x, z = HALL
    y = THERE[1]
    four((-x, y, z), (x, y, z), (x, y, -1300.0), (-x, y, -1300.0), 0)
    line = [(1114.0, -933.0), (x, -1340.0), (x, z), (-x, z), (-x, -1340.0), (-1114.0, -933.0)]
    for (x0, z0), (x1, z1) in zip(line, line[1:]): wall(x1, z1, x0, z0, 62.0, 3160.0, 3)
    ring = [(SHAFT * math.cos(k * math.pi / 12), SHAFT * math.sin(k * math.pi / 12)) for k in range(24)]
    for (x0, z0), (x1, z1) in zip(ring, ring[1:] + ring[:1]):
        wall(x1, z1, x0, z0, 60.0, 1700.0, 1)
        tris.append((((0.0, -300.0, 0.0), (x0, -300.0, z0), (x1, -300.0, z1)), 2))
    a = bytearray(a)
    mt, mats = struct.unpack_from(">H", a, 6)[0], u32(a, 0x54)
    at = min(u32(a, mats + 4 * i) for i in range(mt))
    if at + sum(len(n) + 1 for n in GROUND) > max(u32(a, mats + 4 * i) for i in range(mt)): raise ValueError("no room for the names")
    where = []
    for n in GROUND:
        where.append(at)
        a[at:at + len(n) + 1] = n.encode() + b"\0"
        at += len(n) + 1
    for i in range(mt): struct.pack_into(">I", a, mats + 4 * i, where[i if i < len(where) else 0])
    return bytes(a), ground(tris, GROUND, like)


def materials(a): return [M.text(a, u32(a, u32(a, 0x54) + 4 * i)) for i in range(struct.unpack_from(">H", a, 6)[0])]


# ---------------------------------------------------------------- where one may go: two cells, the room can be seen from both

def cells(like, rooms, sky):
    """The game's own file for a place with these two cells (it is in both archives), with our names in it."""
    n = struct.unpack_from("<I", like, 0x298)[0]
    tail = 0x29C + n
    if struct.unpack_from("<I", like, tail)[0] != 2 or like[0x29C:0x2A4] != b"Q5_Nav01": raise ValueError("another list of cells than expected")
    names, where = bytearray(like[0x29C:0x2B4]), {}
    for w in ["Room", "Chunk_00"] + rooms + ["Outside", sky]:
        where[w] = len(names)
        names += w.encode() + b"\0"
        names += bytes(-len(names) % 4)
    head = bytearray(like[:0x298])
    struct.pack_into("<I", head, 36, len(rooms) + 1)
    zones = struct.pack("<I4fI2I2H3I", 2, 0, 0, 0, 0, 0, where["Room"], where["Chunk_00"], len(rooms), 2, 0, 1, 0)
    zones += struct.pack("<%dI" % len(rooms), *(where[x] for x in rooms)) + struct.pack("<3I", 1, 0, 1)
    zones += struct.pack("<4fI2I2H3I", 0, 0, 0, 0, 0, where["Outside"], 0xFFFFFFFF, 1, 0, 0, 0, 2) + struct.pack("<I", where[sky])
    return bytes(head) + struct.pack("<I", len(names)) + bytes(names) + zones + like[tail + 0x70:]


# ---------------------------------------------------------------- starts, camera, sounds

def surroundings(like):
    """The pattern's own, turned by a quarter and carried to the new place: so the camera looks at the throne."""
    old = tree(like)
    start = {got(k, "ID")[0]: [float(x) for x in got(k, "pos")] for n, _, k in old if n == "[DuelModeSpawnProp]"}
    mid = [(a + b) / 2 for a, b in zip(start["170"], start["193"])]
    def carried(v):
        x, y, z = (float(c) - m for c, m in zip(v, mid))
        return nums((THERE[0] - z, THERE[1] + 4.6 + y, THERE[2] + x))
    def moved(kids):
        out = []
        for k, v, c in kids:
            if k in ("pos", "cameraSource", "cameraTarget"): v = carried(v)
            out.append((k, v, moved(c) if c is not None else None))
        return out
    top = []
    for name, v, kids in old:
        who = got(kids, "ID")[-1]
        if who.startswith(("JPTU_", "TU_YWing")): continue
        kids = moved(kids)
        if name in ("[DuelModeSpawnProp]", "[HelperProp]"):
            kids = sett(kids, rot=nums((0, (float(got(kids, "rot")[1]) + math.pi / 2) % (2 * math.pi), 0)))
        if name == "[DMManager]": kids = sett(kids, DeathAltitude=["-3000.000"])
        if name == "[ReverbBoxProp]": kids = [(k, x, sett(c, pos=nums((0, 500, 0)), scale=nums((12000, 8000, 12000))) if k == "box" else c) for k, x, c in kids]
        if name == "[WarpPoint]":
            kids = [(k, x, [(a, b, sett(c, ScriptCommand=["music_play " + MUSIC]) if "music_play" in got(c, "ScriptCommand")[0] else c) for a, b, c in kid] if k == "OnWarp" else kid) for k, x, kid in kids]
        top.append((name, v, kids))
    return packed(top, like)


def place(like):
    spot = nums((THERE[0], THERE[1] + 5, THERE[2]))
    return packed([("[HelperProp]", [], [("pos", spot, None), ("rot", nums((0, 0, 0)), None), ("ID", ["0", "none"], None)])], like)


def lights(like):
    """The fighters' light: cold from above, and some from the big windows behind."""
    def sun(colour, pos, way):
        n = math.sqrt(sum(c * c for c in way))
        return ("[DirectionalLight]", [], [("color", nums(colour), None), ("pos", nums(pos), None), ("dir", nums(c / n for c in way), None), ("rangeStart", ["9000.0"], None),
                                           ("range", ["12000.0"], None), ("hotspot", ["6000.0"], None), ("falloff", ["9000.0"], None)])
    return packed([sun((0.70, 0.75, 0.95), (-1500, 4000, -4500), (0.35, -1.0, 0.45)), sun((0.20, 0.26, 0.42), (0, 1500, 4500), (0, -0.2, -1.0))], like)


def level(old, rooms, code=CODE):
    """A line for the list of places, like the pattern's."""
    kids = sett(old, primaryChunks=[ENV, SET], WorldDataFolderName=["DS_ThroneRoom"], envChunk=[ENV], PathFindingFile=[PORTAL], Music=[MUSIC])
    kids = [k for k in kids if k[0] != "chunk" and not k[0].startswith("lights.")]     # (its light comes on top of lights(): too bright)
    kids.append(("chunk", [ENV], [("envDome", [SKY], None), ("chunkGroup", ["World"], None)]))
    kids.append(("chunk", [SET], [("ground", [SOLID], None)] + [("overlay", [n] + ([str(i)] if i else []), None) for i, n in enumerate(rooms)]))
    kids.append(("chunk", ["DS_Chunk_Sire"], [("chunkGroup", ["level"], None), ("overlay", [PORTAL], None)]))
    return ("level", [code], kids)


def listed(b, rooms, instead):
    top = tree(b)
    if packed(top, b)[:0x24] != b[:0x24] or tree(packed(top, b)) != top: raise ValueError("the list of places can't be read")
    is_ = lambda n, c: n[0] == "level" and n[1] and n[1][0].upper() == c.upper()
    old = next(n for n in top if is_(n, LIKE))
    if instead:
        if not any(is_(n, instead) for n in top): raise ValueError("no place with the name " + instead)
        return packed([level(old[2], rooms, n[1][0]) if is_(n, instead) else n for n in top], b)
    return packed(top + [level(old[2], rooms)], b)        # last: so none of the others gets another number


def chosen(g):
    """One more place in the free play list, behind the pattern's: open from the beginning, like the pattern."""
    like = [i for i in range(g.n) if g.key(i) == "script" and g.all(i) and "setleveltoload %s;" % LIKE.lower() in g.all(i)[0].lower() and "freeplaylevelselectscreen" in g.all(i)[0].lower()]
    if len(like) != 1: raise ValueError("the free play list isn't as expected")
    def over(i):                                          # the setting whose children are the list with number i in it
        while i and g.node(i - 1)[0] != 0xFFFF: i -= 1
        up = [k for k in range(g.n) if g.node(k)[0] != 0xFFFF and g.child(k) == i]
        if len(up) != 1: raise ValueError("the free play list isn't as expected")
        return i, up[0]
    act = over(like[0])[1]
    info = over(act)[1]
    first, screen = over(info)
    s = "setleveltoload %s; ui_setimagematerial freeplaylevelSelectScreen levelImage ui_level_%s_CA; ui_settextstringtoken freeplaylevelSelectScreen LevelName TEXT_LEVEL_%s; ui_settextstringtoken freeplaylevelSelectScreen LevelDesc TEXT_INFO_MULTIPLAYER_%s;" % (CODE.lower(), CODE.lower(), CODE, CODE)
    script = g.put([g.setting("script", [s])])
    mine = g.put([g.nodes[k] if g.key(k).lower() != "onactivate" else g.nodes[k][:8] + struct.pack(">H", script) + g.nodes[k][10:] for k in g.run(over(act)[0])])
    all_ = g.run(first)
    new = [n for i in all_ for n in ([g.nodes[i]] + ([g.nodes[i][:8] + struct.pack(">H", mine) + g.nodes[i][10:]] if i == info else []))]
    at = g.put(new)
    g.nodes[screen] = g.nodes[screen][:8] + struct.pack(">H", at) + g.nodes[screen][10:]
    # its picture is held ready like the others
    pic = next(i for i in range(g.n) if g.key(i) == "id" and g.all(i) == ["image_b3"])
    first, image = over(pic)
    one = g.put(g.changed(g.run(first), id=["image_ds"], texture=["UI_Level_%s_CA" % CODE]))
    head, held = over(image)
    new = [n for i in g.run(head) for n in ([g.nodes[i]] + ([g.nodes[i][:8] + struct.pack(">H", one) + g.nodes[i][10:]] if i == image else []))]
    at = g.put(new)
    g.nodes[held] = g.nodes[held][:8] + struct.pack(">H", at) + g.nodes[held][10:]


# ---------------------------------------------------------------- its picture for the list: the room itself, in the frame of the others

def seen(models, eye, to, w, h, fov=62.0, light=2.1):
    """What one sees from eye: [(mdl, mdg, picture for a material)] -> w x h colours."""
    dot = lambda a, b: a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    f = [b - a for a, b in zip(eye, to)]
    n = math.sqrt(dot(f, f)); f = [c / n for c in f]
    s = [f[2], 0.0, -f[0]]                                # (left-handed, like the game)
    n = math.sqrt(dot(s, s)); s = [c / n for c in s]
    u = [f[1] * s[2] - f[2] * s[1], f[2] * s[0] - f[0] * s[2], f[0] * s[1] - f[1] * s[0]]
    k, out, deep = h / 2 / math.tan(math.radians(fov / 2)), [(4, 5, 9)] * (w * h), [0.0] * (w * h)
    for a, g, pic in models:
        ob, mt, tab, mats = *struct.unpack_from(">2H", a, 4), u32(a, 0x68), u32(a, 0x54)
        for i in range(ob * mt):
            o = u32(a, tab + 4 * i)
            if not 0 < o < len(g): continue
            tw, th, colour = pic(M.text(a, u32(a, mats + 4 * (i // ob))))
            dl, co, po, uv = M.part(g, o)[1]
            pts = []
            for q in range(0, len(po) - 11, 12):
                v = [c - e for c, e in zip(struct.unpack_from(">3f", po, q), eye)]
                pts.append((dot(v, s), dot(v, u), dot(v, f)))
            at = 0
            while at < len(dl) and dl[at] in (0x98, 0x9A):
                wide, n = 9 if dl[at] == 0x98 else 15, struct.unpack_from(">H", dl, at + 1)[0]
                v = []
                for q in range(at + 3, at + 3 + wide * n, wide):
                    p, (c, t) = struct.unpack_from(">H", dl, q)[0], struct.unpack_from(">2H", dl, q + wide - 4)
                    tu, tv = struct.unpack_from(">2h", uv, 4 * t)
                    v.append(pts[p] + (tu / 4096 * tw, tv / 4096 * th) + tuple(x * light / 128 for x in co[4 * c:4 * c + 3]))
                at += 3 + wide * n
                for q in range(n - 2):
                    t = v[q:q + 3] if q & 1 else [v[q + 1], v[q], v[q + 2]]
                    if max(p[2] for p in t) < 20: continue
                    poly = []
                    for m in range(3):                    # what lies behind the eye is cut off
                        p, r_ = t[m], t[(m + 1) % 3]
                        if p[2] >= 20: poly.append(p)
                        if (p[2] >= 20) != (r_[2] >= 20):
                            x = (20 - p[2]) / (r_[2] - p[2])
                            poly.append(tuple(c + x * (d - c) for c, d in zip(p, r_)))
                    poly = [(w / 2 + k * p[0] / p[2], h / 2 - k * p[1] / p[2], 1 / p[2]) + tuple(c / p[2] for c in p[3:]) for p in poly]
                    for m in range(1, len(poly) - 1): fill(out, deep, w, h, poly[0], poly[m], poly[m + 1], colour)
    return out


def fill(out, deep, w, h, a, b, c, colour):
    d = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
    if d >= -1e-9: return                                 # seen from behind, or a line
    for y in range(max(0, math.ceil(min(a[1], b[1], c[1]))), min(h - 1, math.floor(max(a[1], b[1], c[1]))) + 1):
        lo, hi = 1e9, -1e9
        for p, q in ((a, b), (b, c), (c, a)):
            if min(p[1], q[1]) <= y <= max(p[1], q[1]) and p[1] != q[1]:
                x = p[0] + (y - p[1]) / (q[1] - p[1]) * (q[0] - p[0])
                lo, hi = min(lo, x), max(hi, x)
        for x in range(max(0, math.ceil(lo)), min(w - 1, math.floor(hi)) + 1):
            g = ((b[0] - a[0]) * (y - a[1]) - (x - a[0]) * (b[1] - a[1])) / d
            f = ((x - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (y - a[1])) / d
            e = 1 - f - g
            z = e * a[2] + f * b[2] + g * c[2]
            if z <= deep[y * w + x]: continue
            deep[y * w + x] = z
            m = [(e * i + f * j + g * q) / z for i, j, q in zip(a[3:], b[3:], c[3:])]
            own = colour(int(m[0] // 1), int(m[1] // 1))
            out[y * w + x] = tuple(min(255, max(0, int(i * j))) for i, j in zip(own, m[2:]))


def picture(r, models, w=428, h=228):
    frame = r.get("ui_level_tr_CA.tex")
    size = u32(frame, 12)
    if struct.unpack_from(">3I", frame) != (0x4C, w, h): raise ValueError("another picture than expected")
    full8 = lambda b: b[:4] + struct.pack(">2I", (w + 7) & ~7, (h + 7) & ~7) + b[12:]     # it lies there in whole blocks
    show, there = M.picture(full8(frame[:32 + size]))[2], M.picture(full8(frame[32 + size:]))[2]
    shot = seen(models, (260, 640, -3350), (-40, 60, 0), w, 180)
    full = lambda x, y: 0 <= x < w and 0 <= y < h and there(x, y)[1] > 200
    near, px = [(9, 0), (-9, 0), (0, 9), (0, -9), (7, 7), (-7, 7), (7, -7), (-7, -7)], []
    for y in range(h):
        for x in range(w):
            inner = y < 175 and all(full(x + i, y + j) for i, j in near)
            px.append((shot[y * w + x] if inner else show(x, y)) + (there(x, y)[1],))
    return M.tex_ca(px, w, h)


# ---------------------------------------------------------------- everything together

def add(r, t, new, same, say=print, instead=None):
    """The files of the new place into new and same. instead: the short name of a place that gives way to it (RH, SL, B1 ...); None = one more place.
    True if it worked; if not, new and same are as they were."""
    try: files, also = made(r, t, new, instead)
    except Exception as e:
        say("The throne room can't be made: %s" % e)
        return False
    new.update(files); same.update(also)
    say("The throne room: %d files, its pack %d bytes, its surroundings %d%s" % (len(files) + len(also), len(files[SET + ".bpk"]), len(files[ENV + ".bpk"]), ", in the place of " + instead if instead else ""))
    return True


def made(r, t, new, instead):
    now = lambda n: new.get(n) or r.get(n)
    room, files = t.get(ROOM + ".mdl"), {}
    files[ROOM + ".mdl"], files[ROOM + ".mdg"] = still(room, t.get(ROOM + ".mdg"), BOTH)
    files[SOLID + ".mdl"], files[SOLID + "_all.cgr"] = solid(t.get(SOLID + ".mdl"), t.get(SOLID + "_all.cgr"), r.get("TU_Tutorial_01_C_all.cgr"))
    files[SOLID + ".mdg"] = t.get(SOLID + ".mdg")
    pics = {m: t.get(PICTURE_OF.get(m, m) + ".tex") for m in materials(room)}
    files.update({m + ".tex": b for m, b in pics.items()})
    rooms = [ROOM]
    for i, (thing, spot, turn) in enumerate(THINGS):
        n, a = "DS_Thing_%02d" % i, t.get(thing + ".mdl")
        files[n + ".mdl"], files[n + ".mdg"] = standing(a, t.get(thing + ".mdg"), spot, turn, lambda m: (m + ".tex").lower() in t.e)
        for m in materials(files[n + ".mdl"]):
            mine = (m + ".tex").lower() in r.e            # this game has it too: then its own
            pics[m] = (r if mine else t).get(m + ".tex")
            if not mine: files[m + ".tex"] = pics[m]
        rooms.append(n)
    # the pack of the place
    files[SET + ".lc3.bni"] = place(r.get("RQ2_Chunk_Env.lc3.bni"))
    lines = ["+%s.lc3.bni" % SET] + [x for n in rooms for x in [n + ".mdl", "#%s.mdg" % n]] + ["#%s.tex" % m for m in pics]
    lines += [SOLID + "_all.cgr", "+%s.mdl" % SOLID, "+%s.mdg" % SOLID]
    files[SET + ".pkg"] = ("\r\n".join(lines) + "\r\n").encode()
    files[SET + ".bpk"] = M.new_pack(r.get("RH_Chunk_SetA.bpk"), [(x.lstrip("+#"), files.get(x.lstrip("+#")) or r.get(x.lstrip("+#"))) for x in lines])
    # the pack of its surroundings
    files[ENV + ".lc3.bni"] = surroundings(r.get("%s_Chunk_Env.lc3.bni" % LIKE))
    files[PORTAL + ".pmd"] = cells(r.get(CELLS + ".pmd"), rooms, SKY)
    files[PORTAL + ".ini.bni"] = packed([
        ("[Options]", [], [("bDontTestVisCells", ["0"], None), ("bOnlyUseCurrViZoneVisibleList", ["0"], None)]),
        ("[Room]", [], [("cells", [], [("Q5_Nav01", [], None), ("Q5_Nav02", [], None)]), ("overlays", [], [(n, [], None) for n in rooms]),
                        ("visible", [], [("Outside", [], None)]), ("chunk", ["Chunk_00"], None), ("flags", ["none"], None)]),
        ("[Outside]", [], [("overlays", [], [(SKY, [], None)]), ("flags", ["defaultEnvironment"], None)])], r.get("B2_Portal.ini.bni"))
    sky = [x for x in r.get("%s_Chunk_Env.pkg" % LIKE).decode("latin1").split() if not re.search(r"\.lc3\.bni|\.pmd", x)]
    lines = ["+%s.lc3.bni" % ENV] + sky + ["+%s.pmd" % PORTAL]
    files[ENV + ".pkg"] = ("\r\n".join(lines) + "\r\n").encode()
    files[ENV + ".bpk"] = M.new_pack(r.get("%s_Chunk_Env.bpk" % LIKE), [(x.lstrip("+#"), files.get(x.lstrip("+#")) or r.get(x.lstrip("+#"))) for x in lines])
    files[SET + "_lights.ini.bni"] = lights(r.get("B2_Chunk_SetA_lights.ini.bni"))
    look = {m: M.picture(b) for m, b in pics.items()}.get
    files["ui_level_%s_CA.tex" % CODE] = picture(r, [(files[n + ".mdl"], files[n + ".mdg"], look) for n in rooms])
    files["levels.ini.bni"] = listed(now("levels.ini.bni"), rooms, instead)
    if not instead: files["levelselect.ui.bni"] = M.grown(now("levelselect.ui.bni"), chosen)
    also = {"sfx_%s.gsb" % ENV: "sfx_%s_Chunk_Env.gsb" % LIKE, PORTAL + "_d.pmd": CELLS + "_d.pmd", PORTAL + ".mdl": CELLS + ".mdl", PORTAL + ".mdg": CELLS + ".mdg"}
    if any(n.lower() in r.e for n in list(files) + list(also) if n not in ("levels.ini.bni", "levelselect.ui.bni")): raise ValueError("one of the new names is taken")
    return files, also
