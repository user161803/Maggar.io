"""
Firmas para los comandos de administración, solo con la librería estándar.

La contraseña de administración nunca sale del equipo en el que se escribe. De ella se
deriva una clave privada (PBKDF2) y, de esa, una clave pública. La partida guarda y reparte
entre los equipos solo la clave pública. Cada comando lleva una firma Schnorr hecha con la
clave privada sobre un reto de un solo uso que da el anfitrión, así que:

  - nadie puede firmar comandos sin saber la contraseña;
  - un comando capturado en la red no se puede volver a enviar (el reto ya se ha gastado);
  - cualquier equipo que pase a ser anfitrión puede comprobar las firmas.

Grupo: el primo MODP de 2048 bits del RFC 3526 (grupo 14). P es un primo seguro (P = 2Q + 1)
y G = 4 genera el subgrupo de orden Q.
"""
import hashlib
import hmac
import json
import os
import secrets
import time

P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
Q = (P - 1) // 2
G = 4
KDF_ROUNDS = 300_000          # hace caro probar contraseñas a ciegas contra la clave pública


def new_salt():
    return secrets.token_hex(16)


def private_key(password, salt):
    raw = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), KDF_ROUNDS, dklen=64)
    return int.from_bytes(raw, "big") % (Q - 1) + 1


def public_key(x):
    return format(pow(G, x, P), "x")


def _challenge_hash(r, message):
    h = hashlib.sha256(r.to_bytes(256, "big") + message.encode("utf-8")).digest()
    return int.from_bytes(h, "big") % Q


def sign(x, message):
    k = secrets.randbelow(Q - 1) + 1
    r = pow(G, k, P)
    e = _challenge_hash(r, message)
    s = (k + e * x) % Q
    return format(e, "x"), format(s, "x")


def verify(public_hex, message, e_hex, s_hex):
    try:
        y, e, s = int(public_hex, 16), int(e_hex, 16), int(s_hex, 16)
    except (TypeError, ValueError):
        return False
    if not (1 < y < P - 1 and pow(y, Q, P) == 1 and 0 <= e < Q and 0 <= s < Q):
        return False
    r = pow(G, s, P) * pow(y, Q - e, P) % P     # g^s · y^(-e)
    return hmac.compare_digest(format(_challenge_hash(r, message), "x"), format(e, "x"))


def admin_message(gid, nonce, line):
    return f"maggar-admin|{gid}|{nonce}|{line}"


# ───── Clave para entrar en la partida ─────
# El anfitrión manda un reto y quien quiere entrar responde con un HMAC derivado de la clave,
# así la clave no viaja por la red y no se le entrega a un «anfitrión» falso.
JOIN_ROUNDS = 50_000


def join_key(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), JOIN_ROUNDS)


def join_proof(key, nonce):
    return hmac.new(key, nonce.encode("ascii"), hashlib.sha256).hexdigest()


# ───── Clave de sysadmin (de fábrica) ─────
# El código lleva solo las claves PÚBLICAS de sysadmin (sysadmin_keys.txt), así que todos los
# equipos las reconocen sin configurar nada. La clave privada la genera el sysadmin con
# «maggar --admin-keygen» y se guarda en su equipo cifrada con su contraseña:
# PBKDF2-HMAC-SHA256 → flujo HMAC-SHA256 en modo contador + HMAC para detectar cambios.
SYS_KDF_ROUNDS = 600_000
KEY_FORMAT = "maggar-sysadmin-key-1"
KEYS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sysadmin_keys.txt")


def fingerprint(public_hex):
    h = hashlib.sha256(public_hex.encode("ascii")).hexdigest()[:16]
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


def _keystream(key, n):
    out = bytearray()
    counter = 0
    while len(out) < n:
        out += hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:n])


def _kdf(password, salt, rounds):
    k = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds, dklen=64)
    return k[:32], k[32:]


def seal_private(x, password):
    salt = secrets.token_bytes(16)
    enc, mac_key = _kdf(password, salt, SYS_KDF_ROUNDS)
    ct = bytes(a ^ b for a, b in zip(x.to_bytes(256, "big"), _keystream(enc, 256)))
    mac = hmac.new(mac_key, b"maggar-sysadmin-key|" + salt + ct, hashlib.sha256).hexdigest()
    return {"format": KEY_FORMAT, "rounds": SYS_KDF_ROUNDS, "salt": salt.hex(), "ct": ct.hex(),
            "mac": mac, "pub": public_key(x)}


def unseal_private(data, password):
    """Descifra la clave privada. Lanza ValueError si la contraseña no es la buena."""
    if not isinstance(data, dict) or data.get("format") != KEY_FORMAT:
        raise ValueError("Ese archivo no es una clave de sysadmin de Maggar.io.")
    salt, ct = bytes.fromhex(data["salt"]), bytes.fromhex(data["ct"])
    enc, mac_key = _kdf(password, salt, int(data["rounds"]))
    mac = hmac.new(mac_key, b"maggar-sysadmin-key|" + salt + ct, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, data["mac"]):
        raise ValueError("Contraseña de sysadmin incorrecta.")
    x = int.from_bytes(bytes(a ^ b for a, b in zip(ct, _keystream(enc, len(ct)))), "big")
    if public_key(x) != data["pub"]:
        raise ValueError("La clave de sysadmin está dañada.")
    return x


