# -*- coding: utf-8 -*-
"""通过 socket 连到网关 57800，测试 connect/status。"""
import socket
import json
import time

HOST = "127.0.0.1"
PORT = 57800


def send_cmd(cmd, args=None, timeout=30):
    req = {"id": "test_%d" % int(time.time() * 1000), "cmd": cmd}
    if args:
        req["args"] = args
    data = json.dumps(req, ensure_ascii=False) + "\n"
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect((HOST, PORT))
    s.sendall(data.encode("utf-8"))
    buf = b""
    while b"\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            break
        buf += chunk
    s.close()
    line = buf.split(b"\n")[0].decode("utf-8", errors="replace")
    return json.loads(line)


if __name__ == "__main__":
    print("=== status ===")
    try:
        r = send_cmd("status", timeout=10)
        print(json.dumps(r, ensure_ascii=False, indent=2))
    except Exception as e:
        print("status 失败:", e)

    print("\n=== connect (account_id=39134967) ===")
    try:
        r = send_cmd("connect", {"account_id": "39134967"}, timeout=60)
        print(json.dumps(r, ensure_ascii=False, indent=2))
    except Exception as e:
        print("connect 失败:", e)

    print("\n=== status 再次 ===")
    try:
        r = send_cmd("status", timeout=10)
        print(json.dumps(r, ensure_ascii=False, indent=2))
    except Exception as e:
        print("status 失败:", e)
