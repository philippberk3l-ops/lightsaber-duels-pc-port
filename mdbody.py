"""mdbody.py - a body of the mod Movie Duels (.glm, its pictures and the bones it hangs on) as one of The Force Unleashed (.mdl, .mdg, .tex), so that
roster.py can go on with it as with every other: Darth Maul of The Clone Wars with his metal legs, Savage Opress, and Darth Revan. Everything is only read on this PC and stays here.
The pattern is The Force Unleashed's own Darth Maul: bones, places for effects and the shadow stay his, the drawn parts become the other's.
  body(r, t, say, which) -> (a, g, pics, kinds)           the two files, [(name of a picture, picture)], {surface: (kind of surface in roster.py, picture)}
  with_body(r, t, say, which)  -> t with these files too, his name in there is WHO[which]; or None if there is no Movie Duels (or no ffmpeg) on this PC
  look_of(roster, t)           -> what roster's `look` needs; t: what with_body gave"""
import heapq, math, os, re, shutil, struct, subprocess, zipfile
import glm2wii
import magnaguard as M
from magnaguard import u32

PATTERN = "a001_costume_maul"
PT, KOTOR, OT, BONES = "MD_Models_PT.pk3", "MD_Models_KOTOR.pk3", "MD_Models_OT-ST.pk3", "MD_Assets2.pk3"
# who: (archive, model there, skin, his body's name here). They all hang on bones at the same places, whatever their skeleton is called.
BODIES = {"maul_cyber_tcw": (PT, "maul_cyber_tcw", "default", "a001_costume_mdmaul"), "maul_tcw": (PT, "maul_tcw", "default", "a001_costume_mdmaul2"),
          "savage_opress": (PT, "savage_opress", "default", "a001_costume_mdsavage"), "revan": (KOTOR, "revan", "default", "a001_costume_mdrevan"),
          "revan_jedi": (KOTOR, "revan_jedi", "default", "a001_costume_mdlrevan"),
          "malak": (KOTOR, "malak", "default", "a001_costume_mdmalak"), "nihilus": (KOTOR, "nihilus", "default", "a001_costume_mdnihilus"),
          "sion": (KOTOR, "sion", "default", "a001_costume_mdsion"), "kreia": (KOTOR, "kreia", "default", "a001_costume_mdkreia"),
          "bastila": (KOTOR, "bastila", "default", "a001_costume_mdbastila"),
          "vizsla": (PT, "deathwatch", "vizsla", "a001_costume_mdvizsla"), "barriss": (PT, "barriss_offee", "default", "a001_costume_mdbarriss"),
          "aayla": (PT, "aayla", "default", "a001_costume_mdaayla"), "shaak_ti": (PT, "shaak_ti", "default", "a001_costume_mdshaakti"),     # her skin cw asks for pictures that are nowhere
          "adi_gallia": (PT, "adi_gallia", "cw", "a001_costume_mdadi"), "luminara": (PT, "luminara", "default", "a001_costume_mdluminara"),
          "anakin_cw": (PT, "anakin", "tcwa", "a001_costume_mdanakin"), "anakin_robe": (PT, "anakin", "robed", "a001_costume_mdanakinr"),
          "obiwan_cw": (PT, "obiwan_ep3", "default", "a001_costume_mdobiwan"), "obiwan_robe": (PT, "obiwan_ep3", "robed", "a001_costume_mdobiwanr"),
          "kanan": (OT, "kanan", "blind", "a001_costume_mdkanan"), "ezra": (OT, "ezrabridger", "default", "a001_costume_mdezra"),      # the older ones: he with the mask, he with short hair
          "ahsoka_rebels": (OT, "ahsoka_rebels", "default", "a001_costume_mdahsoka"), "maul_rebels": (OT, "maul_rebels", "default", "a001_costume_mdrmaul"),
          "inquisitor": (PT, "gi_rebels", "default", "a001_costume_mdinquis"), "fifth": (OT, "5thbrother", "default", "a001_costume_mdfifth"),
          "seventh": (OT, "7thsister", "default", "a001_costume_mdseventh"), "eighth": (OT, "8thbrother", "default", "a001_costume_mdeighth")}
