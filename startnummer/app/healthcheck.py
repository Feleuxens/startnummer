"""Container probes. Exit quietly without logging credentials or responses.

Docker starts this module every few seconds, so it uses only the standard library:
importing the application's HTTP, database, or model packages would cost far more
CPU than the probe itself.
"""

import argparse
import json
import os
import urllib.request

# Ignore proxy environment variables: both probes target the container itself.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get_json(url, timeout, headers=None):
    with _OPENER.open(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as response:
        return json.load(response)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("api", "worker"))
    args = parser.parse_args(argv)
    try:
        if args.service == "worker":
            port = int(os.environ.get("STARTNUMMER_WORKER_PORT", "8766"))
            secret = os.environ["STARTNUMMER_WORKER_SECRET"]
            health = _get_json(
                f"http://127.0.0.1:{port}/health", timeout=2, headers={"Authorization": "Bearer " + secret}
            )
            healthy = health.get("state") in {"idle", "busy"}
        else:
            health = _get_json("http://127.0.0.1:8000/api/health/ready", timeout=3)
            healthy = health.get("ready") is True
    except (KeyError, ValueError, AttributeError, OSError):
        # urllib's HTTPError and URLError, timeouts, and refused connections are OSErrors.
        healthy = False
    raise SystemExit(0 if healthy else 1)


if __name__ == "__main__":
    main()
