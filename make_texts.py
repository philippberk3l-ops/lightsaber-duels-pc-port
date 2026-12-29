r"""Writes the port's own wording for the game's hints into dol2c.py (between the "texts: begin" and "texts: end" lines).

The game explains itself in Wii words ("swing the ..."). The port says which button does it instead, in the game's five
languages. This file holds only the port's new texts. The old ones stay on your disc: dol2c.py gets where each one is, how
long it is and a checksum, so nothing is changed in a game that isn't the one these places were read from.

    python make_texts.py <folder with the extracted disc>

{A} {B} {C} {Z} {1} {2} {+} are the game's own button signs, drawn as your key or button (pc_glyphs in dol2c.py). The port
gives four signs that no text used a meaning of its own: {hit} strike, {stick} right stick or mouse, {push} Force push,
{stab} thrust. In a fight {+} is a bigger {stick}, outside of one {1} is a bigger {push}. A new text may not be longer than the old one.
"""
import mmap
import os
import struct
import sys

SIGN = {"A": b"\x80", "B": b"\x81", "C": b"\x82", "Z": b"\x83", "1": b"\x84", "2": b"\x85", "+": b"\x87",
        "hit": b"\x86", "stick": b"\x88", "push": b"\x89", "stab": b"@"}
LANGS = ("English", "German", "French", "Spanish", "Italian")
NEW = {   # game's name for the text: the five languages, None = stays as it is
    "TEXT_MENU_PRESSSTART": ("Press {+}", "Drücke {+}", "Appuyez sur {+}", "Pulsa {+}", "Premi {+}"),
    "TEXT_MENU_CONTROLLERREMOVED": (
        "The controller of a player is missing.\n\nPlease reconnect controller %d.",
        "Die Verbindung zum Controller wurde unterbrochen.\n\nBitte verbinde Controller %d wieder.",
        "La connexion avec la manette a été interrompue.\n\nReconnectez la manette %d.",
        "Se ha interrumpido la conexión con el mando.\n\nVuelve a conectar el mando %d.",
        "Il collegamento con il controller si è interrotto.\n\nRicollega il controller %d."),
    "TEXT_MENU_CONNECT_PLAYER_2": (
        "Player 2 needs a controller for 2 Player mode.\n\nPress {+} and Back together on it, or press {B} to go back.",
        "Für zwei Spieler braucht Spieler 2 einen Controller.\n\nDrücke darauf Start und Zurück zusammen, oder {B}, um zum vorigen Bildschirm zurückzukehren.",
        "Le joueur 2 a besoin d'une manette.\n\nAppuyez dessus sur Start et Back en même temps, ou sur {B} pour revenir à l'écran précédent.",
        "El jugador 2 necesita un mando.\n\nPulsa en él Start y Back a la vez, o pulsa {B} para volver a la pantalla anterior.",
        "Il giocatore 2 ha bisogno di un controller.\n\nPremi Start e Back insieme, o premi {B} per tornare alla schermata precedente."),
    "TEXT_REMOTE_WARNING_ORIENTATION": (" ",) * 5,
    "TEXT_REMOTE_WARNING_STOP_WAGGLING": (" ",) * 5,
    "TEXT_TUT_PROMPT02": (
        "Press {hit} to attack your opponent.",
        "Drücke {hit}, um anzugreifen.",
        "Appuyez sur {hit} pour attaquer votre adversaire.",
        "Pulsa {hit} para atacar al rival.",
        "Premi {hit} per colpire l'avversario."),
    "TEXT_TUT_PROMPT09_A": (
        "Strike right: {+} right + {hit}",
        "Schlag rechts: {+} nach rechts + {hit}",
        "Coup à droite : {+} vers la droite + {hit}",
        "Golpe a la derecha: {+} derecha + {hit}",
        "Fendente a destra: {+} destra + {hit}"),
    "TEXT_TUT_PROMPT09_B": (
        "Strike left: {+} left + {hit}",
        "Schlag links: {+} nach links + {hit}",
        "Coup à gauche : {+} vers la gauche + {hit}",
        "Golpe a la izquierda: {+} izquierda + {hit}",
        "Fendente a sinistra: {+} sinistra + {hit}"),
    "TEXT_TUT_PROMPT09_C": (
        "Strike upwards: {+} up + {hit}",
        "Schlag oben: {+} nach oben + {hit}",
        "Coup vers le haut : {+} haut + {hit}",
        "Golpe hacia arriba: {+} arriba + {hit}",
        "Fendente in alto: {+} alto + {hit}"),
    "TEXT_TUT_PROMPT09_D": (
        "Strike downwards: {+} down + {hit}",
        "Schlag unten: {+} nach unten + {hit}",
        "Coup vers le bas : {+} bas + {hit}",
        "Golpe hacia abajo: {+} abajo + {hit}",
        "Fendente in basso: {+} basso + {hit}"),
    "TEXT_TUT_PROMPT09_E": (
        "Press {stab} to stab.",
        "Drücke {stab} für einen Stich.",
        "Appuyez sur {stab} pour un coup d'estoc.",
        "Pulsa {stab} para dar una estocada.",
        "Premi {stab} per un affondo."),
    "TEXT_TUT_PROMPT10": (
        "Hold {Z} and press {hit} to perform a Force Lightsaber Attack",
        "Halte {Z} gedrückt und drücke {hit} für einen Machtschwertangriff.",
        "Maintenez enfoncé {Z} et appuyez sur {hit} pour effectuer une Attaque de Force au sabre.",
        "Mantén pulsado {Z} y pulsa {hit} para realizar un ataque de Fuerza con el sable láser.",
        "Tieni premuto {Z} e premi {hit} per eseguire un Fendente della Forza."),
    "TEXT_TUT_PROMPT13": (None, None, None, "Golpea hacia la izquierda y luego hacia la derecha.", None),
    "TEXT_TUT_PROMPT14": (
        "Strike in these directions with {+} to perform a combo: left, right, left, down.",
        "Schlage mit {+} für eine Kombo in diese Richtungen: nach links, nach rechts, nach links, nach unten.",
        "Frappez avec {+} dans ces directions pour effectuer un combo : gauche, droite, gauche, bas.",
        "Golpea con {+} en estas direcciones para realizar un combo: izquierda, derecha, izquierda, abajo.",
        "Colpisci con {+} in queste direzioni per eseguire una combo: sinistra, destra, sinistra, giù."),
    "TEXT_TUT_PROMPT15": (
        "When charged, hold {Z} and press {hit}.",
        "Halte {Z} nach dem Aufladen gedrückt und drücke dann {hit}.",
        "Après avoir rechargé, maintenez enfoncé {Z} et appuyez sur {hit}.",
        "Mantén pulsado {Z} cuando esté cargado y pulsa {hit}.",
        "Tieni premuto {Z} per caricare e poi premi {hit}."),
    "TEXT_TUT_PROMPT24": (
        "Hold {B} and strike with {+} in the opposite direction of your opponent, just as they attack, to parry them.",
        "Halte {B} gedrückt und schlage mit {+} vom Gegner weg, wenn du angegriffen wirst, um zu parieren.",
        "Maintenez enfoncé {B} et frappez avec {+} dans la direction opposée à votre adversaire quand celui-ci attaque, pour contrer ses coups.",
        "Mantén pulsado {B} y golpea con {+} en la dirección opuesta a tu rival cuando ataque para pararlo.",
        "Tieni premuto {B} e colpisci con {+} nella direzione opposta all'avversario nell'istante in cui attacca per parare il colpo."),
    "TEXT_TUT_PROMPT25": (
        "Press {C} to grip an object and Force Throw it at your opponent.",
        "Drücke {C}, um ein Objekt zu greifen und es mit der Macht nach deinem Gegner zu werfen.",
        "Appuyez sur {C} pour saisir un objet et le lancer contre l'adversaire avec la Force.",
        "Pulsa {C} para agarrar un objeto y lanzarlo con la Fuerza hacia tu adversario.",
        "Premi {C} per afferrare un oggetto e lanciarlo con la Forza contro l'avversario."),
    "TEXT_TUT_PROMPT26": ("Press {push}.", "Drücke {push}.", "Appuyez sur {push}.", "Pulsa {push}.", "Premi {push}."),
    "TEXT_TUT_PROMPT27": (
        None,
        "Wenn du weiter entfernt bist, halte {Z} gedrückt und bewege dich zum Gegner hin.",
        "De loin, maintenez enfoncé {Z} et avancez vers l'adversaire.",
        None, None),
    "TEXT_TUT_PROMPT28": (
        "Force Run and then press {push}",
        "Sprinte mit der Macht und drücke dann {push}.",
        "Effectuez un Sprint de Force et appuyez sur {push}.",
        "Corre con la Fuerza y luego pulsa {push}.",
        "Usa Corsa della Forza e poi premi {push}."),
    "TEXT_CONTROLS_SABER_ATTACK_INPUT": ("{hit} / {stick}",) * 5,
    "TEXT_CONTROLS_FORCE_SABER_ATTACK_INPUT": ("{Z} + {hit}",) * 5,
    "TEXT_CONTROLS_CHARGED_COMBO_INPUT": (
        "{Z} + {hit} when ready", "{Z} + {hit}, wenn bereit", "{Z} + {hit} une fois prêt", "{Z} + {hit} cuando estés listo", "{Z} + {hit} quando sei pronto"),
    "TEXT_CONTROLS_FORCE_THROW_INPUT": ("{C}",) * 5,
    "TEXT_CONTROLS_FORCE_ATTACK_INPUT": ("{1}",) * 5,      # outside fights the 1 is Force push (a bigger sign)
    "TEXT_WII_NUNCHUK_NEEDED": ("Connect controller %d", "Bitte Controller %d anschließen.", "Connectez la manette %d", "Conecta el mando %d.", "Collega il controller %d"),
    "TEXT_WII_NUNCHUK_NEEDED2": (
        "Please connect a controller for each player.", "Bitte schließe für jeden Spieler einen Controller an.",
        "Veuillez connecter une manette pour chaque joueur.", "Conecta un mando para cada jugador.", "Collega un controller per ogni giocatore."),
    "TEXT_WII_CONNECT_WII_REMOTE": (
        "Please connect controller %d", "Bitte Controller %d anschließen.", "Veuillez connecter la manette %d.", "Conecta el mando %d", "Ricollega il controller %d"),
}


