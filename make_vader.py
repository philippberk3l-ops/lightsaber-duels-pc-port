"""Makes the extra download with Darth Vader:  python make_vader.py <out folder>

A zip to extract into the game folder. Only program text is put in: vader.py, and the translator and magnaguard.py that know him.
VERSION.txt goes with them, so the launcher of the same version keeps these files instead of putting its own back."""
import hashlib, os, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("vader.py", "magnaguard.py", "dol2c.py", "VERSION.txt")

if len(sys.argv) != 2:
    sys.exit(__doc__)
version = open(os.path.join(HERE, "VERSION.txt"), encoding="ascii").read().strip()
note = open(os.path.join(HERE, "DARTH_VADER.txt"), encoding="ascii").read()
if "PC %s\n" % version not in note:
    sys.exit("DARTH_VADER.txt names another version than " + version)
os.makedirs(sys.argv[1], exist_ok=True)
out = os.path.join(sys.argv[1], "Lightsaber-Duels-Darth-Vader-%s.zip" % version)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for name in FILES:
        z.write(os.path.join(HERE, name), "LightsaberDuelsPC_update/" + name)
    z.writestr("DARTH_VADER.txt", note.replace("\n", "\r\n"))
print(hashlib.sha256(open(out, "rb").read()).hexdigest(), out)
