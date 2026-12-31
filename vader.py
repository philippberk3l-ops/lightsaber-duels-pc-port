"""Darth Vader, a download of his own: one more fighter beside the MagnaGuard, put together from files on your own disc: Vader's model
and bones (the game has them, but no part of it uses them), Anakin's moves, his own strength and a red saber. Nothing of the game is in
here, and what comes out stays on your PC. magnaguard.py calls add() when this file lies beside it; without it he isn't there."""
import math, re, struct, zlib
import magnaguard as M
from magnaguard import ANA, WEAPON, Anim, u32

HIS, STAFFW, CODE, PLACE = "VDR_DarthVader", "W055_VdrSaber", "vdr", ("232.0", "140.0", "0.0")   # beside Grievous

WHO = "A068_DarthVader_FRONT"
SIDE = lambda v, a: {v % s: a % s for s in "LR"}
LIKE = {"Root": "Root", "LVE": "LVE", "world": "World", "pelvis": "Pelvis", "SteeringWheel": "SteeringWheel", "waist": "Waist", "spine": "Spine01", "chest": "Chest",
        "neck": "Neck", "Head": "Head", "Weapon": "R_Prop1"}
for v, a in (("thigh%s", "Thigh%s"), ("calf%s", "Calf%s"), ("foot%s", "Foot%s"), ("toes%s", "%s_Toe"), ("Clav%s", "%s_Clavicle"), ("bicep%s", "Bicep%s"),
             ("forearm%s", "Forearm%s"), ("hand%s", "Hand%s")):
    LIKE.update(SIDE(v, a))
for v, a in (("index", "Index"), ("Middle", "Middle"), ("Pinky", "Pinky"), ("Third", "Ring"), ("thumb", "Thumb")):
    for i in (1, 2, 3):
        LIKE.update(SIDE("%s0%d%%s" % (v, i), "%%s_%s0%d" % (a, i)))
STILL = (0, 0, 0, 16383)
# Cutscenes start a second move at a bone they name ("Spine01": the upper body only, "HeadAnims": the face). A name he does not have
# would pull his whole body apart, so he gets the missing ones as extra bones that carry nothing: (name, the bone it hangs on)
EXTRA = [("HeadAnims", "Head"), ("LipAnims", "Head"), ("Jaw", "Head"), ("Spine02", "spine"), ("Spine03", "spine"), ("ArmSteeringWheel", "ClavR"),
         ("L_ForeArmRoll", "forearmL"), ("R_ForeArmRoll", "forearmR"), ("L_Prop1", "handL")]
FIST = (-9.87, -2.56, 0.1)                                # from his right hand to the middle of the closed fingers (his hand is bigger than Anakin's; the model's own place for the weapon is beside them)
# His own surfaces are not on the disc: dark ones of the game's own instead. True: shiny, drawn the way the game draws eyes, with a mirrored room in it
LOOK = {"A002_Head": ("CW_MidGrey_C.tex", True, 0.58), "A002_Darthvader_Metal": ("CW_MidGrey_C.tex", True, 0.58), "A002_eyes": ("P_Black_C.tex", True, 1),
        "A002_Darthvader_Leather": ("CW_MidGrey_C.tex", True, 0.43), "A002_Darthvader_Body": ("R_Aug07Demo_008.tex", False, 1), "A002_Cloth": ("R_Aug07Demo_008.tex", False, 1),
        "A002_ControlPanel": ("DF_GenericPanel1_C.tex", False, 1), "A002_zChain": ("VB_GenMetDark_C.tex", False, 1),
        "VaderSaber_Main": ("W_KitFistoSaber_C.tex", True, 1), "VaderSaberCull": ("P_Black_C.tex", True, 1)}
BOTH = ("A002_Darthvader_Body", "A002_Cloth", "A002_zChain")   # cape and robe are one thin layer: seen from inside too, as the game does it with Dooku's
CLOTH = (0x20, 0xF620)                                    # the parts of his model without shine (for his picture)
HILT = "W0055_VaderSaber"                                 # his own, from the disc


