"""Subtitle navigation for the US Zootopia UHD title application."""

from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from struct import pack
from zipfile import ZipFile

from src.core.i18n import translate_text


# This application reads its own one-based subtitle array after player track
# changes. A slot outside the array returns null to the menu event handler.
JAR = "JAR/00000.jar"
JAR_SIZE = 334502
PLAYLISTS = ("00800", "00801", "00802", "00803")
ORIGINAL = ("P", "aa", "X", "l")
# Language constants in bd.class. Keep the original regional variants and SDH
# identities for existing menu buttons, including in-place replacements.
LANGUAGES = {
    "eng": "a", "fre": "b", "fra": "b", "spa": "c", "dut": "d", "nld": "d", "nor": "e", "dan": "f",
    "swe": "g", "fin": "h", "isl": "i", "ice": "i", "deu": "j", "ger": "j", "ita": "k", "jpn": "l",
    "chi": "m", "zho": "m", "tha": "n", "kor": "o", "ind": "p", "msa": "q", "may": "q", "pol": "r",
    "rus": "s", "ara": "t", "ukr": "u", "ces": "v", "cze": "v", "hun": "w", "ell": "x", "gre": "x",
    "heb": "y", "hrv": "z", "slv": "A", "tur": "B", "bul": "C", "ron": "D", "rum": "D", "srp": "E",
    "lav": "F", "lit": "G", "por": "H", "yue": "I", "cmn": "J", "est": "L", "slk": "Q", "slo": "Q",
    "hin": "R", "tgl": "S",
}


def recognized(data):
    return sha256(data).hexdigest() == "7a6da764a8afc31a3224a4a813ea056a0eb969cd88f7ef86a9db07ab0e3fa5c3"


def _subtitle_array(data, fields):
    # Offsets and constant pool references apply only to the exact JAR above.
    # ii.<clinit> is straight-line code with no branch targets, handlers or
    # debug tables. Retain all instructions outside creation of the jo[].
    constants = bytearray()
    refs = {"P": 16, "X": 17, "a": 18, "aa": 19, "l": 20}
    count = int.from_bytes(data[8:10], "big")
    pool_end, code_start = 660, 757
    code_length = int.from_bytes(data[code_start - 4:code_start], "big")
    code = data[code_start:code_start + code_length]

    def push(n):
        return bytes([3 + n]) if n <= 5 else bytes([16, n])

    # At pc 140: array length, anewarray, then four 20-byte constructor calls.
    table = bytearray(push(len(fields)) + code[141:144])
    record = code[144:164]
    for index, field in enumerate(fields):
        if field not in refs:
            # Utf8, NameAndType with descriptor Lbd;, Fieldref to class bd.
            constants += pack(">BH", 1, len(field)) + field.encode("ascii")
            constants += pack(">BHHBHH", 12, count, 66, 9, 4, count + 1)
            refs[field] = count + 2
            count += 3
        table += record[:1] + push(index) + record[2:6] + push(index + 1)
        table += pack(">BH", 178, refs[field]) + record[10:]
    updated = code[:140] + table + code[224:]
    # Recompute the Code attribute length and its nested bytecode length.
    return (data[:8] + pack(">H", count) + data[10:pool_end] + constants + data[pool_end:code_start - 12]
            + pack(">I", len(updated) + 12) + data[code_start - 8:code_start - 4]
            + pack(">I", len(updated)) + updated + data[code_start + code_length:])


def _sign(signature_file):
    """Issue a new application identity for the output only. Never store the private keys."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs7

    now = datetime.now(timezone.utc)

    def issue(org, authority=None, signing_key=None):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "BluraySubtitle DIY"),
                          x509.NameAttribute(x509.NameOID.ORGANIZATION_NAME, "BluraySubtitle." + org)])
        ca = authority is None
        issuer = signing_key or key
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name if ca else authority.subject)
                       .public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                       .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
                       .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), critical=True)
                       .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                       .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()), critical=False))
        return certificate.sign(issuer, hashes.SHA256()), key

    root, authority = issue("00000001")
    leaf, key = issue("7fff0c8e", root, authority)
    signature = (pkcs7.PKCS7SignatureBuilder().set_data(signature_file)
                 .add_signer(leaf, key, hashes.SHA256()).add_certificate(root)
                 .sign(Encoding.DER, [pkcs7.PKCS7Options.Binary, pkcs7.PKCS7Options.NoAttributes]))
    return signature, root.public_bytes(Encoding.DER)


def update_menu(data, fields):
    if not recognized(data) or len(fields) > 127 or not set(fields).issubset(set(ORIGINAL) | set(LANGUAGES.values())):
        raise ValueError(translate_text("Unexpected BD-J subtitle table."))

    def digest(raw):
        return b64encode(sha256(raw).digest()) + b"\r\n\r\n"

    manifest = bytearray(b"Manifest-Version: 1.0\r\n\r\n")
    sections = bytearray()
    files = []
    output = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(output, "w") as target:
        for entry in source.infolist():
            if entry.filename.startswith("META-INF/"):
                continue
            raw = source.read(entry)
            if entry.filename == "ii.class":
                if _subtitle_array(raw, ORIGINAL) != raw:
                    raise ValueError(translate_text("Unexpected BD-J subtitle table."))
                raw = _subtitle_array(raw, fields)
            if not entry.is_dir():
                prefix = b"Name: " + entry.filename.encode("ascii") + b"\r\nSHA-256-Digest: "
                section = prefix + digest(raw)
                manifest += section
                sections += prefix + digest(section)
            files.append((entry, raw))
        sf = (b"Signature-Version: 1.0\r\nBDJ-Signature-Version: 1.0\r\nSHA-256-Digest-Manifest: "
              + digest(manifest) + sections)
        signature, certificate = _sign(sf)
        target.writestr("META-INF/MANIFEST.MF", bytes(manifest))
        target.writestr("META-INF/SIG-BD00.SF", sf)
        target.writestr("META-INF/SIG-BD00.RSA", signature)
        for entry, raw in files:
            target.writestr(entry, raw)
    return output.getvalue(), certificate
