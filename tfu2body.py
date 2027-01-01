"""tfu2body.py - a body of The Force Unleashed II (Wii: .bfm, .skb and .tex in its .POD archives) as one of The Force Unleashed (.mdl, .mdg, .tex), so that
roster.py can go on with it as with every other: Starkiller in his flight suit, the dark apprentice, General Kota and Darth Vader. Everything is only read on
this PC and stays here. Where the copy lies stands in tfu2_wii.txt beside the game (one line: the folder), as tfu_wii.txt says it for the first game.
As in mdbody.py the pattern is the first game's own Darth Maul: bones, places for effects and the shadow stay his, the drawn parts become the other's.
  with_body(r, t, say, which) -> t with these files too, his name in there is WHO[which]; or None if there is no Force Unleashed II on this PC
  hilt(r, which, size, name)  -> his own hilt, for on_anakins in roster.py"""
import glob, mmap, os, re, struct, zlib
import glm2wii, mdbody
import magnaguard as M
from mdbody import FACES, between, cross, dot, frames, plus, put, size, sub, turned, unit
from magnaguard import u32

NOTE = "tfu2_wii.txt"
SCALE = 30.0 / mdbody.WIDE                                # his size there (6 high) -> Movie Duels' (72 high), which mdbody.put makes this game's
BODIES = {"apprentice_cato": "a001_costume_t2cato", "apprentice_light": "a001_costume_t2light", "apprentice_dark": "a001_costume_t2dark",
          "rham_kota_rebel": "a001_costume_t2kota", "rham_kota_arena": "a001_costume_t2arena", "darthvader": "a001_costume_t2vader"}
WHO = dict(BODIES)
# material there: (surface, picture there, kind of surface in roster.py). What swings on him gets a surface of its own that is seen from both sides ("Cloth" behind the name).
SKINS = {"apprentice_cato": ("T2_Cato", "apprentice/apprentice_cato_d", "body_of"), "apprentice_light": ("T2_Light", "apprentice/apprentice_light_d", "body_of"),
         "apprentice_light_gloss": ("T2_LightGloss", "apprentice/apprentice_light_d", "shine_of"), "darkapprentice": ("T2_Dark", "apprentice/darkapprentice_d", "body_of"),
         "rham_kota_rebel": ("T2_Kota", "rahmkota/rahm_kota_rebel_d", "body_of"), "rahm_kota_arena": ("T2_Arena", "rahmkota/rahm_kota_arena_d", "body_of"),
         "darth_vader": ("T2_Vader", "darthvader/darthvader_d", "body_of"), "darth_vader_gloss": ("T2_VaderGloss", "darthvader/darthvader_d", "shine_of")}
UNSEEN = re.compile("(?i)holster|hilt|saber_tip|darkapprentice_glow")      # his weapons are made for themselves; the light on his chest is in the picture below it too
# Bones that no point hangs on, or only his weapon: the points count without them
SKIPPED = {"apprentice_cato": ("loinCloth_B02", "loinCloth_F01"), "darthvader": ("Rsaber", "Rsaber_end")}
CLOTH = re.compile("(?i)cape_|skirt_|loincloth|legcloth|chap_")

# his bones there -> the ones here
TO = {"root": "pelvis", "spine01": "spine", "spine02": "chest", "spineTop": "chest", "neck": "neck", "head": "head"}
for _s, _l in (("L", "l"), ("R", "r")):
    for _n, _k in dict(thigh="thigh", thighBend="thigh", knee="calf", calfBend="calf", ankle="foot", ballFoot="toes", clav="clav", arm="bicep", armBend="bicep", elbow="forearm",
                       ulna="forearm", wrist="hand", saber="hand", **{"%s0%d" % (f, i): "%s0%d" % (h, i) for f, h in (("index", "index"), ("middle", "middle"), ("ring", "third"), ("pinky", "pinky")) for i in (1, 2, 3)},
                       thumb01="thumb01", thumb02="thumb02", shoulderPad="clav").items(): TO[_s + _n] = _k + _l


