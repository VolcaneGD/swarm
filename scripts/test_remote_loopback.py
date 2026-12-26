"""Opt-in loopback acceptance test called by the isolated CLI command matrix."""
import json
import os
import pathlib
import socket
import ssl
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    binary, data, project, actor, thread = sys.argv[1:]
    openssl = os.environ["SWARM_TEST_OPENSSL"]
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)

        def issue(name, ext):
            def run(*args):
                subprocess.run([openssl, *args], cwd=root, check=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=20)
            common = ["-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                      "-nodes", "-subj", "/CN=" + name, "-keyout", name + ".key"]
            if name == "ca":
                run("req", *common, "-x509", "-days", "1", "-out", "ca.pem",
                    "-addext", "basicConstraints=critical,CA:TRUE")
            else:
                run("req", *common, "-out", name + ".csr")
                (root / "extensions").write_text(ext, encoding="ascii")
                run("x509", "-req", "-in", name + ".csr", "-CA", "ca.pem", "-CAkey",
                    "ca.key", "-CAcreateserial", "-days", "1", "-extfile", "extensions",
                    "-out", name + ".pem")
        issue("ca", "")
        issue("server", "subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth")
        for client in ("client", "other"):
            issue(client, "extendedKeyUsage=clientAuth")
        cfg = root / "profile.json"
        audit = root / "audit.jsonl"
        profile = dict(enabled=True, bind="127.0.0.1:0", data_dir=data, project=project,
                       actor=actor, session="command-matrix", threads=[thread],
                       operations=["thread.get", "post.list", "post.create"],
                       server_chain=str(root/"server.pem"), server_key=str(root/"server.key"),
                       client_ca=str(root/"ca.pem"), client_cert=str(root/"client.pem"),
                       audit=str(audit))
        cfg.write_text(json.dumps(profile), encoding="utf8")
        proc = subprocess.Popen([binary, "remote", "serve", "--config", str(cfg)],
                                stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        try:
            addr = json.loads(proc.stdout.readline())["listening"]
            port = int(addr.rsplit(":", 1)[1])

            def send(operation, args, client="client", **extra):
                ctx = ssl.create_default_context(cafile=str(root/"ca.pem"))
                if client:
                    ctx.load_cert_chain(str(root/(client+".pem")), str(root/(client+".key")))
                with socket.create_connection(("127.0.0.1", port), timeout=6) as raw:
                    with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as conn:
                        conn.sendall((json.dumps(dict(operation=operation, args=args, **extra))+"\n").encode())
                        return json.loads(conn.makefile("rb").readline())
            for client in (None, "other"):
                try:
                    send("thread.get", {"id": thread}, client)
                except (OSError, ValueError):
                    pass
                else:
                    raise AssertionError("accepted unpinned peer")
            for op, args in [("thread.get", {"id": project}), ("identity.status", {}),
                             ("post.list", {"thread_id": thread, "image_index": 1})]:
                assert send(op, args)["error"] == "PERMISSION_DENIED"
            meta = send("thread.get", {"id": thread})["data"]
            ack = meta["thread_rules"]["ack_token"]
            args = dict(thread_id=thread, body="remote fixture private body")
            key = "93a73736-73e3-4ac2-ba71-849309c876ca"
            assert send("post.create", args, request_id=key)["error"] == "THREAD_RULES_READ_REQUIRED"
            args["thread_rules_token"] = ack
            for _ in range(2):
                assert send("post.create", args, request_id=key)["data"]["no"] == 3
            assert send("post.list", {"thread_id": thread})["data"]["items"][-1]["body"] == args["body"]
            cfg.write_text('{"enabled":false}', encoding="utf8")
            assert proc.wait(timeout=8) == 0
            events = audit.read_text(encoding="utf8")
            assert ack not in events and args["body"] not in events
            assert {"denied", "connection_failed", "ok", "stop"} <= {
                json.loads(line)["event"] for line in events.splitlines()
            }
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