# Parts of another body there (same archive, same bones): (model, how it is dressed, surfaces, only what lies so far down the arm: 0 shoulder, 1 wrist)
OBI_ARMS = ("obiwan_tcw", "default", ("l_arm", "r_arm"), 0.46), ("obiwan_tcw", "default", ("l_hand", "r_hand", "l_hand_plate", "r_hand_plate"), None)
GRAFT = {"obiwan_cw": OBI_ARMS}
# Sleeves that end here so far down the arm, and how wide they are there: what he wears on his forearms goes over them
SLEEVE = {"obiwan_cw": ({"l_arm", "r_arm"}, 0.6, 1.8)}
WHO = {k: v[3] for k, v in BODIES.items()}
FLAT = "MDMaul_Flat_N"                                    # a relief without any: these pictures have none
# picture there (without its ending): (surface, picture here, size, kind of surface in roster.py)
SKINS = {"maul_tcw/head": ("MDMaul_Head", "MDMaul_Head", 512, "body_of"), "maul_tcw/eyes_mouth": ("MDMaul_Eyes", "MDMaul_Eyes", 64, "body_of"),
         "maul_tcw/body": ("MDMaul_Body", "MDMaul_Body_C", 512, "cloth_of"),
         "maul_tcw/head_solo": ("MDMaul_HeadS", "MDMaul_HeadS", 512, "body_of"), "maul_tcw/head_hood": ("MDMaul_HeadH", "MDMaul_HeadH", 512, "body_of"),
         "maul_tcw/head_solo_hood": ("MDMaul_HeadSH", "MDMaul_HeadSH", 512, "body_of"), "maul_tcw/eyes_mouth_hood": ("MDMaul_EyesH", "MDMaul_EyesH", 64, "body_of"),
         "maul_tcw/body_solo": ("MDMaul_Solo", "MDMaul_Solo_C", 512, "cloth_of"), "maul_tcw/body_solo_hood": ("MDMaul_SoloH", "MDMaul_SoloH_C", 512, "cloth_of"),
         "maul_tcw/cloth": ("MDMaul_Cloth", "MDMaul_Cloth_C", 256, "cloth_of"),
         "darthmaul/body_shirtless": ("MDMaul_Skin", "MDMaul_Skin", 512, "body_of"), "darthmaul/body": ("MDMaul_Glove", "MDMaul_Glove", 256, "body_of"),
         "maul_cyber_tcw/armor": ("MDMaul_Armor", "MDMaul_Armor_C", 256, "shine_of"), "maul_cyber_tcw/legs": ("MDMaul_Legs", "MDMaul_Legs_C", 512, "shine_of"),
         "savage_opress/head": ("MDSavage_Head", "MDSavage_Head", 512, "body_of"), "savage_opress/eyes_mouth": ("MDSavage_Eyes", "MDSavage_Eyes", 64, "body_of"),
         "savage_opress/torso": ("MDSavage_Torso", "MDSavage_Torso", 512, "body_of"), "savage_opress/hands": ("MDSavage_Hands", "MDSavage_Hands", 128, "body_of"),
         "savage_opress/hips": ("MDSavage_Hips", "MDSavage_Hips_C", 256, "cloth_of"), "savage_opress/legs": ("MDSavage_Legs", "MDSavage_Legs", 256, "body_of"),
         "savage_opress/armor_belt": ("MDSavage_Armor", "MDSavage_Armor_C", 256, "shine_of"),
         "revan/body": ("MDRevan_Body", "MDRevan_Body_C", 512, "cloth_of"), "revan/body_extra": ("MDRevan_Extra", "MDRevan_Extra_C", 256, "cloth_of"),
         "revan/cape": ("MDRevan_Cape", "MDRevan_Cape_C", 256, "cloth_of"), "revan/hands": ("MDRevan_Hands", "MDRevan_Hands", 128, "body_of"),
         "revan/head_masked": ("MDRevan_Head", "MDRevan_Head", 64, "body_of"), "revan/mask": ("MDRevan_Mask", "MDRevan_Mask_C", 512, "shine_of"),
         "revan/arm_armor": ("MDRevan_Arm", "MDRevan_Arm_C", 128, "shine_of"),
         "revan_jedi/body": ("MDLrevan_Body", "MDLrevan_Body_C", 512, "cloth_of"), "revan/mask_own": ("MDLrevan_Mask", "MDLrevan_Mask_C", 256, "shine_of"),
         "revan/head_masked_own": ("MDLrevan_Head", "MDLrevan_Head", 64, "body_of")}
SAME = {"revan/body_cull": "revan/body"}                  # a surface there, but no picture of its own
OWN = {("revan_jedi", "head"): "revan/head_masked_own", ("revan_jedi", "head_mask_hood"): "revan/mask_own",     # as the dark one has it under his mask: no skin beside it
       ("shaak_ti", "head_eyes"): "shaak_ti/eyes_own"}      # shares a picture with 7000 triangles of jewellery and would lose all of its own to them
FINE = {"malak/pants": 256, "malak/cape": 128, "sion/body": 256, "barriss_offee/hips_cw": 256, "barriss_offee/cape": 256, "barriss_offee/legs": 128,
        "shaak_ti/eyes_own": 256, "shaak_ti/robe": 256, "adi_gallia/hips": 256, "adi_gallia/arms": 128, "adi_gallia/torso2": 128, "adi_gallia/legse": 128,
        "adi_gallia/leg": 128}      # how big these pictures are here: a pack holds about 2 MB, the face comes first
THIN = {"bastila/body"}                                  # strips of cloth that say nothing of it there: seen from both sides
UNSEEN = {"obiwan_cw": ("l_hand", "r_hand"), "revan": ("head_ears", "head_mouth"), "revan_jedi": ("head_ears", "head_mouth", "head_eyes"), "barriss": ("head_lashes",), "shaak_ti": ("head_lashes",), "aayla": ("head_eyelashes", "head_mouth"),
          "obiwan_robe": ("l_shoulder_robecap", "r_shoulder_robecap", "l_arm_robecap", "r_arm_robecap",
                             "hips_robecap_torso", "torso_robecap_head", "torso_robecap_hips")}           # what is under his mask and hood
LESS = {"revan/head_masked": 0.2, "revan/arm_armor": 3.0, "revan/head_masked_own": 0.2, "revan/mask_own": 3.0}  # of what hardly shows, only so much of its share of the triangles; the plates on his hands would lose their middle with less
SINK = {"maul_cyber_tcw": 2.0}                            # his feet are claws: with only the tips on the ground he seems to float
WIDE, FACES = 2.5, 4800                                   # his size here; how many triangles he may have (the others: 2700 to 3700)

# Their arms are thinner than those of the fighters here (upper arm 5.4 instead of 7, forearm 3.6 instead of 6), the legs and the waist a little:
# (upper arm, forearm, leg, trunk), how much thicker. Hands, feet and head stay as they are. Who wears wide sleeves needs nothing.
MAN, WOMAN = (1.16, 1.24, 1.06, 1.04), (1.1, 1.14, 1.04, 1.0)
STURDY = {"maul_cyber_tcw": (1.16, 1.1, 1.0, 1.04), "maul_tcw": MAN, "savage_opress": (1.1, 1.3, 1.08, 1.05), "revan": MAN, "malak": MAN, "vizsla": (1.16, 1.24, 1.1, 1.04),
          "sion": (1.08, 1.16, 1.04, 1.04), "revan_jedi": (1.08, 1.12, 1.0, 1.0), "nihilus": (1.12, 1.16, 1.0, 1.0), "barriss": WOMAN, "aayla": WOMAN, "bastila": WOMAN,
          "adi_gallia": (1.08, 1.12, 1.04, 1.0), "luminara": (1.0, 1.1, 1.0, 1.0), "anakin_cw": MAN, "anakin_robe": MAN, "obiwan_cw": MAN, "obiwan_robe": MAN, "kanan": MAN, "ezra": (1.1, 1.16, 1.04, 1.02), "ahsoka_rebels": WOMAN,
          "maul_rebels": MAN, "inquisitor": MAN, "fifth": MAN, "seventh": WOMAN, "eighth": (1.1, 1.16, 1.04, 1.0)}