def darker(t, k):
    """The same picture, darker: only the two colours of each 4x4 points change."""
    if k == 1: return t
    out = bytearray(t)
    low = lambda c: int((c >> 11) * k) << 11 | int((c >> 5 & 63) * k) << 5 | int((c & 31) * k)
    for o in range(32, len(t) - 7, 8):
        a, b, bits = struct.unpack_from(">HHI", t, o)
        p, q = low(a), low(b)
        if a > b and p < q: p, q, bits = q, p, bits ^ 0x55555555
        if a > b and p == q: bits = 0
        if a <= b and p > q: p = q
        struct.pack_into(">HHI", out, o, p, q, bits)
    return bytes(out)


def shiny(like, name):
    b = like[4:]
    for old, new in ((b"A_Anakin_Eye_Env", name), (b"A_AnakinHead_C", name), (b"A_AnakinHead_N", b"")):
        b = b.replace(old + bytes(32 - len(old)), new.ljust(32, b"\0"))
    return struct.pack("<I", zlib.crc32(b)) + b


def both(like, name):
    """A surface that is drawn from both sides: Dooku's, with another picture and without his fine relief."""
    b = like[4:]
    for old, new in ((b"a_Dooku_Body_DS", name), (b"A_Dooku_Body_C", name), (b"A_Dooku_Body_N", b"")):
        if old + bytes(32 - len(old)) not in b: raise ValueError("another surface than expected")
        b = b.replace(old + bytes(32 - len(old)), new.ljust(32, b"\0"))
    return struct.pack("<I", zlib.crc32(b)) + b


# Sounds: from a Movie Duels on this PC, only read, and they stay here. Without it he sounds like Anakin.
VOICE, SABER = ("MD_Models_OT-ST.pk3", "sound/chars/darthvader/misc/"), ("MD_Hilts.pk3", "sound/weapons/saber/")
FROM_MD = {"flinch01": (VOICE, "pain25"), "flinch02": (VOICE, "pain50"), "flinch03": (VOICE, "pain75"), "flinch04": (VOICE, "pushed1"),
           "grunt01": (VOICE, "combat1"), "grunt02": (VOICE, "combat2"), "grunt03": (VOICE, "combat3"),
           "heavy01": (VOICE, "anger2"), "heavy02": (VOICE, "anger3"), "death01": (VOICE, "death1"), "death02": (VOICE, "death2"),
           "swing01": (SABER, "vaderhup1"), "swing02": (SABER, "vaderhup2"), "swing03": (SABER, "vaderhup3"), "swing04": (SABER, "vaderhup4"),
           "spin": (SABER, "vaderspin"), "on": (SABER, "vader_saber_on"), "off": (SABER, "saberoff"), "hum": (SABER, "saberhumvader"),
           "breath": (("MD_Weapons.pk3", "sound/chars/darthvader/misc/"), "breathing")}
SWING = ("swing01", "swing02", "swing03", "swing04")
EVENTS = {"SaberStrikeHoz": (255, 5000, 10000, 0.95, 1.05, SWING), "SaberStrikeVert": (255, 5000, 10000, 0.92, 1.02, SWING),
          "SaberStrikeSpecial": (255, 5000, 10000, 0.95, 1.0, ("spin",)), "SaberStab": (255, 5000, 10000, 1.0, 1.08, SWING),
          "SaberReturnIdle": (110, 4000, 9000, 0.82, 0.92, SWING), "SaberOn": (230, 0, 4000, 1.0, 1.0, ("on",)), "SaberOff": (230, 0, 4000, 1.0, 1.0, ("off",)),
          "Flinch": (255, 0, 4000, 0.98, 1.02, ("flinch01", "flinch02", "flinch03", "flinch04")), "Grunt": (230, 0, 4000, 0.98, 1.02, ("grunt01:0.12", "grunt02:0.12", "grunt03:0.12")),
          "HeavyGrunt": (255, 0, 4000, 0.98, 1.02, ("heavy01:0.4", "heavy02:0.4")), "Death": (255, 0, 5000, 1.0, 1.0, ("death01", "death02")),
          "Hum": (130, 0, 5000, 1.0, 1.0, ("hum",))}