def fnv(b):
    h = 0xCBF29CE484222325
    for x in b:
        h = (h ^ x) * 0x100000001B3 & 0xFFFFFFFFFFFFFFFF
    return h


def signs(t):
    out = t.encode("utf-8")
    for k, v in SIGN.items():
        out = out.replace(b"{" + k.encode() + b"}", v)
    assert b"{" not in out, t
    return out


def c_text(b):
    return '"' + "".join(chr(x) if 32 <= x < 127 and x not in b'"\\?' else f"\\{x:03o}" for x in b) + '"'


def main(disc):
    pack = "data_wi.rkv"
    rows, copies = [], []
    with open(os.path.join(disc, "files", pack), "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as whole:
        n, names = struct.unpack("<II", f.read(32)[4:12])
        f.seek(20)
        f.seek(struct.unpack("<I", f.read(4))[0])
        table = f.read(n * 20 + names)
        where = {}
        for i in range(n):
            a, _, size, off, _ = struct.unpack_from("<5I", table, i * 20)
            s = table[n * 20 + a:]
            where[s[:s.index(0)].decode("latin1")] = (off, size)
        for li, lang in enumerate(LANGS):
            off, size = where[lang + ".loc"]
            f.seek(off)
            d = f.read(size)
            i = whole.find(d)                  # the disc has each text file several times
            while i >= 0:
                copies.append((i, f"    {{0x{i:X}u, {size}, {i - off}}},"))
                i = whole.find(d, i + 1)
            word = lambda a: d[a:d.index(0, a)]
            at = {}
            for i in range(struct.unpack(">I", d[:4])[0]):
                k, _, t = struct.unpack_from(">III", d, 4 + 12 * i)
                at[word(k).decode()] = t
            for key, texts in NEW.items():
                if texts[li] is None:
                    continue
                old, new = word(at[key]), signs(texts[li])
                if len(new) > len(old):
                    sys.exit(f"{lang} {key}: the new text is {len(new) - len(old)} byte(s) too long ({len(old)} fit)")
                assert old.count(b"%d") >= new.count(b"%d") and (b"%d" in new) == (b"%d" in old), key
                rows.append((off + at[key], f"    {{0x{off + at[key]:X}u, {len(old)}, 0x{fnv(old):016X}ull, {c_text(new)}}},"))
    me = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dol2c.py")
    with open(me, encoding="utf-8", newline="") as f:
        src = f.read()
    nl = "\r\n" if "\r\n" in src else "\n"
    for what, lines in (("texts", rows), ("text files", copies)):
        a, b = src.index(f"/* {what}: begin"), src.index(f"/* {what}: end */")
        a = src.index(nl, a) + len(nl)
        src = src[:a] + nl.join(r[1] for r in sorted(lines)) + nl + src[b:]
    with open(me, "w", encoding="utf-8", newline="") as f:
        f.write(src)
    print(f"{len(rows)} texts ({len(copies)} files on the disc) written into dol2c.py")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