# his bones there -> the ones here
TO = dict(model_root="pelvis", pelvis="pelvis", Motion="pelvis", lower_lumbar="spine", upper_lumbar="chest", thoracic="chest", cervical="neck")
TO.update({n: "head" for n in "cranium ceyebrow jaw lblip2 leye rblip2 ltlip2 rtlip2 reye face".split()})
for s in "lr":
    for n, k in dict(femurYZ="thigh", femurX="thigh", tail="thigh", tibia="calf", talus="foot", clavical="clav", humerus="bicep", humerusX="bicep", radius="forearm", radiusX="forearm",
                     hand="hand", hang_tag_bone="hand", _d1_j1="thumb01", _d1_j2="thumb02", _d2_j1="middle01", _d2_j2="middle02", _d4_j1="third01", _d4_j2="third02").items(): TO[s + n] = k + s


def dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def sub(a, b): return a[0] - b[0], a[1] - b[1], a[2] - b[2]
def plus(a, b, f=1.0): return a[0] + f * b[0], a[1] + f * b[1], a[2] + f * b[2]
def cross(a, b): return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]
def size(a): return math.sqrt(dot(a, a))
def unit(a): n = size(a) or 1.0; return a[0] / n, a[1] / n, a[2] / n
def turned(R, v): return dot(R[0], v), dot(R[1], v), dot(R[2], v)
def times(A, B): return tuple(tuple(sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)) for i in range(3))
def seen(v): return v[0], v[2], v[1]                      # there z is up and he looks along -y; here y is up and he looks along -z


def between(a, b):
    """The shortest turn from direction a to direction b."""
    a, b = unit(a), unit(b)
    v, c = cross(a, b), dot(a, b)
    if c < -0.999: raise ValueError("a turn right round")
    K = ((0, -v[2], v[1]), (v[2], 0, -v[0]), (-v[1], v[0], 0))
    return tuple(tuple((i == j) + K[i][j] + sum(K[i][k] * K[k][j] for k in range(3)) / (1 + c) for j in range(3)) for i in range(3))


def frames(a1, b1, a2, b2):
    """The turn that brings the direction a1 (and b1 as near as can be) to a2 (and b2)."""
    def three(a, b): x = unit(a); z = unit(cross(x, b)); return x, cross(z, x), z
    A, B = three(a1, b1), three(a2, b2)
    return tuple(tuple(sum(B[k][i] * A[k][j] for k in range(3)) for j in range(3)) for i in range(3))


# ---------------------------------------------------------------- what is there

def bones_of(z, name):
    """The bones of a .gla: [(name, place, the direction it goes on to)]."""
    with z.open(name) as f: b = f.read(1 << 18)
    if b[:4] != b"2LGA" or struct.unpack_from("<i", b, 4)[0] != 6: raise ValueError("not a skeleton")
    out = []
    for i in range(struct.unpack_from("<i", b, 84)[0]):
        o = 100 + struct.unpack_from("<i", b, 100 + 4 * i)[0]
        m = struct.unpack_from("<12f", b, o + 72)
        out.append((glm2wii.cstr(b[o:o + 64]), seen((m[3], m[7], m[11])), seen((m[0], m[4], m[8]))))
    return out


def weights(b):
    """For each surface of the .glm (its number): for each point [(bone, how much)]."""
    n, end = struct.unpack_from("<i", b, 152)[0], struct.unpack_from("<i", b, 148)[0] + 4
    out = {}
    for i in range(n):
        s = end + struct.unpack_from("<i", b, end + 4 * i)[0]
        _, which, _, nv, ov, _, _, nb, ob, _ = struct.unpack_from("<10i", b, s)
        on, l = struct.unpack_from("<%di" % nb, b, s + ob), []
        for k in range(nv):
            u, *w = struct.unpack_from("<I4B", b, s + ov + 32 * k + 24)
            many = (u >> 30) + 1
            f = [(w[j] | u >> 12 + 2 * j & 0x300) / 1023 for j in range(many - 1)]
            l.append([(on[u >> 5 * j & 31], x) for j, x in enumerate(f + [1 - sum(f)])])
        out[which] = l
    return out


# ---------------------------------------------------------------- into the other's bones

