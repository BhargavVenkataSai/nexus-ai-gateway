"""Check public contracts and scan a tracked snapshot plus every reachable Git ref."""

import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def contracts() -> None:
    pin = Path(".node-version").read_text().strip()
    frontend = Path("apps/frontend")
    package = json.loads((frontend / "package.json").read_text())
    assert package["engines"]["node"] == pin
    assert (
        (frontend / "Dockerfile")
        .read_text()
        .startswith(f"FROM node:{pin}-bookworm-slim@sha256:")
    )
    workflow = Path(".github/workflows/foundation.yml").read_text()
    assert f'NEXUS_NODE_VERSION: "{pin}"' in workflow
    print(f"Node project, package, Docker and CI pins: {pin}")

    docs = [Path("README.md"), *Path("docs").rglob("*.md")]
    links = examples = tables = 0
    for doc in docs:
        content = unquote(doc.read_text(encoding="utf-8"))
        for link in re.findall(r"\]\(([^)]+)\)", content):
            if not link.startswith(("https://", "http://", "#")):
                assert (doc.parent / link.split("#")[0]).is_file(), (doc, link)
                links += 1
        for block in re.findall(r"```json\n(.*?)\n```", content, flags=re.DOTALL):
            json.loads(block)
            examples += 1
        width = 0
        for line in content.splitlines():
            if not line.startswith("|"):
                width = 0
                continue
            columns = line.count("|")
            if not width:
                width = columns
                tables += 1
            assert width == columns, (doc, line)
        if re.search(
            r"(?i)\b[a-z]:[\\/][^\n]*\.(png|jpe?g|svg|webp|gif|avif|bmp)", content
        ):
            raise ValueError(f"Machine-local image path in {doc}")
    print(f"Documentation: {len(docs)} Markdown files, 0 drive-local image paths")
    decisions = Path("docs/DECISIONS.md").read_text(encoding="utf-8")
    numbers = [int(i) for i in re.findall(r"^## ADR (\d+)", decisions, re.MULTILINE)]
    assert numbers == list(range(1, len(numbers) + 1))
    print(
        f"Checked {links} local links, {examples} JSON examples, {tables} tables and {len(numbers)} decisions"
    )

    canonical = "/health/ready/access"
    router = Path("apps/backend/app/api/health.py").read_text()
    assert 'prefix="/health"' in router and '@router.get("/ready/access")' in router
    required = [
        frontend / "Caddyfile",
        frontend / "src/services/health.ts",
        Path("README.md"),
        Path("docs/API_SPECIFICATION.md"),
        Path("docs/ARCHITECTURE.md"),
        Path("docs/TESTING_STRATEGY.md"),
    ]
    for path in required:
        assert canonical in path.read_text(encoding="utf-8"), path
    for path in [*docs, *required[:2]]:
        assert set(
            re.findall(r"/health/ready/[\w-]+", path.read_text(encoding="utf-8"))
        ) <= {canonical}, path
    print(f"Access readiness: {canonical} in FastAPI, Caddy, UI, README and contracts")


def scan(scanner: str) -> None:
    if git("rev-parse", "--is-shallow-repository") != "false":
        raise RuntimeError("Complete Git history required")
    files = git("ls-files", "-z").rstrip("\0").split("\0")
    flags = ["--no-banner", "--redact=100"]
    # Keep ignored local credentials, generated files and dependency trees out of the export.
    with TemporaryDirectory() as directory:
        for name in files:
            source = Path(name)
            if source.is_symlink() or source.name == ".env":
                raise ValueError("Unexpected tracked link or environment file")
            target = Path(directory) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        subprocess.run([scanner, "dir", *flags, directory], check=True)
        print(f"Tracked files: {len(files)} scanned")
    subprocess.run(
        [scanner, "git", *flags, "--log-opts=--all --full-history -m", "."], check=True
    )
    print(f"Git history: {git('rev-list', '--all', '--count')} reachable commits")


if __name__ == "__main__":
    os.chdir(ROOT)
    parser = argparse.ArgumentParser()
    parser.add_argument("--gitleaks", default="gitleaks")
    args = parser.parse_args()
    contracts()
    scan(args.gitleaks)
