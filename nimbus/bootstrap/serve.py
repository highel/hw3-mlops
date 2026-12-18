"""Общая точка композиции для Compose и тестового стенда с отдельными процессами."""

import argparse
from tempfile import TemporaryDirectory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=("domain", "agent"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if args.service == "domain":
        from nimbus.nimbusdesk.bootstrap.app import build_application
    else:
        from nimbus.bootstrap.agent import build_application

    with TemporaryDirectory(prefix=f"nimbus-{args.service}-openapi-") as static_root:
        build_application(args.host, args.port, static_root).run()


if __name__ == "__main__":
    main()
