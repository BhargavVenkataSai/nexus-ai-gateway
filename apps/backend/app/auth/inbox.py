"""Local delivery only. Read a link explicitly from the backend container."""

import argparse
import hashlib
import os
import tempfile
from pathlib import Path


class LocalInbox:
    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.directory = Path(tempfile.gettempdir()) / "nexus-inbox"
        self.directory.mkdir(mode=0o700, exist_ok=True)

    def file(self, email: str, purpose: str) -> Path:
        return self.directory / hashlib.sha256(f"{purpose}:{email.lower()}".encode()).hexdigest()

    def deliver(self, email: str, purpose: str, token: str) -> None:
        with tempfile.NamedTemporaryFile(mode="w", dir=self.directory, delete=False) as message:
            message.write(f"{self.origin}/#{purpose}={token}")
        os.replace(message.name, self.file(email, purpose))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("email")
    parser.add_argument("purpose", choices=["verify", "reset", "invite"])
    args = parser.parse_args()
    link = LocalInbox("").file(args.email, args.purpose)
    if not link.exists():
        parser.error("No delivery in this local inbox")
    print(link.read_text())