def poses(there, at, floor, sturdy=(1, 1, 1, 1)):
    """For each bone there: how its points go to the bones here (arms out, legs straight, as tall): (from, turn, along, stretch, to, how much thicker at its
    start and at its end, how long it is)."""
    P, D, out = {n: p for n, p, _ in there}, {n: d for n, _, d in there}, {}
    hip, neck = P["lfemurYZ"][1], P["lhumerus"][1]
    tall = (at["bicepl"][1] - at["thighl"][1]) / (neck - hip)
    arm, fore, leg, trunk = sturdy
    body = ((0, hip, P["pelvis"][2]), None, (0, 1, 0), tall / WIDE, (0, at["thighl"][1], -1.0), trunk, trunk, 1.0)
    for n in P: out[n] = body
    top = plus(body[4], (0, (P["cranium"][1] - hip) * tall, 0))
    for n, k in TO.items():
        if k == "head": out[n] = (P["cranium"], None, (0, 1, 0), 1.0, (0, top[1], -1.0), 1.0, 1.0, 1.0)
    def limb(names, a, b, to_a, to_b, thick, then):
        long, want = sub(b, a), sub(to_b, to_a)
        for n in names: out[n] = (a, between(long, want), unit(long), size(want) / size(long) / WIDE, to_a, thick, then, size(long))
    mid = lambda *p: tuple(sum(c) / len(p) for c in zip(*p))
    for s in "lr":
        ankle, calf, foot = P[s + "talus"], at["calf" + s], at["foot" + s]
        f = (calf[1] - (ankle[1] - floor) * WIDE) / (calf[1] - foot[1])      # his ankle is higher than the bone here: so that the soles are on the ground
        to = plus(calf, sub(foot, calf), f)
        limb([s + "femurYZ", s + "femurX", s + "tail"], P[s + "femurYZ"], P[s + "tibia"], at["thigh" + s], calf, leg, leg)
        limb([s + "tibia"], P[s + "tibia"], ankle, calf, to, leg, 1.0)
        d = D[s + "talus"]
        out[s + "talus"] = (ankle, between((d[0], 0, d[2]), (0, 0, -1)), (0, 1, 0), 1.0, to, 1.0, 1.0, 1.0)
        limb([s + "humerus", s + "humerusX"], P[s + "humerus"], P[s + "radius"], at["bicep" + s], at["forearm" + s], arm, fore)
        limb([s + "radius", s + "radiusX"], P[s + "radius"], P[s + "hand"], at["forearm" + s], at["hand" + s], fore, 1.0)
        a2, a4, to2, to4 = P[s + "_d2_j1"], P[s + "_d4_j1"], at["middle01" + s], at["third01" + s]
        side, to_side = sub(a2, a4), sub(to2, to4)
        palm, want = sub(mid(a2, a4), P[s + "hand"]), sub(mid(to2, to4), at["hand" + s])
        R = frames(palm, side, want, to_side)
        out[s + "hand"] = out[s + "hang_tag_bone"] = (P[s + "hand"], R, unit(palm), size(want) / size(palm) / WIDE, at["hand" + s], 1.0, 1.0, 1.0)
        for d, k in (("_d1", "thumb"), ("_d2", "middle"), ("_d4", "third")):
            one, two = P[s + d + "_j1"], P[s + d + "_j2"]
            h1, h2, h3 = (at[k + e + s] for e in ("01", "02", "03"))
            def turn(before, long, want):                 # the thumb: as the palm is turned, then the shortest way
                return times(between(turned(before, long), want), before) if k == "thumb" else frames(long, side, want, to_side)
            long, want, more = sub(two, one), sub(h2, h1), D[s + d + "_j2"]
            q = turn(R, long, want)
            out[s + d + "_j1"] = (one, q, unit(long), size(want) / size(long) / WIDE, h1, 1.0, 1.0, 1.0)
            out[s + d + "_j2"] = (two, turn(q, more, sub(h3, h2)), unit(more), 1.0, h2, 1.0, 1.0, 1.0)
    return out


def put(how, v):
    a, R, along, more, to, thick, then, long = how
    v = sub(v, a)
    far = dot(v, along)
    wide = thick if thick == then else thick + (then - thick) * min(1.0, max(0.0, 2 * far / long - 1))     # the end begins half way
    v = plus(tuple(wide * x for x in v), along, far * (more - wide))
    return plus(to, turned(R, v) if R else v, WIDE)


def two_bones(on, v, there, index, at):
    """A point here hangs on two bones at most: [(bone here, how much)], the bigger one first."""
    w = {}
    for i, f in on:
        k = TO[there[i][0]]
        if k[:-1] in ("middle02", "third02", "thumb02"):
            end = k[:-2] + "3" + k[-1]
            if abs(v[0]) > abs(at[end][0]) + 0.3: k = end
        elif k[:-1] == "foot":                            # the front of the foot rolls
            toes = "toes" + k[-1]
            part = min(1.0, max(0.0, (at[toes][2] + 3 - v[2]) / 6))
            if part: w[toes] = w.get(toes, 0) + f * part
            f *= 1 - part
        w[k] = w.get(k, 0) + f
    best = sorted(w.items(), key=lambda x: -x[1])[:2]
    s = sum(f for _, f in best)
    return [(index[k], f / s) for k, f in best if f > 0.002 * s]


# ---------------------------------------------------------------- fewer triangles

