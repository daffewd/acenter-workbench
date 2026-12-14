# -*- coding: utf-8 -*-
"""测试网关业务命令：account / positions / quotes。"""
import socket
import json
import time

HOST = "127.0.0.1"
PORT = 57800

def send_cmd(cmd, args=None, timeout=20):
    req = {"id": "t%d" % int(time.time()*1000), "cmd": cmd}
    if args: req["args"] = args
    data = json.dumps(req, ensure_ascii=False) + "\n"
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect((HOST, PORT))
    s.sendall(data.encode("utf-8"))
    buf = b""
    while b"\n" not in buf:
        chunk = s.recv(65536)
        if not chunk: break
        buf += chunk
    s.close()
    return json.loads(buf.split(b"\n")[0].decode("utf-8"))

if __name__ == "__main__":
    print("=== account ===")
    print(json.dumps(send_cmd("account"), ensure_ascii=False, indent=2))
    print("\n=== positions ===")
    print(json.dumps(send_cmd("positions"), ensure_ascii=False, indent=2))
    print("\n=== quotes 600519 ===")
    print(json.dumps(send_cmd("quotes", {"symbols": ["600519"]}), ensure_ascii=False, indent=2))
