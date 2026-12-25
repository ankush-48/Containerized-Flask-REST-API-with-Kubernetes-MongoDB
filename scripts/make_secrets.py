"""Write random passwords for Docker Compose and for the local cluster.

python -m scripts.make_secrets

Existing files are kept, because the database only reads its passwords the first time it starts.
"""

from pathlib import Path
from secrets import token_urlsafe

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    ROOT / ".env": ("API_TOKEN", "MONGO_PASSWORD", "MONGO_ROOT_PASSWORD"),
    ROOT / "deploy/local/task-api.env": ("API_TOKEN", "MONGO_PASSWORD"),
    ROOT / "deploy/local/mongodb.env": ("MONGO_PASSWORD", "MONGO_ROOT_PASSWORD"),
}


def main() -> None:
    kept = [path for path in FILES if path.exists()]
    if kept:
        names = ", ".join(str(path.relative_to(ROOT)) for path in kept)
        raise SystemExit(f"Nothing written: {names} already exists. Delete it to start over.")
    values = {name: token_urlsafe(32) for name in FILES[ROOT / ".env"]}
    for path, wanted in FILES.items():
        lines = [f"{name}={values[name]}\n" for name in wanted]
        path.write_text("".join(lines), encoding="utf-8", newline="\n")
        path.chmod(0o600)
        print(f"Wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