def fewer(verts, tris, goal):
    """verts: [(place, normal, (u, v), bones)]; takes points away where it shows least, until `goal` triangles are left. A point goes to one of its
    neighbours, which stays as it is; along a seam or a border only along that. verts stay, the triangles come back."""
    spot, name = [], {}
    for v in verts: spot.append(name.setdefault(tuple(round(c, 3) for c in v[0]), len(name)))
    at = [None] * len(name)
    for s, v in zip(spot, verts): at[s] = v
    face = {i: t for i, t in enumerate(tris) if len({spot[k] for k in t}) == 3}
    of, Q = [set() for _ in at], [[0.0] * 10 for _ in at]
    def plane(q, n, d, f):
        a, b, c = n
        for i, x in enumerate((a * a, a * b, a * c, a * d, b * b, b * c, b * d, c * c, c * d, d * d)): q[i] += f * x
    edges = {}
    for i, t in face.items():
        a, b, c = (at[spot[k]][0] for k in t)
        r = cross(sub(b, a), sub(c, a)); n = unit(r)
        for k in t: plane(Q[spot[k]], n, -dot(n, a), size(r) / 6); of[spot[k]].add(i)
        for x, y in ((0, 1), (1, 2), (2, 0)): edges.setdefault(tuple(sorted((spot[t[x]], spot[t[y]]))), []).append((tuple(sorted((t[x], t[y]))), n))
    for (x, y), l in edges.items():                       # borders and seams keep their line
        if len(l) == 2 and l[0][0] == l[1][0]: continue
        p, q = at[x][0], at[y][0]
        for _, n in l:
            m = unit(cross(sub(q, p), n)); f = dot(sub(q, p), sub(q, p)) * (2.0 if len(l) != 2 else 0.4)
            plane(Q[x], m, -dot(m, p), f); plane(Q[y], m, -dot(m, p), f)
    def far(q, p):
        x, y, z = p
        return q[0] * x * x + 2 * q[1] * x * y + 2 * q[2] * x * z + 2 * q[3] * x + q[4] * y * y + 2 * q[5] * y * z + 2 * q[6] * y + q[7] * z * z + 2 * q[8] * z + q[9]
    def apart(a, b):
        a, b = dict(at[a][3]), dict(at[b][3])
        return sum(abs(a.get(k, 0) - b.get(k, 0)) for k in {*a, *b})
    near = lambda s: {spot[k] for i in of[s] for k in face[i]} - {s}
    def border(s):
        many = {}
        for i in of[s]:
            for k in face[i]:
                if spot[k] != s: many[spot[k]] = many.get(spot[k], 0) + 1
        return any(n == 1 for n in many.values())
    def swap(v, u):
        """Which corner of u each corner of v becomes, or None if v can't go there."""
        way, both, mine = {}, 0, set()
        for i in of[v]:
            t = face[i]
            w = next(k for k in t if spot[k] == v)
            x = [k for k in t if spot[k] == u]
            mine.add(w)
            if x:
                both += 1
                if way.setdefault(w, x[0]) != x[0]: return None
        if not 0 < both < 3 or mine - set(way) or len(near(v) & near(u)) != both or (both == 2 and border(v)): return None
        p = at[u][0]
        for i in of[v]:
            t = face[i]
            if any(spot[k] == u for k in t): continue
            old = [at[spot[k]][0] for k in t]; new = [p if spot[k] == v else at[spot[k]][0] for k in t]
            a, b = (cross(sub(q[1], q[0]), sub(q[2], q[0])) for q in (old, new))
            if dot(unit(a), unit(b)) < 0.35 or size(b) < 1e-4: return None
        return way
    age, heap = [0] * len(at), []
    def ask(v):
        age[v] += 1
        l = sorted(((max(0.0, far([x + y for x, y in zip(Q[v], Q[u])], at[u][0])) + 1e-3 * size(sub(at[u][0], at[v][0]))) * (1 + 3 * apart(u, v)), u) for u in near(v))
        best = next((x for x in l if swap(v, x[1]) is not None), None)
        if best: heapq.heappush(heap, (best[0], v, age[v], best[1]))
    for v in range(len(at)):
        if of[v]: ask(v)
    while len(face) > goal and heap:
        _, v, a, u = heapq.heappop(heap)
        if a != age[v] or not of[v]: continue
        way = swap(v, u)
        if way is None: ask(v); continue
        for i in list(of[v]):
            t = tuple(way[k] if spot[k] == v else k for k in face[i])
            if len({spot[k] for k in t}) < 3:
                for k in face[i]: of[spot[k]].discard(i)
                del face[i]
            else:
                face[i] = t
                of[u].add(i)
        of[v] = set(); age[v] += 1
        Q[u] = [x + y for x, y in zip(Q[v], Q[u])]
        for w in near(u) | {u}: ask(w)
    return list(face.values())


# ---------------------------------------------------------------- the other game's kind of drawing list

def pad32(b): return bytes(b) + bytes(-len(b) % 32)


