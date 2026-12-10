import argparse
import hashlib
import re
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="Render the Homebrew formula for a stable version.")
    parser.add_argument("version", help="Version number without the v prefix")
    parser.add_argument("url", help="HTTPS release archive URL or local file URL for testing")
    parser.add_argument("archive", type=Path, help="Downloaded archive used to calculate the checksum")
    parser.add_argument("output", type=Path, help="Path for the generated Ruby formula")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("Specify a stable version as MAJOR.MINOR.PATCH.")
    if not re.fullmatch(r"(?:https://|file:///)[A-Za-z0-9/.%_+@~-]+", args.url):
        parser.error("Specify a valid archive URL. Encode spaces as %20.")
    checksum = hashlib.sha256()
    with args.archive.open("rb") as archive:
        for chunk in iter(lambda: archive.read(65536), b""):
            checksum.update(chunk)
    template = Path(__file__).with_name("audiobook-maker.rb.in").read_text(encoding="utf-8")
    formula = (
        template.replace("@SOURCE_URL@", args.url)
        .replace("@SOURCE_SHA256@", checksum.hexdigest())
        .replace("@VERSION@", args.version)
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(formula, encoding="utf-8")


if __name__ == "__main__":
    main()
