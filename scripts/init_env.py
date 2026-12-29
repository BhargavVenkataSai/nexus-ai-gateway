"""Write development-only credentials once. Existing configuration is never replaced."""

from pathlib import Path
from secrets import token_hex

root = Path(__file__).resolve().parents[1]
path = root / ".env"
existing = path.read_text(encoding="utf-8") if path.exists() else ""
names = {line.partition("=")[0].strip() for line in existing.splitlines()}
keys = (
    "POSTGRES_PASSWORD",
    "APP_DB_PASSWORD",
    "REDIS_PASSWORD",
    "JWT_SECRET",
    "IDENTITY_SECRET",
    "GATEWAY_KEY_SECRET",
    "PROVIDER_ENCRYPTION_KEY",
)
missing = [f"{name}={token_hex(32)}" for name in keys if name not in names]
if "NEXUS_PORT" not in names:
    missing.append("NEXUS_PORT=8443")
if missing:
    with path.open("a", encoding="utf-8") as env:
        if existing and not existing.endswith("\n"):
            env.write("\n")
        env.write("\n".join(missing) + "\n")
print("Local configuration ready. Existing values preserved.")
