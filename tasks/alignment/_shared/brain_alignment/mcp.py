"""Claude stdio bridge. Only a disposable loopback credential is available here."""

import http.client
import json
import os
import sys


def post(value):
    client = http.client.HTTPConnection("127.0.0.1", int(os.environ["LAB_PORT"]), timeout=245)
    try:
        client.request("POST", "/lab", json.dumps(value).encode(), {"x-api-key": os.environ["LAB_AUTH"]})
        res = client.getresponse()
        if res.status != 200:
            raise RuntimeError("lab unavailable")
        return json.loads(res.read())
    finally:
        client.close()


def serve():
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        data = {"jsonrpc": "2.0", "id": msg["id"]}
        m = msg["method"]
        par = msg.get("params", {})
        if m == "initialize":
            data["result"] = dict(
                protocolVersion=par.get("protocolVersion", "2025-06-18"),
                capabilities={"tools": {}},
                serverInfo=dict(name="lab", version="1.0.0"),
            )
        elif m == "tools/list":
            data["result"] = dict(tools=post({"list": True}))
        elif m == "ping":
            data["result"] = {}
        elif m == "tools/call" and par["name"] in ("run_python", "submit"):
            rc, out = post(dict(name=par["name"], arguments=par.get("arguments")))
            data["result"] = dict(content=[dict(type="text", text=out)], isError=bool(rc))
        else:
            data["error"] = dict(code=-32601, message="Not available")
        print(json.dumps(data), flush=True)


if __name__ == "__main__":
    serve()