def new_private_key():
    return secrets.randbelow(Q - 1) + 1


def load_factory_keys():
    """Claves públicas de sysadmin en las que confía este equipo."""
    # MAGGAR_SYSADMIN_KEYS_FILE sustituye al archivo del código (para las pruebas);
    # MAGGAR_SYSADMIN_KEYS añade otro.
    paths = [os.environ.get("MAGGAR_SYSADMIN_KEYS_FILE") or KEYS_FILE]
    if os.environ.get("MAGGAR_SYSADMIN_KEYS"):
        paths.append(os.environ["MAGGAR_SYSADMIN_KEYS"])
    keys = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    word = line.split("#", 1)[0].strip()
                    if word and all(c in "0123456789abcdef" for c in word) and len(word) > 64:
                        keys.append(word)
        except OSError:
            pass
    return keys


def sys_message(peer, nonce, cmd):
    body = json.dumps(cmd, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"maggar-sys|{peer}|{nonce}|{body}"


# ───── Claves añadidas por la red ─────
# Además de las de fábrica, un equipo acepta claves de sysadmin que le lleguen por la red
# firmadas por otra clave que ya acepta («keys add» en la consola). También se pueden retirar
# («keys remove»). Cada registro lleva su firma, así que pueden pasar de equipo en equipo
# (al jugar juntos) sin que nadie sin una clave válida pueda colar la suya.
def trust_message(kind, pub, date, seq):
    return f"maggar-trust|{kind}|{pub}|{date}|{seq}"


def next_seq(records):
    """Número de orden para un registro nuevo: uno más que el mayor que se conoce."""
    return max((int(r.get("seq", 0)) for r in records if isinstance(r, dict)), default=0) + 1


def make_trust_record(kind, pub, signer_x, note="", seq=1):
    """kind: «add» o «revoke». Firmado con la clave privada signer_x. seq ordena los registros:
    todos los equipos los aplican en ese orden, así que llegan al mismo resultado."""
    date = time.strftime("%Y-%m-%d %H:%M:%S")
    e, s = sign(signer_x, trust_message(kind, pub, date, int(seq)))
    return {"kind": kind, "pub": pub, "date": date, "seq": int(seq), "by": public_key(signer_x),
            "e": e, "s": s, "note": str(note)[:60]}


def _record_ok(r, trusted):
    try:
        seq = int(r.get("seq", 0))
    except (TypeError, ValueError, AttributeError):
        return False
    return (isinstance(r, dict) and r.get("kind") in ("add", "revoke") and isinstance(r.get("pub"), str)
            and r.get("by") in trusted
            and verify(r["by"], trust_message(r["kind"], r["pub"], str(r.get("date")), seq), r.get("e"), r.get("s")))


def compute_trusted(factory, records):
    """Claves aceptadas a partir de las de fábrica y los registros recibidos.

    Los registros se repasan en el mismo orden en todos los equipos (por número de orden, fecha y
    firma), como si
    llegaran de uno en uno: cada uno vale si lo firma una clave aceptada en ese momento.
      - «add» añade la clave (y sigue valiendo aunque después se retire la que la añadió);
      - «revoke» la retira para siempre, salvo si la red se quedaría sin ninguna clave.
    Devuelve (claves aceptadas, registros válidos)."""
    records = [r for r in records if isinstance(r, dict) and isinstance(r.get("pub"), str)
               and r.get("kind") in ("add", "revoke")]
    trusted, revoked, valid = list(factory), set(), []
    def order(r):
        try:
            return (int(r.get("seq", 0)), str(r.get("date")), str(r.get("e")))
        except (TypeError, ValueError):
            return (0, "", "")
    pending = sorted(records, key=order)
    progress = True
    while progress:                 # los que aún no se pueden comprobar se reintentan tras cada cambio
        progress = False
        for r in list(pending):
            if not _record_ok(r, trusted):
                continue
            pending.remove(r)
            if r["kind"] == "add":
                if r["pub"] not in trusted and r["pub"] not in revoked:
                    trusted.append(r["pub"])
                    valid.append(r)
                    progress = True
            elif r["pub"] not in revoked and any(k != r["pub"] for k in trusted):
                revoked.add(r["pub"])
                trusted = [k for k in trusted if k != r["pub"]]
                valid.append(r)
                progress = True
    return trusted, valid


def parse_public_key(text):
    """Acepta la línea que muestra --admin-keygen (con o sin comentario) o un archivo .key."""
    word = text.split("#", 1)[0].strip().lower()
    if all(c in "0123456789abcdef" for c in word) and len(word) > 64:
        y = int(word, 16)
        if 1 < y < P - 1 and pow(y, Q, P) == 1:
            return format(y, "x")
    raise ValueError("Eso no es una clave pública de sysadmin (la línea larga que muestra --admin-keygen).")
