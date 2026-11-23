#!/usr/bin/env python3
"""Instala somente no projeto as bibliotecas NAudio usadas na saída WASAPI."""
import hashlib
import io
from pathlib import Path
from urllib.request import urlopen
import zipfile

PACKAGES = {
    "NAudio.Core": "794645dbfd30e4880663d52d9d9224d55c301fa54228ff623c95d572c7887347",
    "NAudio.Wasapi": "c8396b8dbab86a2619edfd9158beaf18c21cb86677099b5594950fd8651b9d1a",  # gitleaks:allow -- SHA-256 público do pacote NuGet NAudio.Wasapi 2.2.1.
}


def main():
    directory = Path(__file__).resolve().parent.parent / ".runtime" / "windows-audio"
    directory.mkdir(parents=True, exist_ok=True)
    license_path = Path(__file__).resolve().parent.parent / "licenses" / "NAudio.txt"
    (directory / "LICENSE.txt").write_bytes(license_path.read_bytes())
    for name, expected in PACKAGES.items():
        archive = directory / f"{name}.2.2.1.nupkg"
        data = archive.read_bytes() if archive.exists() else b""
        if hashlib.sha256(data).hexdigest() != expected:
            url = f"https://api.nuget.org/v3-flatcontainer/{name.lower()}/2.2.1/{name.lower()}.2.2.1.nupkg"
            with urlopen(url, timeout=30) as response:
                data = response.read()
        if hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError(f"SHA-256 inválido para {name}")
        archive.write_bytes(data)
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            for extension in ("dll", "xml"):
                (directory / f"{name}.{extension}").write_bytes(package.read(f"lib/netstandard2.0/{name}.{extension}"))
    print("Saída Windows/WASAPI preparada em .runtime/windows-audio (NAudio 2.2.1, MIT).")


if __name__ == "__main__":
    main()
