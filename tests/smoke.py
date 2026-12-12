"""Launch a built app and check that its window loads, then that nothing is left running."""
import os
import socket
import subprocess
import sys
import tempfile
import time

home = tempfile.mkdtemp()
log = os.path.join(home, "config", "apocrypha.log")
app = subprocess.Popen([os.path.abspath(sys.argv[1])], env=dict(os.environ, APOCRYPHA_HOME=home))


def read_log():
    return open(log, encoding="utf-8", errors="replace").read() if os.path.exists(log) else ""


deadline = time.time() + 180
while "Desktop window signed in" not in read_log():
    if app.poll() is not None or time.time() > deadline:
        print("exit code:", app.poll())
        print(read_log()[-2000:])
        report = os.path.join(home, "window.log")
        if os.path.exists(report):
            print(open(report, encoding="utf-8", errors="replace").read()[-4000:])
        app.kill()
        sys.exit("the window never loaded the library")
    time.sleep(1)
port = int(read_log().rsplit("server on 127.0.0.1:", 1)[1].split()[0])
app.kill()
app.wait()
time.sleep(5)
with socket.socket() as sock:
    if sock.connect_ex(("127.0.0.1", port)) == 0:
        sys.exit("the engine kept running after the app quit")
print("window loaded, engine stopped with the app")