def list_of(verts, tris):
    """One part: header and drawing list, colours, places (with two bones), places in the picture. Each corner has the directions of the relief too."""
    side = [((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)) for _ in verts]
    for t in tris:
        (a, _, p, _), (b, _, q, _), (c, _, r, _) = (verts[k] for k in t)
        x, y, d1, d2 = sub(b, a), sub(c, a), (q[0] - p[0], q[1] - p[1]), (r[0] - p[0], r[1] - p[1])
        d = d1[0] * d2[1] - d2[0] * d1[1]
        if abs(d) < 1e-9: continue
        u = unit(tuple((m * d2[1] - n * d1[1]) / d for m, n in zip(x, y)))
        v = unit(tuple((n * d1[0] - m * d2[0]) / d for m, n in zip(x, y)))
        for k in t: side[k] = plus(side[k][0], u), plus(side[k][1], v, -1)
    place, uv, corner, new = {}, {}, {}, {}
    for k in sorted({k for t in tris for k in t}):
        p, n, t, on = verts[k]
        i, j, w = on[0][0], on[-1][0], max(1, min(255, round(255 * on[0][1])))
        n = unit(n)
        s = unit(plus(side[k][0], n, -dot(side[k][0], n)))
        if s == (0.0, 0.0, 0.0): s = unit(cross((0, 1, 0), n))
        b = cross(n, s)
        if dot(b, side[k][1]) < 0: b = tuple(-x for x in b)
        c = tuple(round(64 * x) for v in (n, s, b) for x in v)
        p = place.setdefault(struct.pack(">3f4B", *p, i, j, w, 0), len(place))
        t = uv.setdefault(tuple(max(-32768, min(32767, round(4096 * x))) for x in t), len(uv))
        new[k] = corner.setdefault((p, c, t), len(corner))
    q = [t for t in (tuple(new[k] for k in t) for t in tris) if len(set(t)) == 3]
    st, corner, dl = glm2wii.strips(q), list(corner), bytearray()
    for s in st:
        dl += struct.pack(">BH", 0x9A, len(s))
        for i in s: (p, c, t) = corner[i]; dl += struct.pack(">H9b2H", p, *c, 0, t)
    bl = [pad32(x) for x in (dl + b"\0", b"\xff" * 4, b"".join(place), b"".join(struct.pack(">2h", *t) for t in uv))]
    n = sum(map(len, st))
    head = (n, n - 2 * len(st), len(st) // 4, len(st))
    return struct.pack(">6HI4I", *head, 0, 144, 0, *map(len, bl)) + b"".join(bl), head


def flat_relief(like):
    """A small picture of the kind reliefs are, without any: the colour that stands for straight up."""
    f, w, h, _ = struct.unpack_from(">4I", like, 0)
    if f != 0x4B: raise ValueError("another relief than expected")
    many = {}
    for k in range(32, 32 + 2 * w * h, 2): many[like[k:k + 2]] = many.get(like[k:k + 2], 0) + 1
    body = max(many, key=many.get) * (32 * 32 + 16 * 16 + 8 * 8)
    return struct.pack(">8I", 0x4B, 32, 32, len(body), 0, 2 << 16, 0, 0) + body


def known(b, name, holes=False):
    """A .tga says nowhere what it is, and ffmpeg can't guess it: as a .ppm. The others as they are. holes: where one sees through it there (the ends
    of hair) it gets the colour it has elsewhere."""
    if not name.endswith(".tga"): return b
    skip, _, kind, w, h, deep, how = struct.unpack_from("<3B9x2H2B", b)
    if kind not in (2, 10) or deep not in (24, 32): raise ValueError("a .tga of another kind")
    n, o = deep // 8, 18 + skip
    if kind == 10:                                        # packed: runs of one point, and rows of points as they are
        out, k = bytearray(), o
        while len(out) < n * w * h:
            many = (b[k] & 127) + 1
            if b[k] & 128: out += b[k + 1:k + 1 + n] * many; k += 1 + n
            else: out += b[k + 1:k + 1 + n * many]; k += 1 + n * many
        b, o = out, 0
    px = bytearray(3 * w * h)
    for c in range(3): px[c::3] = b[o + 2 - c:o + n * w * h:n]
    if holes and n == 4:
        clear = b[o + 3:o + n * w * h:n]
        solid = [i for i in range(0, w * h, 7) if clear[i] > 200] or [0]
        mean = bytes(sum(px[3 * i + c] for i in solid) // len(solid) for c in range(3))
        for i in range(w * h):
            if clear[i] < 128: px[3 * i:3 * i + 3] = mean
    rows = range(h) if how & 32 else range(h - 1, -1, -1)
    return b"P6\n%d %d 255\n" % (w, h) + b"".join(px[3 * w * y:3 * w * (y + 1)] for y in rows)


CLOTH = re.compile("cape|cloak|skirt|robe|hood|tabard|cloth|scarf|dress")


def surfaces(which, shown, two_sides):
    """For those without lines in SKINS: {picture there: (surface, picture here, size, kind)} and {picture: how many triangles it may have}.
    Cloth is seen from both sides; the more of him a picture covers, the bigger it is and the more triangles it gets, the head some more."""
    tag, area, count, names = "MD" + WHO[which][15:].capitalize(), {}, {}, {}
    for p, pic in shown:
        for k in p["tri"]:
            a, b, c = (p["place"][i] for i in k)
            area[pic] = area.get(pic, 0) + size(cross(sub(b, a), sub(c, a))) / 2
        count[pic] = count.get(pic, 0) + len(p["tri"])
        names.setdefault(pic, []).append(p["name"])
    whole, out = sum(area.values()), {}
    head = {pic for pic in names if pic.split("/")[1].startswith(("head", "face")) or any(re.match("head$|heada$|face|helmet|head_mask", n) for n in names[pic])}
    for pic in area:
        part, base = area[pic] / whole, "".join(w.capitalize() for w in re.split("[_-]", pic.split("/")[1]))
        kind = "cloth_of" if pic in two_sides or pic in THIN or any(CLOTH.search(n) for n in names[pic] + [pic.split("/")[1]]) else "body_of"
        big = FINE.get(pic) or (512 if part > 0.2 or pic in head else 256 if part > 0.05 else 128 if part > 0.01 else 64)
        name = tag + "_" + base
        if pic.split("/")[0] != BODIES[which][1].lower() and any(x[0] == name or p != pic and p.split("/")[1] == pic.split("/")[1] for p, x in [(p, out.get(p, ("",))) for p in area]): name += "Of" + pic.split("/")[0].replace("_", "").capitalize()
        out[pic] = (name, name + ("_C" if kind != "body_of" else ""), big, kind)
    want, left, goal = {k: math.sqrt(count[k] * area[k]) * (1.6 if k in head else 1) for k in area}, FACES, {}
    while want:                                           # who has fewer than his share keeps all of his, the others share the rest
        few = [k for k in want if count[k] <= left * want[k] / sum(want.values())]
        if not few:
            goal.update({k: max(60, int(left * f / sum(want.values()))) for k, f in want.items()})
            break
        for k in few: goal[k] = count[k]; left -= count[k]; del want[k]
    return out, goal


HEADS = {"shaak_ti/face", "shaak_ti/lekku", "kreia/body", "luminara/robe", "ezrabridger/body", "8thbrother/body"}


def sharp(wii, data, ffmpeg, most):
    """The picture as big as Movie Duels has it (up to `most`), for the graphics card alone: the port shows LightsaberDuelsPC_textures/tex_<size>_<fingerprint>_<kind>.bmp
    in place of the game's. Without it he only looks less sharp, so nothing here stops him."""
    if not most: return
    try:
        w, h = struct.unpack_from(">2I", wii, 4)
        n = 0xCBF29CE484222325
        for x in wii[32:32 + w * h // 2]: n = (n ^ x) * 0x100000001B3 & 0xFFFFFFFFFFFFFFFF
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "LightsaberDuelsPC_textures")
        name = os.path.join(folder, "tex_%dx%d_%016X_14.bmp" % (w, h, n))
        if os.path.exists(name): return
        os.makedirs(folder, exist_ok=True)
        size = "scale='min(iw,%d)':'min(ih,%d)':flags=lanczos" % (most, most)
        b = subprocess.run([ffmpeg, "-v", "error", "-i", "-", "-vf", size, "-frames:v", "1", "-pix_fmt", "bgr24", "-c:v", "bmp", "-f", "image2pipe", "-"], input=data, stdout=subprocess.PIPE, check=True).stdout
        if b[:2] != b"BM": raise ValueError("no picture came out")
        with open(name + ".tmp", "wb") as f: f.write(b)
        os.replace(name + ".tmp", name)
    except Exception as e:
        print("a sharp picture could not be kept (%r)" % e)


def down_the_arm(there, surface):
    """How far down the arm a point (as the .glm has it) lies: 0 shoulder, 1 wrist; and the way from one to the other."""
    P = {n: p for n, p, _ in there}
    a, b = seen(P[surface[0] + "humerus"]), seen(P[surface[0] + "hand"])
    long = sub(b, a)
    return lambda p: dot(sub(p, a), long) / dot(long, long), long


def shorter(p, there, end):
    """A sleeve that ends further up."""
    far, long = down_the_arm(there, p["name"])
    f = [far(v) for v in p["place"]]
    lo, hi = min(f), max(f)
    k = (hi - end) / (hi - lo)
    return dict(p, place=[plus(v, long, -k * (x - lo)) if x > lo else v for v, x in zip(p["place"], f)])


def tighter(p, there, end, wide):
    """A sleeve that gets narrower towards its end."""
    P = {n: seen(q) for n, q, _ in there}
    bones, out = [P[p["name"][0] + n] for n in ("humerus", "radius", "hand")], []
    far, _ = down_the_arm(there, p["name"])
    f = [far(v) for v in p["place"]]
    lo = min(f)
    for v, x in zip(p["place"], f):
        near = []
        for a, b in zip(bones, bones[1:]):
            way = sub(b, a)
            q = plus(a, way, max(0.0, min(1.0, dot(sub(v, a), way) / dot(way, way))))
            near.append((size(sub(v, q)), q))
        r, q = min(near)
        k = min(1.0, max(0.0, (x - lo) / (end - lo) * 1.5))
        most = wide + (1 - k) * max(0.0, r - wide)
        out.append(plus(q, sub(v, q), most / r) if r > most else v)
    return dict(p, place=out)


def beyond(p, there, start):
    far, _ = down_the_arm(there, p["name"])
    return dict(p, tri=[k for k in p["tri"] if min(far(p["place"][i]) for i in k) >= start])


def body(r, t, say, which="maul_cyber_tcw", skin=None):
    where, tool = M.md_folder(), shutil.which("ffmpeg")
    if not where or not tool: raise ValueError("no Movie Duels or no ffmpeg on this PC")
    top, parts = "models/players/", {}
    archive, model, usual, _ = BODIES[which]
    with zipfile.ZipFile(os.path.join(where, archive)) as z, zipfile.ZipFile(os.path.join(where, BONES)) as zb:
        here = {n.lower(): n for n in z.namelist()}
        glm = z.read(here[top + model + "/model.glm"])
        worn = dict(l.strip().lower().split(",", 1) for l in z.read(here[top + model + "/" + (skin or "model_" + usual + ".skin")]).decode("latin1").splitlines() if "," in l)
        there = bones_of(zb, next(n for n in zb.namelist() if n.lower() == glm2wii.cstr(glm[72:136]).lower() + ".gla"))
        a = t.get(PATTERN + ".mdl")
        him = M.Anim(t.get("a001_pcjedi.anm"), t.get("a001_pcjedi.ang"))
        index = {b["name"][7:].lower(): i for i, b in enumerate(him.bones)}
        at = {n: struct.unpack_from(">3f", a, u32(a, 0x5C) + 16 * i) for n, i in index.items()}
        hang, names, tree = weights(glm), {}, struct.unpack_from("<i", glm, 156)[0]
        for i in range(struct.unpack_from("<i", glm, 152)[0]):
            names[glm2wii.cstr(glm[tree:tree + 64])] = i
            tree += 144 + 4 * struct.unpack_from("<i", glm, tree + 140)[0]
        shown, drawn, two_sides, holes = [], {}, set(), set()           # drawn: how the surfaces there are
        for n in here:
            if n.endswith(".shader"): drawn.update((k.lower(), v) for k, v in re.findall(r"(?m)^\s*([\w/.-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", re.sub("//[^\n]*", "", z.read(here[n]).decode("latin1"))))
        there_is = lambda pic: next((top + pic.removesuffix("_own") + e for e in (".jpg", ".png", ".tga") if top + pic.removesuffix("_own") + e in here), None)
        def seen_as(pic):                                 # some surfaces have another one's picture
            if pic in SAME: return SAME[pic]
            how = drawn.get(top + pic, "")
            other = re.search(r"(?i)\bmap\s+" + top + r"([\w/-]+)", how)
            other = other[1].lower() if other and not there_is(pic) else pic
            if re.search(r"(?i)cull\s+(twosided|disable|none)", how): two_sides.add(other)
            if re.search(r"(?i)alphafunc|^[^}]*gl_src_alpha\s+gl_one_minus_src_alpha", how): holes.add(other)
            return other
        for p in glm2wii.load_model(glm):
            pic = worn.get(p["name"].lower(), "*off")
            if not p["flags"] & 1 and not p["name"].endswith("_off") and pic.startswith(top) and p["tri"] and p["name"] not in UNSEEN.get(which, ()):
                pic = pic[len(top):].rsplit(".", 1)[0]
                if p["name"] in SLEEVE.get(which, ((), 0))[0]: p = tighter(shorter(p, there, SLEEVE[which][1]), there, *SLEEVE[which][1:])
                shown.append((dict(p, on=hang[names[p["name"]]]), OWN.get((which, p["name"]), seen_as(pic))))
        for other, dress, some, start in GRAFT.get(which, ()):
            glm = z.read(here[top + other + "/model.glm"])
            look = dict(l.strip().lower().split(",", 1) for l in z.read(here[top + other + "/model_" + dress + ".skin"]).decode("latin1").splitlines() if "," in l)
            hang, tree = weights(glm), struct.unpack_from("<i", glm, 156)[0]
            for i in range(struct.unpack_from("<i", glm, 152)[0]):
                names[glm2wii.cstr(glm[tree:tree + 64])] = i
                tree += 144 + 4 * struct.unpack_from("<i", glm, tree + 140)[0]
            for p in glm2wii.load_model(glm):
                if p["name"] not in some or p["flags"] & 1: continue
                if start is not None: p = beyond(p, there, start)
                shown.append((dict(p, on=hang[names[p["name"]]]), seen_as(look[p["name"].lower()][len(top):].rsplit(".", 1)[0])))
        skins, goal = ({pic: SKINS[pic] for _, pic in shown}, None) if all(pic in SKINS for _, pic in shown) else surfaces(which, shown, two_sides)
        how = poses(there, at, min(v[2] for p, _ in shown for v in p["place"]) + SINK.get(which, 0) / WIDE, STURDY.get(which, (1, 1, 1, 1)))
        for p, pic in shown:
            verts, tris = parts.setdefault(pic, ([], []))
            first = len(verts)
            for v, m, uv, on in zip(p["place"], p["normal"], p["uv"], p["on"]):
                v, m, q, s = seen(v), seen(m), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
                for i, f in on:
                    h = how[there[i][0]]
                    q, s = plus(q, put(h, v), f), plus(s, turned(h[1], m) if h[1] else m, f)
                verts.append((q, unit(s), uv, two_bones(on, q, there, index, at)))
            for k in p["tri"]:
                x, y, w = (verts[first + i] for i in k)
                out = cross(sub(y[0], x[0]), sub(w[0], x[0]))
                if size(out) > 1e-6: tris.append(tuple(first + i for i in (k if dot(out, plus(plus(x[1], y[1]), w[1])) > 0 else (k[0], k[2], k[1]))))
        pics = []
        for p in parts:
            n, b = there_is(p), None
            if n: b = z.read(here[n])
            else:                                         # eyes and teeth that several have lie in another archive
                for other in sorted(x for x in os.listdir(where) if x.lower().startswith("md_") and x.lower().endswith(".pk3")):
                    with zipfile.ZipFile(os.path.join(where, other)) as zo:
                        n = next((x for x in zo.namelist() if x.lower().rsplit(".", 1)[0] == top + p and x.lower().endswith((".jpg", ".png", ".tga"))), None)
                        if n: b = zo.read(n); break
                else: raise ValueError("no picture " + p)
            b, full = known(b, n.lower(), p in holes and p not in SKINS), skins[p][2]
            wii = glm2wii.picture(b, tool, full if full < 512 or p in HEADS or "head" in p else 256)      # room for more triangles: what one sees is the big one
            sharp(wii, b, tool, 2048 if full > 256 else 1024 if full > 64 else 0)
            pics.append((skins[p][1], wii))
    many = sum(len(q) for _, q in parts.values())
    part = {p: len(q) * LESS.get(p, 1) for p, (_, q) in parts.items()}
    a, new, total = on_pattern(t, {p: (verts, fewer(verts, tris, goal[p] if goal else max(60, int(part[p] * FACES // sum(part.values()))))) for p, (verts, tris) in parts.items()}, [skins[p][0] for p in parts])
    say("%s: %d of %d triangles, %d + %d bytes" % (which, total[1], many, len(a), len(new)))
    return bytes(a), bytes(new), pics + [(FLAT, flat_relief(t.get("A001_Darthmaul_Body_N.tex")))], {name: (kind, pic) for name, pic, _, kind in skins.values()}


def on_pattern(t, parts, called):
    """The pattern with other drawn parts: {part: (points, triangles)} and what their surfaces are called -> .mdl, .mdg, (corners, triangles, ...)."""
    a, g = bytearray(t.get(PATTERN + ".mdl")), t.get(PATTERN + ".mdg")
    olds = [u32(a, u32(a, 0x68) + 4 * i) for i in range(struct.unpack_from(">H", a, 6)[0])]
    end = max(o + 32 + sum(struct.unpack_from(">4I", g, o + 16)) for o in olds if o)
    new, places, total = bytearray(g[:32]), [], [0] * 4
    for p, (verts, tris) in parts.items():
        d, head = list_of(verts, tris)
        places.append(len(new)); new += d
        total = [x + y for x, y in zip(total, head)]
    by, shade = len(new) - end, bytearray(g[end:])        # the shadow: the pattern's
    struct.pack_into(">2I", shade, 8, *(x + by for x in struct.unpack_from(">2I", shade, 8)))
    know, k = u32(a, 0x60), struct.unpack_from(">H", a, 0x0C)[0]
    stay = [x for x in (bytes(a[know + 16 * i:know + 16 * i + 16]) for i in range(k)) if x[:2] not in (b"\0\2", b"\0\5")]      # no swinging cloth on him, and nothing for it to swing against
    hull = next((u32(x, 4) for x in stay if x[:2] == b"\0\x08"), 0)
    if len(stay) != 3 or not hull or u32(a, hull + 4) != end or struct.unpack_from(">H", a, 4)[0] != 1: raise ValueError("another body than expected")
    a[know:know + 16 * k] = b"".join(stay).ljust(16 * k, b"\0")
    struct.pack_into(">I", a, hull + 4, len(new))
    new += shade
    a += bytes(-len(a) % 16)
    struct.pack_into(">I", a, 0x68, len(a))
    a += b"".join(struct.pack(">I", o) for o in places)
    struct.pack_into(">I", a, 0x54, len(a))
    text, s = b"", len(a) + 4 * len(parts)
    for n in called:
        a += struct.pack(">I", s + len(text))
        text += n.encode() + b"\0"
    a += M.pad(text, 16)
    struct.pack_into(">H", a, 6, len(parts))
    struct.pack_into(">2H", a, 0x0C, len(stay), len(parts))
    struct.pack_into(">2I2H", a, 0x14, *total)
    return bytes(a), bytes(new), total


def look_of(roster, t):
    return {name: (getattr(roster, kind), pic, FLAT) for name, (kind, pic) in t.kinds.items()}


class Also:
    """The other game's archive with some more files."""
    def __init__(self, t, files, kinds=()):
        self.t, self.files = t, {k.lower(): v for k, v in files.items()}
        self.kinds = dict(kinds)
        self.e = dict(t.e, **{k: None for k in self.files})
    def get(self, name): return self.files[name.lower()] if name.lower() in self.files else self.t.get(name)


def with_body(r, t, say, which="maul_cyber_tcw", **more):
    try:
        a, g, pics, kinds = body(r, t, say, which, **more)
    except Exception as e:
        say("%s could not be read from Movie Duels (%r)" % (which, e))
        return None
    return Also(t, dict([(WHO[which] + ".mdl", a), (WHO[which] + ".mdg", g)] + [(n + ".tex", b) for n, b in pics]), kinds)