def folder(files):
    """Where the files of The Force Unleashed II lie, or None. files: the folder of this game's own (the note lies beside it)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(files)), NOTE), encoding="utf-8-sig") as f: top = f.readline().strip().strip('"')
    except OSError:
        return None
    if top.lower().endswith(".pod"): top = os.path.dirname(top)
    return next((p for p in (os.path.join(top, way) for way in ("", "files", "DATA/files", "DATA")) if top and os.path.isfile(os.path.join(p, "WIIMODEL.POD"))), None)


def files_of(r): return os.path.dirname(os.path.abspath(r.f.name))     # r: this game's archive


def seen(v): return -v[0], v[1], -v[2]                    # there he looks along z, here along -z


# ---------------------------------------------------------------- what is there

class Pods:
    """All the archives of the game: 28 bytes for each file (name, size, place, size when unpacked, how it is packed, ...), then the names."""
    def __init__(self, where):
        self.e, self.files = {}, []
        for p in sorted(glob.glob(os.path.join(glob.escape(where), "*.[Pp][Oo][Dd]"))):
            f = open(p, "rb")
            m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ); f.close()
            self.files.append(m)
            n, at = struct.unpack_from("<I", m, 0x58)[0], struct.unpack_from("<I", m, 0x108)[0]
            for k in range(n):
                nm, size_, off, _, packed = struct.unpack_from("<5I", m, at + 28 * k)
                q = at + 28 * n + nm
                self.e.setdefault(m[q:m.find(b"\0", q)].decode("latin1").replace("\\", "/").lower(), (m, off, size_, packed))
    def get(self, name):
        m, off, n, packed = self.e[name.lower()]
        return zlib.decompress(m[off:off + n]) if packed else m[off:off + n]
    def close(self):
        for m in self.files: m.close()
        self.files, self.e = [], {}


def skeleton(skb):
    """[(name, number of the bone above or -1)]"""
    i = skb.index(b"root\0")
    return [(skb[o:skb.index(b"\0", o)].decode("latin1"), struct.unpack_from("<i", skb, o + 28)[0]) for o in range(i, i + 76 * struct.unpack_from("<I", skb, i - 4)[0], 76)]


def model(b, skb):
    """({bone: place}, [bone], [dict(mat, region, place, normal, uv, on, tri)]) - on: for each point [(number of the bone, how much)]"""
    e = (b.index(b".skl\0") + 8 & ~3) + 16
    e = next(x for x in (e, e - 4, e + 4) if struct.unpack_from("<I", b, x)[0] == 1 and all(0 < n < m for n, m in zip(struct.unpack_from("<3I", b, x + 4), (64, 256, 32))))
    regions, B, mats = struct.unpack_from("<3I", b, e + 4)
    o, region, mat = e + 0xA4, [], []
    for _ in range(regions): region.append(glm2wii.cstr(b[o:o + 58])); o += 58
    for _ in range(mats):
        n = b.index(b"\0", o) - o
        mat.append(b[o:o + n].decode("latin1")); o += n + 4 & ~3
    bones, place = skeleton(skb), []
    if len(bones) != B: raise ValueError("another skeleton than expected")
    for i, (_, up) in enumerate(bones):                   # for each bone the way from the one above
        p = struct.unpack_from("<3f", b, o + 12 * i)
        place.append(plus(p, place[up]) if up >= 0 else p)
    def table(k):
        n, t = struct.unpack_from("<I", b, k)[0], struct.unpack_from("<5IH7I", b, k + 4)
        return 0 < n < 200 and t[0] == 6 and t[1] < mats and t[2:4] == (0, 1) and t[4] < regions and t[6] == 8 and t[8] == 4
    o = next(k for k in range(o + 48 * B - 16, o + 48 * B + 64) if table(k))
    n = struct.unpack_from("<I", b, o)[0]
    rows, out = [struct.unpack_from("<5IH7I", b, o + 4 + 50 * k) for k in range(n)], []
    o += 4 + 50 * n
    for t in rows:
        nv, nt = t[9], t[10]
        o = next(k for k in range(o, o + 64) if b[k] in range(8, 16) and b[k + 1] == 0 and 20 * nv <= u32(b, k + 1) - 1 <= 70 * nv + 8 and b[k + 5] in (1, 2, 3, 4))
        f, o = 1 / (1 << b[o]), o + 5
        p = dict(mat=mat[t[1]], region=region[t[4]], place=[], normal=[], uv=[], on=[])
        for _ in range(nv):                               # a place for each of its bones (all the same as he stands there), how much, the normal, the bones, the place in the picture
            c = b[o]; o += 1
            p["place"].append(tuple(f * x for x in struct.unpack_from(">3h", b, o))); o += 6 * c
            w = struct.unpack_from(">%dH" % c, b, o); o += 2 * c
            p["normal"].append(tuple(x / 32768 for x in struct.unpack_from(">3h", b, o))); o += 6
            p["on"].append([(j, x / sum(w)) for j, x in zip(b[o:o + c], w)]); o += c
            p["uv"].append(tuple(x / 1024 for x in struct.unpack_from(">2h", b, o))); o += 4
        p["tri"] = [struct.unpack_from(">3H", b, o + 6 * k) for k in range(nt)]; o += 6 * nt
        if any(max(k) >= nv for k in p["tri"]): raise ValueError("another kind of model than expected")
        p["normal"] = straight(p)
        out.append(p)
    return place, [n for n, _ in bones], out


def straight(p):
    """A normal straight along an axis: 1.0 has no room in its two bytes there and came out as -1.0. The triangles say which it is."""
    faces, same = {}, 0
    for k in p["tri"]:
        a, b, c = (p["place"][i] for i in k)
        n = cross(sub(b, a), sub(c, a))
        for i in k:
            faces[i] = plus(faces.get(i, (0.0, 0.0, 0.0)), n)
            if min(p["normal"][i]) > -1: same += 1 if dot(n, p["normal"][i]) > 0 else -1
    turn = 1 if same >= 0 else -1
    return [tuple(-x if x == -1 else x for x in n) if min(n) == -1 and turn * dot(n, faces.get(i, n)) < 0 else n for i, n in enumerate(p["normal"])]


def colours(b, o, w, h):
    """The points of a picture in the game's kind (4 x 4 in 8 bytes) as r g b."""
    out = bytearray(3 * w * h)
    for y in range(0, h, 8):
        for x in range(0, w, 8):
            for q in range(4):
                i, j, bits = struct.unpack_from(">HHI", b, o); o += 8
                p, r = (((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31) for c in (i, j))
                pal = [p, r] + ([tuple((2 * s + t) // 3 for s, t in zip(p, r)), tuple((s + 2 * t) // 3 for s, t in zip(p, r))] if i > j else [tuple((s + t) // 2 for s, t in zip(p, r))] * 2)
                for k in range(16):
                    a = 3 * ((y + (q >> 1) * 4 + k // 4) * w + x + (q & 1) * 4 + k % 4)
                    out[a:a + 3] = bytes(pal[bits >> 30 - 2 * k & 3])
    return bytes(out)


def picture(b):
    """A .tex there has the same points as one here, only another head and fewer smaller copies: the rest of them are made."""
    w, h = struct.unpack_from("<2I", b, 0x1C)
    if {w, h} - {16, 32, 64, 128, 256, 512, 1024} or len(b) < 0x34 + w * h // 2: raise ValueError("a picture of another kind (%d x %d)" % (w, h))
    out, o, x, y, small, px = b"", 0x34, w, h, -1, None
    while min(x, y) >= 8:
        if px is None and o + x * y // 2 <= len(b): last = b[o:o + x * y // 2]; o += len(last)
        else:
            if px is None: px = colours(last, 0, 2 * x, 2 * y)
            px = bytes(sum(px[3 * ((2 * q + j) * 2 * x + 2 * p + i) + c] for i in (0, 1) for j in (0, 1)) // 4 for q in range(y) for p in range(x) for c in range(3))
            last = glm2wii.blocks(px, x, y)
        out += last; small += 1; x //= 2; y //= 2
    return struct.pack(">8I", 0x4C, w, h, len(out), 0, small << 16, 0, 0) + out


# ---------------------------------------------------------------- into the other's bones

def poses(P, at, floor):
    """For each bone here: how the points that hang on it there come here (as mdbody.poses: from, turn, along, stretch, to, thicker, thicker, how long). P: bone there -> its place."""
    out, mid = {}, lambda *p: tuple(sum(c) / len(p) for c in zip(*p))
    W, hip = mdbody.WIDE, mid(P["Lthigh"], P["Rthigh"])
    tall = (at["bicepl"][1] - at["thighl"][1]) / (P["Larm"][1] - hip[1])
    body = ((0, hip[1], hip[2]), None, (0, 1, 0), tall / W, (0, at["thighl"][1], at["thighl"][2]), 1.0, 1.0, 1.0)
    for n in TO.values(): out[n] = body
    top = put(body, P["head"])
    out["head"] = (P["head"], None, (0, 1, 0), 1.0, (0, top[1], top[2]), 1.0, 1.0, 1.0)
    def limb(n, a, b, to_a, to_b):
        long, want = sub(b, a), sub(to_b, to_a)
        out[n] = (a, between(long, want), unit(long), size(want) / size(long) / W, to_a, 1.0, 1.0, size(long))
    for s, l in (("L", "l"), ("R", "r")):
        ankle, calf, foot = P[s + "ankle"], at["calf" + l], at["foot" + l]
        to = plus(calf, sub(foot, calf), (calf[1] - (ankle[1] - floor) * W) / (calf[1] - foot[1]))      # his ankle may be higher than the bone here: so that the soles are on the ground
        limb("thigh" + l, P[s + "thigh"], P[s + "knee"], at["thigh" + l], calf)
        limb("calf" + l, P[s + "knee"], ankle, calf, to)
        d = sub(P[s + "ballFoot"], ankle)
        out["foot" + l] = out["toes" + l] = (ankle, between((d[0], 0, d[2]), (0, 0, -1)), (0, 1, 0), 1.0, to, 1.0, 1.0, 1.0)
        limb("bicep" + l, P[s + "arm"], P[s + "elbow"], at["bicep" + l], at["forearm" + l])
        limb("forearm" + l, P[s + "elbow"], P[s + "wrist"], at["forearm" + l], at["hand" + l])
        near, far = P[s + "index01"], P[s + "pinky01"]
        side, to_side = sub(near, far), sub(at["index01" + l], at["pinky01" + l])
        palm, want = sub(P[s + "middle01"], P[s + "wrist"]), sub(at["middle01" + l], at["hand" + l])
        R = frames(palm, side, want, to_side)
        out["hand" + l] = (P[s + "wrist"], R, unit(palm), size(want) / size(palm) / W, at["hand" + l], 1.0, 1.0, 1.0)
        for f, k in (("index", "index"), ("middle", "middle"), ("ring", "third"), ("pinky", "pinky")):
            p, q = [P["%s%s0%d" % (s, f, i)] for i in (1, 2, 3)], [at["%s0%d%s" % (k, i, l)] for i in (1, 2, 3)]
            for i in (0, 1, 2):
                j = min(i, 1)                             # the last one goes on as the one before
                long, to_ = sub(p[j + 1], p[j]), sub(q[j + 1], q[j])
                out["%s0%d%s" % (k, i + 1, l)] = (p[i], frames(long, side, to_, to_side), unit(long), size(to_) / size(long) / W if i < 2 else 1.0, q[i], 1.0, 1.0, 1.0)
        p, q = [P[s + "thumb01"], P[s + "thumb02"]], [at["thumb0%d%s" % (i, l)] for i in (1, 2, 3)]
        long, to_ = sub(p[1], p[0]), sub(q[1], q[0])
        turn = mdbody.times(between(turned(R, long), to_), R)       # as the palm is turned, then the shortest way
        out["thumb01" + l] = (p[0], turn, unit(long), size(to_) / size(long) / W, q[0], 1.0, 1.0, 1.0)
        out["thumb02" + l] = (p[1], mdbody.times(between(turned(turn, long), sub(q[2], q[1])), turn), unit(long), 1.0, q[1], 1.0, 1.0, 1.0)
    return out


def soft(x, a, b):                                        # 0 at a, 1 at b
    x = max(0.0, min(1.0, (x - a) / (b - a)))
    return x * x * (3 - 2 * x)


def hanging(name, v, at):
    """What swings there and can't here: it goes with his hips, further down and at the side partly with that leg. (The steering wheel is the bone
    his whole upper part hangs on: unlike the pelvis it does not count as something that lies on the ground.)"""
    side = "l" if v[0] > 0 else "r"
    leg = "thigh" + side
    low = soft(at[leg][1] - v[1], -5.0, 25.0)
    if "Cape" in name:
        up = soft(v[1], at["thighl"][1] + 10, at["chest"][1] + 10)
        if up > 0: return {"chest": up, "steeringwheel": 1 - up}
        much = 0.4 * low * soft(abs(v[0]), 2.0, 20.0)
    else:
        much = (0.9 if "leg" in name.lower() or "Chap" in name else 0.7) * low * soft(abs(v[0]), 0.0, 9.0)
    return {"steeringwheel": 1 - much, leg: much}


def body(r, t, say, which):
    where = folder(files_of(r))
    if not where: raise ValueError("no Force Unleashed II on this PC")
    z = Pods(where)
    try:
        there, names, parts_ = model(z.get("skeletal/%s.bfm" % which), z.get("skeletal/%s.skb" % which))
        names_, there = [n for n in names if n not in SKIPPED.get(which, ())], {n: tuple(SCALE * c for c in seen(p)) for n, p in zip(names, there)}
        a = t.get(mdbody.PATTERN + ".mdl")
        him = M.Anim(t.get("a001_pcjedi.anm"), t.get("a001_pcjedi.ang"))
        index = {b["name"][7:].lower(): i for i, b in enumerate(him.bones)}
        at = {n: struct.unpack_from(">3f", a, u32(a, 0x5C) + 16 * i) for n, i in index.items()}
        shown = [p for p in parts_ if not UNSEEN.search(p["region"] + " " + p["mat"]) and p["tri"]]
        how = poses(there, at, SCALE * min(v[1] for p in shown for v in p["place"]))
        parts, skins, pics = {}, {}, {}
        goes = lambda n: TO.get(n) or ("head" if there[n][1] > there["neck"][1] else "pelvis")     # face, plait
        for p in shown:
            name, pic, kind = skin_of(p["mat"], which)
            swings = [sum(f for j, f in on if CLOTH.match(names_[j].lstrip("LRB"))) for on in p["on"]]
            new = []
            for v, m, uv, on in zip(p["place"], p["normal"], p["uv"], p["on"]):
                v, m = tuple(SCALE * c for c in seen(v)), seen(m)
                q, s, w = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), {}
                for j, f in on:
                    n = names_[j]
                    cloth = CLOTH.match(n.lstrip("LRB"))
                    h = how["pelvis" if cloth else goes(n)]
                    x = put(h, v)
                    if cloth and "Cape" in n: x = folded(x, at)
                    q, s = plus(q, x, f), plus(s, turned(h[1], m) if h[1] else m, f)
                    for k, y in (hanging(n, x, at) if cloth else {goes(n): 1.0}).items(): w[k] = w.get(k, 0) + y * f
                best = sorted(w.items(), key=lambda x: -x[1])[:2]
                whole = sum(f for _, f in best)
                new.append((q, unit(s), uv, [(index[k], f / whole) for k, f in best if f > 0.002 * whole]))
            for k in p["tri"]:
                cloth = min(swings[i] for i in k) > 0.3
                key = name + ("Cloth" if cloth else "")
                skins[key], pics[name] = ("cloth_of" if cloth else kind, pic), pic
                verts, tris, have = parts.setdefault(key, ([], [], {}))
                k = tuple(have.setdefault((id(p), i), len(have)) for i in k)
                for (_, i), n in list(have.items())[len(verts):]: verts.append(new[i])
                x, y, w = (verts[i] for i in k)
                out = cross(sub(y[0], x[0]), sub(w[0], x[0]))
                if size(out) > 1e-6: tris.append(k if dot(out, plus(plus(x[1], y[1]), w[1])) > 0 else (k[0], k[2], k[1]))
        files = {n: picture(z.get("art/char/%s.tex" % n)) for n in {pic for _, pic in skins.values()}}
    finally: z.close()
    # a picture is called like the first surface that has it: that one may be of the plain kind (body_of in roster.py asks for one name)
    call = {}
    for key, (kind, pic) in sorted(skins.items(), key=lambda x: (x[1][0] != "body_of", x[0])): call.setdefault(pic, key if kind == "body_of" else key + "_C")
    many = {k: len(q) for k, (_, q, _) in parts.items()}
    whole = sum(many.values())
    small = sum(n for n in many.values() if n < 200)
    goal = {k: n if n < 200 or whole <= FACES else int(n * (FACES - small) / (whole - small)) for k, n in many.items()}
    a, new, _ = mdbody.on_pattern(t, {k: (v, mdbody.fewer(v, q, goal[k]) if goal[k] < len(q) else q) for k, (v, q, _) in parts.items()}, list(parts))
    say("%s: %d of %d triangles, %d + %d bytes" % (which, sum(goal.values()), whole, len(a), len(new)))
    return a, new, [(call[n], b) for n, b in files.items()] + [(mdbody.FLAT, mdbody.flat_relief(t.get("A001_Darthmaul_Body_N.tex")))], {k: (kind, call[pic]) for k, (kind, pic) in skins.items()}


def skin_of(mat, which):
    m = mat.lower()
    if m in SKINS: return SKINS[m]
    if m == "darth_vader_glow": return "T2_VaderLights", "darthvader/darthvaderlights_d", "body_of"
    if m.endswith("_glow"): return SKINS[m[:-5]]          # the light on it is the picture's
    raise ValueError("a surface %s that isn't known here" % mat)


def folded(v, at):
    """The cape is cut there for arms held out and falls by itself; here it hangs as it is made: narrower, and behind his arms."""
    low = soft(at["bicepl"][1] - v[1], 0.0, at["bicepl"][1] - 10)
    return v[0] * (1 - 0.55 * low), v[1], v[2] + 0.22 * abs(v[0]) * low


def hilt(r, which, size_, name):
    """His own hilt from there, for roster.on_anakins: (parts, how much bigger, name, picture)."""
    where = folder(files_of(r))
    if not where: raise ValueError("no Force Unleashed II on this PC")
    z = Pods(where)
    try:
        _, _, parts = model(z.get("skeletal/%s.bfm" % which), z.get("skeletal/%s.skb" % which))
        parts = [p for p in parts if p["region"] == "hilt_right"]
        if len({p["mat"] for p in parts}) != 1: raise ValueError("another hilt than expected")
        mat = parts[0]["mat"].lower()
        pic = "apprentice/starkiller_saber_d" if mat.startswith("starkil") else skin_of(mat, which)[1]
        mid = [sum(f(v[k] for p in parts for v in p["place"]) for f in (min, max)) / 2 for k in (0, 1)]
        for p in parts:                                   # there the blade goes along z, here against it
            p["place"], p["normal"] = [(x - mid[0], mid[1] - y, -w) for x, y, w in p["place"]], [(x, -y, -w) for x, y, w in p["normal"]]
        return parts, 30.0 * size_, name, picture(z.get("art/char/%s.tex" % pic))
    finally: z.close()


def with_body(r, t, say, which):
    try:
        a, g, pics, kinds = body(r, t, say, which)
    except Exception as e:
        say("%s could not be read from The Force Unleashed II (%r)" % (which, e))
        return None
    return mdbody.Also(t, dict([(WHO[which] + ".mdl", a), (WHO[which] + ".mdg", g)] + [(n + ".tex", b) for n, b in pics]), kinds)
