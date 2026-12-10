"""Exercise an installed web server over HTTP with a real speech engine."""

import argparse
import io
import json
import time
import zipfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(base, path, expected=200, data=None):
    try:
        with urlopen(Request(base + path, data=data), timeout=5) as reply:
            assert reply.status == expected, (path, reply.status)
            return reply.read(), reply.headers
    except HTTPError as error:
        raise AssertionError(f"{path}: HTTP {error.code}: {error.read()!r}") from error


def wait_for_config(base):
    deadline = time.monotonic() + 30
    while True:
        try:
            body, _ = request(base, "/api/config")
            return json.loads(body)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def wait_for_job(base, path, expected):
    deadline = time.monotonic() + 90
    while True:
        body, _ = request(base, path)
        job = json.loads(body)
        if job["status"] == expected:
            return job
        if job["status"] in {"failed", "cancelled", "done"} or time.monotonic() >= deadline:
            raise AssertionError(f"Expected {expected}, got {job['status']}: {job['error']}")
        time.sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("engine")
    parser.add_argument("voice")
    args = parser.parse_args()

    config = wait_for_config(args.url)
    assert config["engine"] == args.engine, config["engine"]
    assert args.voice in {voice["id"] for voice in config["voices"]}
    guide, _ = request(args.url, "/guide")
    assert b"Web interface guide" in guide

    uploaded, _ = request(
        args.url, "/api/books?filename=Sample.txt", expected=201,
        data=b"Chapter 1\n\nThis is a short book for the conversion smoke test.",
    )
    path = "/api/jobs/" + json.loads(uploaded)["id"]
    wait_for_job(args.url, path, "ready")
    settings = json.dumps({"voice": args.voice, "output": "both", "workers": 1}).encode()
    request(args.url, path + "/start", expected=202, data=settings)
    job = wait_for_job(args.url, path, "done")

    files = {}
    for item in job["files"]:
        contents, headers = request(args.url, item["url"])
        assert headers["Cache-Control"] == "no-store"
        assert len(contents) == item["size"] > 0
        files[item["name"].rsplit(".", 1)[-1]] = contents
    assert files["m4b"][4:8] == b"ftyp"
    assert files["txt"]
    with zipfile.ZipFile(io.BytesIO(files["zip"])) as archive:
        assert any(item.filename.endswith(".mp3") and item.file_size > 0
                   for item in archive.infolist())
        assert archive.testzip() is None
    print(f"{args.engine}: guide, upload, analysis, conversion and downloads passed.")


if __name__ == "__main__":
    main()
