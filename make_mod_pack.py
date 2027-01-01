"""Makes the mod packs, extra downloads:  python make_mod_pack.py <out folder> [tfu | tcw | kotor | rebels | tfu2]     (no name: all five)

Zips to extract into the game folder. Only program text is put in. All packs have the same program files and one mark of their own (pack_tfu.txt ...),
so they work alone and together. VERSION.txt goes with them, so the launcher of the same version keeps these files instead of putting its own back."""
import hashlib, os, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("roster.py", "arena.py", "glm2wii.py", "mdbody.py", "tfu2body.py", "vader.py", "magnaguard.py", "dol2c.py", "VERSION.txt")
PACKS = {"tfu": ("The-Force-Unleashed", "FORCE_UNLEASHED_MOD_PACK.txt"), "tcw": ("Clone-Wars", "CLONE_WARS_MOD_PACK.txt"), "kotor": ("KOTOR", "KOTOR_MOD_PACK.txt"),
         "rebels": ("Rebels", "REBELS_MOD_PACK.txt"), "tfu2": ("The-Force-Unleashed-II", "FORCE_UNLEASHED_II_MOD_PACK.txt")}


def pack(folder, which, version):
    name, text = PACKS[which]
    note = open(os.path.join(HERE, text), encoding="ascii").read()
    if "PC %s\n" % version not in note:
        sys.exit("%s names another version than %s" % (text, version))
    out = os.path.join(folder, "Lightsaber-Duels-%s-Mod-Pack-%s.zip" % (name, version))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in FILES:
            z.write(os.path.join(HERE, f), "LightsaberDuelsPC_update/" + f)
        z.writestr("LightsaberDuelsPC_update/pack_%s.txt" % which, "This file says that the %s Mod Pack is installed. Delete it and press LAUNCH to take the pack away.\r\n" % name.replace("-", " "))
        z.writestr(text, note.replace("\n", "\r\n"))
        z.writestr("tfu_wii.txt", "Put the folder with your files of The Force Unleashed (Wii) here, in place of this line\r\n")
        if which == "tfu2": z.writestr("tfu2_wii.txt", "Put the folder with your files of The Force Unleashed II (Wii) here, in place of this line\r\n")
    print(hashlib.sha256(open(out, "rb").read()).hexdigest(), out)


if len(sys.argv) not in (2, 3) or sys.argv[-1] in ("-h", "--help") or len(sys.argv) == 3 and sys.argv[2] not in PACKS:
    sys.exit(__doc__)
os.makedirs(sys.argv[1], exist_ok=True)
for which in sys.argv[2:] or PACKS:
    pack(sys.argv[1], which, open(os.path.join(HERE, "VERSION.txt"), encoding="ascii").read().strip())
