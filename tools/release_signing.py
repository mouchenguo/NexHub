"""Sign release manifests and plugin indexes with the offline Ed25519 key."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KEY = ROOT / ".tmp" / "release_signing_key.pem"
PUBLIC_KEY_B64 = "8PVgIv/vYXOhpv9KcAJl9PrjDCHFv5JppaYVjbmwvpg="


def canonical_bytes(payload: dict, signature_key: str) -> bytes:
    unsigned = {key: value for key, value in payload.items() if key != signature_key}
    return json.dumps(
        unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def sign_payload(payload: dict, key_path: Path, signature_key: str) -> dict:
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("签名密钥必须是 Ed25519")
    signature = base64.b64encode(key.sign(canonical_bytes(payload, signature_key)))
    return {**payload, signature_key: signature.decode("ascii")}


def sign_latest(path: Path, key_path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    signed = sign_payload(payload, key_path, "signature")
    path.write_text(
        json.dumps(signed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def sign_plugin_index(path: Path, key_path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.pop("index_signature", None)
    signed = sign_payload(payload, key_path, "index_signature")
    path.write_text(
        json.dumps(signed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--latest", type=Path, default=ROOT / "release" / "latest.json")
    parser.add_argument(
        "--plugin-index", type=Path, default=ROOT / "plugin_dist" / "index.json"
    )
    args = parser.parse_args()
    if not args.key.is_file():
        raise SystemExit(f"签名私钥不存在：{args.key}")
    sign_latest(args.latest, args.key)
    sign_plugin_index(args.plugin_index, args.key)
    print(f"signed {args.latest}")
    print(f"signed {args.plugin_index}")
    print(f"public key {PUBLIC_KEY_B64}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