# How he fights: slower than Anakin, but every stroke counts for more, hits hardly push him back, and he parries instead of jumping aside.
STRONG = {"speed": 0.86, "secondaryspeed": 0.92, "returnanimspeed": 0.90, "damagemultiplier": 1.35}
STEADY = 0.6                                              # how far a hit pushes him, against Anakin
WALK = {"RunSpeed": ["380.0"], "WalkSpeed": ["84"], "StrafeSpeed": ["205"], "BlockingSpeed": ["170"], "animatedStrafeSpeed": ["185"],
        "bIsGoodGuy": ["false"], "forceGrabSelectColor": ["GSC_Red"], "reticuleLockColor": ["1", "0", "0", "1"], "reticuleSeekColor": ["0.5", "0", "0", "1"]}
MIND = {"AttackRecoveryTime": {"easy": (1.2, 2.2), "medium": (1.2, 2.2), "hard": (0.6, 0.9), "ultra": (0.2, 0.4)},
        "EvadeAttackChance": {"easy": (0.05, 0.1), "medium": (0.05, 0.1), "hard": (0.1, 0.2), "ultra": (0.25, 0.35)},
        "BehaviourWeightings": {"Evasion": (0.02, 0.05)},
        "ParryChance": {"easy": {"AnyAttack": (0.05, 0.1), "4AnyAxis": (0.3, 0.4), "3SameAxis": (0.4, 0.5)},
                        "medium": {"AnyAttack": (0.2, 0.3), "4AnyAxis": (0.4, 0.5), "3SameAxis": (0.5, 0.6)},
                        "hard": {"AnyAttack": (0.3, 0.4), "4AnyAxis": (0.7, 0.8), "3SameAxis": (0.6, 0.7)}}}


LINES = {"line_in1": (VOICE, "taunt1"), "line_in2": (VOICE, "taunt3"), "line_win1": (VOICE, "victory1"),
         "line_t1": (VOICE, "taunt2"), "line_t2": (VOICE, "taunt4")}
EVENTS.update({"Intro": (255, 0, 9000, 1.0, 1.0, ("line_in1", "line_in2")), "Win": (255, 0, 9000, 1.0, 1.0, ("line_win1",)),
               "Talk": (255, 0, 9000, 1.0, 1.0, ("line_t1", "line_t2"))})


def set_values(g, i, words):
    """Other values for one setting, as many as before."""
    n, at = g.node(i)[0], g.node(i)[3]
    if n != len(words): raise ValueError("%s has %d values" % (g.key(i), n))
    g.vals[at:at + n] = [g.add_word(w) for w in words]


def strokes(g):
    """His strokes: a move is what stands between one "anim" and the next; only those that do damage change."""
    move, done = [], 0
    def finish():
        nonlocal done
        hurt = [float(g.all(i)[0]) for i in move if g.key(i).lower() == "damagemultiplier" and g.all(i)]
        if hurt and hurt[0] > 0:
            done += 1
            for i in move:
                k = STRONG.get(g.key(i).lower())
                if g.key(i) == "DamageStrength" and hurt[0] >= 2 and g.all(i) == ["light"]: set_values(g, i, ["medium"])
                if k and g.all(i): set_values(g, i, ["%.3g" % (float(g.all(i)[0]) * k)])
        move.clear()
    last = None
    for i in range(g.n):
        if g.node(i)[0] == 0xFFFF or g.node(i)[2] == 0xFFFF: finish(); last = None if g.node(i)[0] == 0xFFFF else g.word(g.node(i)[1]); continue
        if g.key(i) == "anim": finish()
        if g.key(i) == "lveScale" and g.all(i): set_values(g, i, ["%.3g" % (float(g.all(i)[0]) * STEADY)])
        move.append(i)
    finish()
    if done < 30: raise ValueError("only %d strokes found" % done)
    g.done = done


def calm(bbi):
    """No twirling of the blade: he always comes in with the quietest of Anakin's three entrances, and after a win he stands ready."""
    by, b = M.Bbi(bbi).by, bytearray(bbi)
    for name, like in (("Intro_SaberOn", "Intro_SaberOn_02"), ("Intro_SaberOn_03", "Intro_SaberOn_02"), ("Win_Taunt", "AttackIdle01")):
        to, at = 0x48 + 48 * by[name]["i"], 0x48 + 48 * by[like]["i"]
        once = b[to + 8:to + 10]                          # whether it goes round: as before
        b[to + 4:to + 48] = b[at + 4:at + 48]
        b[to + 8:to + 10] = once
    return bytes(b)


