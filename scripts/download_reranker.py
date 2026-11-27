"""Fetch the pinned ONNX cross-encoder for the rerank slot (ticket 15).

Downloads ms-marco-MiniLM-L-6-v2 (dynamically quantized, ~23 MB) and its
tokenizer from the Xenova HuggingFace mirror into models/reranker/
(git-ignored). Both artifacts are SHA-256 pinned: a changed upstream file
fails loudly instead of silently changing rerank behavior between eval runs.
Idempotent — a file already carrying the pinned hash is skipped.

Usage:
    uv run python scripts/download_reranker.py [--dest models/reranker]
"""

import argparse
import hashlib
import sys
from pathlib import Path

import httpx

BASE_URL = "https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/resolve/main/"
# local filename -> (upstream path, pinned SHA-256)
ARTIFACTS = {
    "model_quantized.onnx": (
        "onnx/model_quantized.onnx",
        "e9d8ebf845c413e981c175bfe49a3bfa9b3dcce2a3ba54875ee5df5a58639fbe",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=Path("models/reranker"))
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        for filename, (upstream, pinned) in ARTIFACTS.items():
            target = args.dest / filename
            if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == pinned:
                print(f"  {filename}: already present (pinned hash) — skipped")
                continue
            print(f"  {filename}: downloading {BASE_URL}{upstream}")
            response = client.get(BASE_URL + upstream)
            response.raise_for_status()
            digest = hashlib.sha256(response.content).hexdigest()
            if digest != pinned:
                print(f"error: {filename} hash {digest} does not match the pin {pinned}")
                return 1
            target.write_bytes(response.content)
            print(f"  {filename}: {len(response.content)} bytes, sha256 verified")
    print(f"reranker model ready in {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
