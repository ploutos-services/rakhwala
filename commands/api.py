"""`rakhwala.py api`: the server, in this process. `--check` says whether a server can run it."""
import argparse
import sys


def run(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="rakhwala.py api",
                                 description="serve the API half in this process; --check "
                                             "proves a ground can")
    ap.add_argument("--check", action="store_true", help="report prerequisites BY NAME, exit 1 on any failure")
    ap.add_argument("--timeout", type=float, default=4.0, help="seconds per reachability probe")
    args = ap.parse_args(argv)
    if args.check:
        from commands import api_check
        api_check.run(args.timeout)
    # THE PROCESS IS THE SERVER: `rakhwala.py api` binds its own
    # loopback listener at RAKHWALA_API_BIND and runs the ASGI server in-process.
    import serve
    try:
        serve.run()
    except serve.NotConfigured as e:
        print(f"rakhwala api: {e}", file=sys.stderr)
        sys.exit(2)
