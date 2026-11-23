#!/usr/bin/env python3
"""Cadastra a chave localmente ou confere o acesso à voz sem gerar áudio pago."""

import argparse
import getpass
import os
from pathlib import Path
import sys
import tempfile
import warnings

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

import requests
from tts import VoiceError, elevenlabs_error, load_api_key, load_voice_config, validate_api_key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Confere a chave existente e o acesso à voz.")
    args = parser.parse_args()
    os.chdir(ROOT)
    config = load_voice_config()
    if args.check:
        key = load_api_key(config)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = validate_api_key(getpass.getpass("Chave ElevenLabs (digitação oculta): "))
            except getpass.GetPassWarning as error:
                raise VoiceError("Execute este comando em um terminal interativo para ocultar a chave.") from error
    try:
        with requests.get(
            "https://api.elevenlabs.io/v1/voices/" + config["voice_id"],
            headers={"xi-api-key": key}, timeout=(5, 15), allow_redirects=False,
        ) as response:
            if response.status_code in (401, 403):
                raise VoiceError("Confira a chave e habilite Voices: Read para verificar a voz; Text to Speech: Access para falar.")
            if response.status_code != 200:
                raise VoiceError(elevenlabs_error(response.status_code))
            if response.json().get("voice_id") != config["voice_id"]:
                raise VoiceError("O ElevenLabs retornou uma voz diferente da configurada.")
    except requests.RequestException as error:
        raise VoiceError("Falha de conexão ao verificar a voz no ElevenLabs.") from error
    except (ValueError, AttributeError) as error:
        raise VoiceError("O ElevenLabs retornou uma resposta inválida ao verificar a voz.") from error
    if not args.check:
        destination = Path(config["api_key_file"]).expanduser()
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=destination.parent, delete=False) as output:
                temporary = Path(output.name)
                os.fchmod(output.fileno(), 0o600)
                output.write(key + "\n")
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        print("Chave salva com permissão 600 em " + str(destination))
        if "ELEVENLABS_API_KEY" in os.environ:
            print("A variável ELEVENLABS_API_KEY tem prioridade sobre o arquivo salvo.")
    print("Acesso confirmado à voz " + config["voice_id"] + ". Nenhuma síntese foi cobrada neste teste.")


if __name__ == "__main__":
    try:
        main()
    except (VoiceError, OSError, EOFError, KeyboardInterrupt) as error:
        print(str(error) if isinstance(error, VoiceError) else "Não foi possível concluir o cadastro local.", file=sys.stderr)
        raise SystemExit(1)
