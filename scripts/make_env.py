"""Creates .env from .env.example with random secrets. Never overwrites an existing file."""
import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent.parent
target = root / ".env"
text = (root / ".env.example").read_text(encoding="utf-8")
alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # without look-alike characters
code = "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3))
text = text.replace("<code>", code).replace("<hosted>", secrets.token_hex(24))
text = "\n".join(line.replace("<random>", secrets.token_hex(24)) for line in text.splitlines()[3:]) + "\n"
try:
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as f:
        f.write(text.lstrip())
except FileExistsError:
    raise SystemExit(".env already exists; delete it first if you really want new secrets")
print(f"Created .env\nSetup code, asked at the first visit to create the administrator: {code}")
