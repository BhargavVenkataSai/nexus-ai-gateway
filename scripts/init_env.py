"""Write development-only credentials once. Existing configuration is never replaced."""

from pathlib import Path
from secrets import token_hex

root = Path(__file__).resolve().parents[1]
try:
    with (root / ".env").open("x", encoding="utf-8") as env:
        for name in ("POSTGRES_PASSWORD", "APP_DB_PASSWORD", "REDIS_PASSWORD"):
            env.write(f"{name}={token_hex(32)}\n")
        env.write("NEXUS_PORT=8443\n")
except FileExistsError:
    print("Keeping existing .env")
else:
    print("Created local .env with independent random credentials")
