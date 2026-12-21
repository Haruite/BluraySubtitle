"""Install just the PP-OCR detector and reader from the official RapidOCR wheel."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MODELS = ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx")


def install_models(folder):
    with urlopen("https://pypi.org/pypi/rapidocr/json", timeout=45) as response:
        metadata = json.load(response)
    wheel = next(entry for entry in metadata["urls"] if entry["filename"].endswith("-none-any.whl"))
    version = metadata["info"]["version"]
    manifest = folder / "models.json"
    if manifest.is_file():
        record = json.loads(manifest.read_bytes())
        if (record.get("rapidocr") == version and (folder / "LICENSE").is_file()
                and all((folder / name).is_file() and sha256((folder / name).read_bytes()).hexdigest()
                        == record.get(name) for name in MODELS)):
            return
    with urlopen(wheel["url"], timeout=120) as response:
        payload = response.read()
    if sha256(payload).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("RapidOCR wheel SHA-256 mismatch")
    with ZipFile(BytesIO(payload)) as archive:
        models = {name: archive.read("rapidocr/models/" + name) for name in MODELS}
        license_text = archive.read(next(name for name in archive.namelist() if name.endswith("/LICENSE")))
    folder.mkdir(parents=True, exist_ok=True)
    record = {"rapidocr": version, "source": wheel["url"]}
    for name, data in models.items():
        (folder / name).write_bytes(data)
        record[name] = sha256(data).hexdigest()
    (folder / "LICENSE").write_bytes(license_text)
    manifest.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\r\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--models-only", action="store_true")
    parser.add_argument("--destination", type=Path, default=ROOT / "resource/menu-ocr")
    args = parser.parse_args()
    if not args.models_only:
        subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:",
                        "opencv-python-headless>=5", "Pillow"], check=True)
    install_models(args.destination)
