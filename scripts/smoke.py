"""Check a running API from the outside.

python -m scripts.smoke [--url http://localhost:8000]    run every check
python -m scripts.smoke --remember FILE                  leave a task behind, note its id
python -m scripts.smoke --recall FILE                    check that the task is still there
python -m scripts.smoke --steady SECONDS                 fail if any request fails meanwhile
"""

import argparse
import json
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
TASKS = "/api/v1/tasks"


class Api:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token

    def __call__(
        self, method: str, path: str, body: object = None, **headers: str
    ) -> tuple[int, Any]:
        sent = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        data = None if body is None else json.dumps(body).encode()
        request = Request(self.url + path, data, sent, method=method)  # noqa: S310
        try:
            with urlopen(request, timeout=10) as response:  # noqa: S310
                text = response.read()
                return response.status, json.loads(text) if text else None
        except HTTPError as error:
            return error.code, json.loads(error.read())


def check(label: str, passed: object) -> None:
    if not passed:
        raise SystemExit(f"FAILED: {label}")
    print(f"ok: {label}", flush=True)


def wait_until_ready(api: Api, seconds: int = 90) -> None:
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        try:
            if api("GET", "/ready")[0] == 200:
                return
        except (URLError, ConnectionError, TimeoutError):
            pass
        sleep(1)
    raise SystemExit("FAILED: the API did not become ready")


def full(api: Api) -> None:
    key = {"Idempotency_Key": f"smoke-{int(monotonic() * 1000)}"}
    status, task = api("POST", TASKS, {"title": "Smoke test", "priority": "high"}, **key)
    check("task created", status == 201)
    repeated, again = api("POST", TASKS, {"title": "Smoke test", "priority": "high"}, **key)
    check("retry returns the same task", (repeated, again["id"]) == (200, task["id"]))
    path = f"{TASKS}/{task['id']}"
    check("task changed", api("PATCH", path, {"status": "done"}, If_Match='"1"')[0] == 200)
    check("stale change refused", api("PATCH", path, {"status": "todo"}, If_Match='"1"')[0] == 412)
    listed = api("GET", f"{TASKS}?status=done&limit=100")[1]["items"]
    check("task listed", task["id"] in [item["id"] for item in listed])
    check("wrong input refused", api("POST", TASKS, {"title": ""})[0] == 422)
    stranger = Api(api.url, "wrong")
    check("wrong token refused", stranger("DELETE", path)[0] == 401)
    check("task deleted", api("DELETE", path)[0] == 204)


def steady(api: Api, seconds: float) -> None:
    deadline = monotonic() + seconds
    done = 0
    while monotonic() < deadline:
        try:
            status = api("GET", TASKS)[0]
        except (URLError, ConnectionError, TimeoutError) as error:
            raise SystemExit(f"FAILED: request {done + 1} got no reply: {error}") from error
        if status != 200:
            raise SystemExit(f"FAILED: request {done + 1} got {status}")
        done += 1
        sleep(0.25)  # stays below the rate limit
    check(f"{done} requests, none failed", done)


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument("--url", default="http://localhost:8000")
    cli.add_argument("--secrets", type=Path, default=ROOT / ".env")
    cli.add_argument("--remember", type=Path)
    cli.add_argument("--recall", type=Path)
    cli.add_argument("--steady", type=float)
    args = cli.parse_args()
    lines = args.secrets.read_text(encoding="utf-8").splitlines()
    secrets = dict(line.split("=", 1) for line in lines if "=" in line)
    api = Api(args.url, secrets["API_TOKEN"])

    wait_until_ready(api)
    if args.remember:
        status, task = api("POST", TASKS, {"title": "Remember me"})
        check("task stored", status == 201)
        args.remember.write_text(task["id"], encoding="utf-8")
    elif args.recall:
        identifier = args.recall.read_text(encoding="utf-8")
        check("task survived", api("GET", f"{TASKS}/{identifier}")[0] == 200)
    elif args.steady:
        steady(api, args.steady)
    else:
        full(api)


if __name__ == "__main__":
    main()
