"""Interactive first-run setup for two playtest accounts on the same LAN."""
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
os.chdir(Path(__file__).resolve().parent)
if not Path("room.crt").exists():
    if Path("room.key").exists():sys.exit("Restore room.crt to match the existing room.key.")
    openssl=shutil.which("openssl")
    if not openssl:
        openssl=next((str(p) for p in [Path(os.environ.get("ProgramFiles","C:/Program Files"))/"Git/usr/bin/openssl.exe",Path(os.environ.get("ProgramFiles","C:/Program Files"))/"Git/mingw64/bin/openssl.exe"] if p.exists()),None)
    if not openssl:sys.exit("Install OpenSSL or Git for Windows, then run again.")
    subprocess.run([openssl,"req","-x509","-newkey","rsa:2048","-nodes","-days","365","-keyout","room.key","-out","room.crt","-subj","/CN=FernRoom"],check=True)
accounts=json.loads(Path("accounts.json").read_text()) if Path("accounts.json").exists() else {}
if not accounts:
    default=socket.gethostbyname(socket.gethostname())
    host=input(f"Host PC LAN address [{default}]: ").strip() or default
    for user in ("owner","player1","player2"):
        subprocess.run([sys.executable,"room.py","--add",user,"--address",host]+(["--owner"] if user=="owner" else []),check=True)
print("Use a different devices/PLAYER/fern-room.json on each device. Keep this window open.")
subprocess.run([sys.executable,"room.py"],check=True)
