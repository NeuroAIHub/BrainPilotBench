"""Agent client. The owner mounts one run-specific Unix socket into the workspace."""
import argparse
import json
import os
from pathlib import Path
import socket
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("query", "select"))
    parser.add_argument("layer", type=int, choices=range(32))
    args = parser.parse_args()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect(os.environ.get("BPB_BRAINSCORE_SOCKET", "brain-score.sock"))
        client.sendall(json.dumps(vars(args)).encode() + b"\n")
        with client.makefile("rb") as stream:
            result = json.loads(stream.readline(2048))
    if "error" in result:
        sys.exit(result["error"])
    if args.action == "select":
        Path("selection.json").write_text(json.dumps(result) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
