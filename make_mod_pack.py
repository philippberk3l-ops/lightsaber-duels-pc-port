"""Makes The Force Unleashed Mod Pack, an extra download:  python make_mod_pack.py <out folder>

A zip to extract into the game folder. Only program text is put in: roster.py, glm2wii.py, vader.py, and the translator and magnaguard.py that know them.
VERSION.txt goes with them, so the launcher of the same version keeps these files instead of putting its own back."""
import hashlib, os, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("roster.py", "arena.py", "glm2wii.py", "vader.py", "magnaguard.py", "dol2c.py", "VERSION.txt")

if len(sys.argv) != 2:
    sys.exit(__doc__)
version = open(os.path.join(HERE, "VERSION.txt"), encoding="ascii").read().strip()
note = open(os.path.join(HERE, "FORCE_UNLEASHED_MOD_PACK.txt"), encoding="ascii").read()
if "PC %s\n" % version not in note:
    sys.exit("FORCE_UNLEASHED_MOD_PACK.txt names another version than " + version)
os.makedirs(sys.argv[1], exist_ok=True)
out = os.path.join(sys.argv[1], "Lightsaber-Duels-The-Force-Unleashed-Mod-Pack-%s.zip" % version)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for name in FILES:
        z.write(os.path.join(HERE, name), "LightsaberDuelsPC_update/" + name)
    z.writestr("FORCE_UNLEASHED_MOD_PACK.txt", note.replace("\n", "\r\n"))
    z.writestr("tfu_wii.txt", "Put the folder with your files of The Force Unleashed (Wii) here, in place of this line\r\n")
print(hashlib.sha256(open(out, "rb").read()).hexdigest(), out)
