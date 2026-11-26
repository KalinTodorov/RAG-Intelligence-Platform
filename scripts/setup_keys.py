"""Generate the demo RS256 keypair; the API only ever gets the PUBLIC key.

Usage:
    uv run python scripts/setup_keys.py [--out-dir keys] [--env-file .env]

Writes jwt_private.pem / jwt_public.pem under the out dir (git-ignored) and
upserts JWT_PUBLIC_KEY into the env file as a single line with literal \\n
sequences, which docker compose passes to the api container. Re-running reuses
an existing keypair so previously minted tokens keep working.
"""

import argparse
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def load_or_generate_keypair(out_dir: Path) -> tuple[str, str]:
    private_path = out_dir / "jwt_private.pem"
    public_path = out_dir / "jwt_public.pem"
    if private_path.exists() and public_path.exists():
        print(f"Reusing existing keypair in {out_dir}")
        return private_path.read_text(encoding="utf-8"), public_path.read_text(encoding="utf-8")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    private_path.write_text(private_pem, encoding="utf-8")
    public_path.write_text(public_pem, encoding="utf-8")
    print(f"Generated keypair in {out_dir} (private key is git-ignored — never commit it)")
    return private_pem, public_pem


def upsert_env_value(env_file: Path, key: str, value: str) -> None:
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    prefix = f"{key}="
    lines = [line for line in lines if not line.startswith(prefix)]
    lines.append(f"{prefix}{value}")
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("keys"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()

    _, public_pem = load_or_generate_keypair(args.out_dir)
    escaped = public_pem.strip().replace("\n", "\\n")
    upsert_env_value(args.env_file, "JWT_PUBLIC_KEY", escaped)
    print(f"JWT_PUBLIC_KEY written to {args.env_file}")
    print("Next: uv run python scripts/seed.py, then scripts/mint_token.py --persona member-a")


if __name__ == "__main__":
    main()