def mind(g):
    """How he fights when the computer plays him."""
    todo = set()
    def names(d, way=()):
        for k, v in d.items(): names(v, way + (k,)) if isinstance(v, dict) else todo.add(way + (k,))
    names(MIND)
    def go(at, want, way=()):
        for i in g.run(at):
            v = want.get(g.key(i))
            if isinstance(v, dict): go(g.child(i), v, way + (g.key(i),))
            elif v: set_values(g, i, ["%g" % x for x in v]); todo.discard(way + (g.key(i),))
    start = 1 if g.node(0)[2] == 0xFFFF else 0
    top = next(i for i in g.run(start) if g.key(i) == "default")
    go(g.child(top), MIND)
    if todo: raise ValueError("not found: %s" % sorted(todo))


def sounds(say, own=None):
    """own: his sounds from The Force Unleashed. The samples; his breath goes round together with the hum of the blade."""
    keep = M.FROM_MD, M.VOICE, M.RATE
    M.FROM_MD, M.VOICE = FROM_MD, VOICE
    try:
        md = dict(own) if own else M.md_sounds(say)
        if md:                                            # whole sentences: at a lower rate, for the room in memory
            M.FROM_MD, M.RATE = LINES, 12000
            lines = M.md_sounds(say)
            M.RATES.update({k: M.RATE for k in lines})
            md.update(lines)
    finally:
        M.FROM_MD, M.VOICE, M.RATE = keep
    air, hum = md.pop("breath", None), md.get("hum")
    if hum:
        n = ((len(air) if air else 0) + 28800) // 14 * 14 # a breath and a rest of 1.2 s
        f = 4800
        hum = (hum * (1 + (n + f + 2400) // len(hum)))[2400:2400 + n + f]
        if len(hum) == n + f:                             # its end goes over into its beginning: no click
            hum = [int(hum[k] * k / f + hum[n + k] * (1 - k / f)) if k < f else hum[k] for k in range(n)]
        md["hum"] = [max(-32768, min(32767, int(hum[k] * 0.45 + (air[k] if air and k < len(air) else 0)))) for k in range(len(hum) // 14 * 14)]
        say("his breath goes round every %.1f s" % (len(md["hum"]) / M.RATE))
    return md


def bank(r, md):
    """Anakin's sounds without his voice, and Vader's."""
    old = [v for k, v in M.sounds_in(r.get("sfx_ANA_Anakin.gsb")).items() if not k.startswith("cwfx_ana_") and not k.endswith("_wii")]
    keep = M.OWN, M.FROM_GAME
    M.OWN, M.FROM_GAME = "cwfx_VDR_", {}
    try:
        return M.new_bank(r, md, dict(enumerate(old)))
    finally:
        M.OWN, M.FROM_GAME = keep


def events(md):
    keep = M.OWN, M.EVENTS, M.INSTEAD
    M.OWN, M.INSTEAD = "cwfx_VDR_", {}
    M.EVENTS = {"DVader" + k: v for k, v in ((k, v[:5] + (tuple(w for w in v[5] if w.split(":")[0] in md),)) for k, v in EVENTS.items()) if v[5]}
    more, there = M.new_sounds(md, {}), M.EVENTS
    def put(g):
        k = M.OWN, M.EVENTS, M.INSTEAD
        M.OWN, M.EVENTS, M.INSTEAD = "cwfx_VDR_", there, {}
        try:
            add = g.add_section
            g.add_section = lambda name, what: add("VaderPC", what)
            more(g)
        finally:
            M.OWN, M.EVENTS, M.INSTEAD = k
            del g.add_section
    M.OWN, M.EVENTS, M.INSTEAD = keep
    return put, there


def mul(p, q):
    x, y, z, w = p; X, Y, Z, W = q
    return (w * X + x * W + y * Z - z * Y, w * Y - x * Z + y * W + z * X, w * Z + x * Y - y * X + z * W, w * W - x * X - y * Y - z * Z)


def turn(keys, f, at):
    """The turn at frame f, between two keys if need be. at: where the search begins (it only goes on)."""
    while at + 1 < len(keys) and keys[at + 1][0] <= f: at += 1
    a, b = keys[at], keys[min(at + 1, len(keys) - 1)]
    if a[0] >= f or a is b: return a[2], at
    t = (f - a[0]) / (b[0] - a[0])
    s = -1 if sum(x * y for x, y in zip(a[2], b[2])) < 0 else 1
    q = [x * (1 - t) + s * y * t for x, y in zip(a[2], b[2])]
    n = 16383 / math.sqrt(sum(x * x for x in q))
    return tuple(x * n for x in q), at


def cell_place(c):
    """A place as the game keeps it in 8 bytes: three numbers with 15 bits each, and their three sizes in the last two bytes."""
    *n, e = struct.unpack(">4H", c)
    e = (e >> 10 & 31, e >> 5 & 31, e & 31)
    return tuple(0.0 if not n[k] and not e[k] else (-1 if n[k] >> 15 else 1) * (1 + (n[k] & 0x7FFF) / 32768) * 2.0 ** (e[k] - 15) for k in range(3))


def place_cell(p):
    n, sizes = [], 0
    for x in p:
        m, e = math.frexp(abs(x))                         # x = m * 2 ** e, m from a half to one
        k = round((2 * m - 1) * 32768)
        if k == 32768: k, e = 0, e + 1
        if x == 0 or e + 14 < 1: k, e = 0, -14            # too small to be kept: nothing
        if e + 14 > 31: raise ValueError("a place too far away: %r" % (p,))
        n.append(k | (0x8000 if x < 0 and (k or e > -14) else 0))
        sizes = sizes << 5 | e + 14
    return struct.pack(">4H", *n, sizes)


def with_world(keys, world):
    """His root hangs on nothing. In two moves Anakin turns with the bone above it: that turn goes into the root, or he would look the wrong way."""
    out, at = [], 0
    for f, p, q, s in keys:
        w, at = turn(world, f, at)
        if abs(w[3]) < 16380 and p:
            n = math.sqrt(sum(c * c for c in w))
            x, y, z, r = -w[0] / n, -w[1] / n, -w[2] / n, w[3] / n
            v = cell_place(p)
            p = place_cell(((1 - 2 * (y * y + z * z)) * v[0] + 2 * (x * y - r * z) * v[1] + 2 * (x * z + r * y) * v[2],
                            2 * (x * y + r * z) * v[0] + (1 - 2 * (x * x + z * z)) * v[1] + 2 * (y * z - r * x) * v[2],
                            2 * (x * z - r * y) * v[0] + 2 * (y * z + r * x) * v[1] + (1 - 2 * (x * x + y * y)) * v[2]))
            q = mul(tuple(c / 16383 for c in q), tuple(c / 16383 for c in w))
            n = 16383 / math.sqrt(sum(c * c for c in q))
            q = tuple(round(c * n) for c in q)
        out.append((f, p, q, s))
    return out


def moved(ana, him, spans):
    """His bones with Anakin's moves. Both stand the same way when nothing turns, so a turn means the same for both; where Anakin has
    more bones on the way (upper arm, its roll, lower arm), theirs are put together."""
    up = {b["name"]: ana.bones[b["parent"]]["name"] if b["parent"] != 255 else None for b in ana.bones}
    like = {b["name"]: ("z_A000_" + LIKE[b["name"][7:]]) if b["name"][7:] in LIKE else None for b in him.bones}
    out = []
    for b in him.bones:
        src, top = like[b["name"]], like[him.bones[b["parent"]]["name"]] if b["parent"] != 255 else None
        flag, name = b["flag"], (src or b["name"])
        if src is None:                                   # shoulder plates and the like: as the model has them
            out.append(dict(name=name, head=b["head"], parent=b["parent"], flag=flag, keys=[(0, None, STILL, None), (ana.frames - 1, None, STILL, None)])); continue
        way, x = [], src
        while x and x != top:
            way.append(x); x = up[x]
        if b["parent"] != 255 and x is None:
            raise ValueError("no way from %s to %s" % (src, top))
        if b["parent"] == 255: way = [src]
        sets = [M.needed(ana.by[w]["keys"], spans) for w in way]          # from the bone upwards
        if len(sets) == 1:
            keys = sets[0]
        else:
            at, keys = [0] * len(sets), []
            for f in sorted({k[0] for s in sets for k in s}):
                q = None
                for i, s in enumerate(sets):              # stored turns are mirrored: the lower one comes first
                    p, at[i] = turn(s, f, at[i])
                    p = tuple(c / 16383 for c in p)
                    q = p if q is None else mul(q, p)
                n = 16383 / math.sqrt(sum(c * c for c in q))
                keys.append((f, None, tuple(round(c * n) for c in q), None))
        if b["parent"] == 255 and name.endswith("_Root") and "z_A000_World" in ana.by: keys = with_world(keys, ana.by["z_A000_World"]["keys"])
        head = b["head"]
        if name.endswith("_R_Prop1"):                     # the hilt slides and turns in the hand: with Anakin's shifts, or it leaves the fist
            wrist = him.bones[b["parent"]]["head"]
            head = [w + x for w, x in zip(wrist, FIST)] + list(head[3:])
        if name.endswith(("_Root", "_LVE", "_World", "_R_Prop1")) and any(k[1] is not None for k in keys):
            keys = [(f, p or M.NOTHING, q, s or M.SCALE1) for f, p, q, s in keys]
        else:
            keys = [(f, None, q, None) for f, _, q, _ in keys]
        out.append(dict(name=name, head=head, parent=b["parent"], flag=flag, keys=keys))
    at = [b["name"][7:] for b in him.bones]
    for name, on in EXTRA:
        out.append(dict(name="z_A000_" + name, head=out[at.index(on)]["head"], parent=at.index(on), flag=0, keys=[(0, None, STILL, None), (ana.frames - 1, None, STILL, None)]))
    return out


def more_bones(mdl):
    """The model counts its bones: the extra ones too."""
    b = bytearray(mdl)
    if b[8:10] != b"\0\x3d": raise ValueError("another number of bones than expected")
    struct.pack_into(">H", b, 8, 0x3D + len(EXTRA))
    return bytes(b)


def points(mdl):
    """The places on him that effects ask for get the names the game uses for its own fighters (just as long)."""
    b = bytearray(mdl)
    for old, new in ((b"R_A002_LfootRef", b"r_A000_LFootRef"), (b"R_A002_RfootRef", b"r_A000_RFootRef"), (b"R_A002_Lightning", b"r_A000_lightning"),
                     (b"R_A002_ParrySparks", b"r_A000_ParrySparks"), (b"R_Weapon01", b"r_Weapon01"), (b"R_Firstperson", b"r_Firstperson")):
        if b.count(old + b"\0") != 1: raise ValueError("not once in the model: %r" % old)
        at = b.index(old + b"\0"); b[at:at + len(old)] = new
    return bytes(b)


def spot(mdl, name):
    """Where the model says a place on it is: 16 bytes middle and size, its name, its bone, then the turn and the place."""
    n = mdl.index(name + b"\0")
    at = [o for o in range(0x70, len(mdl) - 0x50, 4) if u32(mdl, o) == n and mdl[o + 5:o + 12] == bytes.fromhex("ff02033f800000")]
    if len(at) != 1: raise ValueError("the place %r is not where it was expected" % name)
    return at[0]


def grip(mdl, ana_mdl, wrist):
    """The hilt hangs on a place of the model, and his is above the back of the hand: into the fist with it, turned like Anakin's."""
    b, at, like = bytearray(mdl), spot(mdl, b"r_Weapon01"), spot(ana_mdl, b"r_Weapon01")
    p = struct.pack(">3f", *(w + x for w, x in zip(wrist, FIST)))
    b[at - 16:at - 4] = p
    b[at + 16:at + 64] = ana_mdl[like + 16:like + 64]
    b[at + 64:at + 76] = p
    return bytes(b)


def red(g, there):
    has = lambda **k: {a: [b] for a, b in k.items() if b in there}
    me = g.changed(g.section(ANA), **{"alias": ["a001_PCJedi"], "modelName": [HIS], "animScriptName": [HIS], "RightHandWeapon": [STAFFW], "jediIniName": [HIS],
                                      "characterAIIniName": [HIS], **WALK,
                                      **has(FlinchSound="DVaderFlinch", GruntSound="DVaderGrunt", HeavyGruntSound="DVaderHeavyGrunt")})
    g.add_section(HIS, me)
    for c in range(2, 6):
        g.add_section(HIS + str(c), g.changed([], alias=[HIS]))
    g.add_section(STAFFW, g.changed(g.section(WEAPON), model=[STAFFW], lightSaberGlowColor=["1.0", "0.05", "0.05", "1.0"], **has(HumSound="DVaderHum", OnSound="DVaderSaberOn", OffSound="DVaderSaberOff")))


def add(r, new, same, say=print, real=None):
    """real: his own body and surfaces from The Force Unleashed (roster.py makes them), else the dark ones of this game."""
    ana, him = Anim(r.get(ANA + ".anm"), r.get(ANA + ".ang")), Anim(r.get(WHO + ".anm"), r.get(WHO + ".ang"))
    his = M.Bbi(r.get(ANA + ".bbi"))
    spans = sorted([(0, 1)] + [(m["a"], m["z"]) for m in his.moves])
    tail = him.raw[u32(him.raw, 0x14):]
    arms = real["arms"] if real else lambda bones, *_: bones
    anm, ang = M.write_anim(arms(moved(ana, him, spans), ana, "R_Prop1", spans), ana.frames, tail, len(ana.raw))
    ui = Anim(r.get(ANA + "_UI.anm"), r.get(ANA + "_UI.ang"))
    uanm, uang = M.write_anim(arms(moved(ui, him, [(0, ui.frames)]), ui, "R_Prop1", [(0, ui.frames)]), ui.frames, tail, len(ui.raw) + 60000)
    say("moves %d + %d bytes (Anakin %d + %d); in the menu %d + %d (%d + %d)" % (len(anm), len(ang), len(ana.raw), len(r.get(ANA + ".ang")), len(uanm), len(uang), len(ui.raw), len(r.get(ANA + "_UI.ang"))))
    named = lambda b, n: n.encode().ljust(32, b"\0") + b[32:]
    md = sounds(say, real and real["md"])
    put, there = events(md)
    words = lambda b: re.sub(rb"(?<=\0)Anakin([A-Z][A-Za-z]+)(?=\0)", lambda m: (b"DVader" if "DVader" + m[1].decode() in there else b"Anakin") + m[1], b)
    bbi, show = M.own_rig(named(calm(words(r.get(ANA + ".bbi"))), HIS), HIS), named(words(r.get(ANA + "_UI.bbi")), HIS + "_UI")
    mdl, mdg = r.get(WHO + ".mdl"), r.get(WHO + ".mdg")
    if real: mdl, mdg = real["mdl"], real["mdg"]
    mdl = grip(points(more_bones(mdl)), r.get(ANA + ".mdl"), him.by["Z_A002_handR"]["head"])
    tab, lists = u32(mdl, 0x68), struct.unpack_from(">H", mdl, 0x0C)[0]
    parts = [o for o in (u32(mdl, tab + 4 * i) for i in range(2 * lists)) if o and struct.unpack_from(">6H", mdg, o)[5]]
    own = [(o, (1, 1, (lambda x, y: (30, 30, 36)) if o in CLOTH else (lambda x, y: (14, 14, 18))), 1.0, 0.12 if o in CLOTH else 0.75, 6 if o in CLOTH else 26) for o in parts]
    key, rim = (0.95, 1.0, 1.1), (1.0, 0.12, 0.1)
    face = real["flat"] if real else mdg
    if real: own = real["look"]
    small = M.tex_ca(M.framed(M.portrait(face, own, 256, 4.3, (0, 176), math.pi + 0.45, key, rim, 0.1), 256, 120, 112, True, 55.0, 6.5, M.WHITE), 120, 112)
    big = M.tex_full(M.framed(M.portrait(face, own, 256, 5.6, (0, 178), math.pi - 0.3, key, rim), 256, 128, 128, False, 62.0, 1.5, (150, 30, 30)), 128, 128, 4)
    old, own_name = b"ui_ana_anakin\0", b"UI_%s\0" % HIS.encode()
    sign = r.get("UI_ANA_Anakin.min")[4:].replace(old + bytes(len(own_name) - len(old)), own_name)
    sign = struct.pack("<I", zlib.crc32(sign)) + sign
    skin = [(k + ".tex", darker(r.get(v), d)) for k, (v, _, d) in LOOK.items()] + [(k + ".min", shiny(r.get("A_Anakin_Eye_Env.min"), k.encode())) for k, (_, z, _) in LOOK.items() if z]
    skin += [(k + ".min", both(r.get("a_Dooku_Body_DS.min"), k.encode())) for k in BOTH]
    skin.append(("Envmap_C.tex", r.get("Envmap_C.tex")))
    if real: skin = real["skin"]
    hilt = r.get(HILT + ".mdl")
    if hilt.count(b"LS_Blade\0") != 1: raise ValueError("another hilt than expected")
    rod = [(STAFFW + ".mdl", hilt.replace(b"LS_Blade\0", b"LSBlade\0\0")), (STAFFW + ".mdg", r.get(HILT + ".mdg"))]   # the blade looks like everybody's
    own = [(HIS + ".mdl", mdl), (HIS + ".mdg", mdg), (HIS + ".anm", anm), (HIS + ".ang", ang), (HIS + ".bbi", bbi), (HIS + ".ini.bni", M.grown(r.get(ANA + ".ini.bni"), strokes)),
           (HIS + ".cai.bni", M.grown(r.get(ANA + ".cai.bni"), mind)), ("UI_%s.min" % HIS, sign), ("UI_%s.tex" % HIS, big)]
    fight = M.new_pack(r.get(ANA + ".BPK"), own + skin + rod + [(n, r.get(n)) for n in ("ANA_FootPrint.min", "ANA_Footprint.tex")])
    flag = lambda n: ("+" if n.endswith(".min") else "#" if n.endswith((".tex", ".bni", STAFFW + ".mdg")) else "") + n + "\r\n"
    lines = "".join(flag(n) for n, _ in own + skin + rod).encode()
    new.update(own + [p for p in skin if p[0] != 'Envmap_C.tex'] + rod[:2])
    new.update({HIS + ".BPK": fight, HIS + "2.BPK": fight, HIS + ".pkg": lines, HIS + "2.pkg": lines, "ui_player_VDR_CA.tex": small})
    for k, end in ((1, "_UI"), (2, "_UI2")):
        me = [(HIS + end + ".mdl", mdl), (HIS + end + ".mdg", mdg), (HIS + end + ".anm", uanm), (HIS + end + ".ang", uang), (HIS + "_UI.bbi", show)]
        new.update(me)
        new["playerselect_VDR_%d.BPK" % k] = M.new_pack(r.get("playerselect_ANA_%d.BPK" % k), me + skin + rod)
        new["playerselect_VDR_%d.pkg" % k] = "".join("+%s\r\n" % n for n, _ in me + skin + rod).encode()
    new["global.model.bni"] = M.grown(new["global.model.bni"], lambda g: red(g, there))
    keep = M.CODE, M.PLACE
    M.CODE, M.PLACE = CODE, (real or {}).get("place", PLACE)
    try:
        new["playerselect.ui.bni"] = M.grown(new["playerselect.ui.bni"], lambda g: M.new_select(g, "VDR", *(real or {}).get("like", ())))
    finally:
        M.CODE, M.PLACE = keep
    if md:
        b = bank(r, md)
        new.update({"sfx_%s.gsb" % HIS: b, "sfx_%s2.gsb" % HIS: b, "global.sound.bni": M.grown(new["global.sound.bni"], put)})
        say("%d sounds of his, bank %d bytes" % (len(md), len(b)))
    else:
        same.update({"sfx_%s.gsb" % HIS: "sfx_ANA_Anakin.gsb", "sfx_%s2.gsb" % HIS: "sfx_ANA_Anakin.gsb"})
