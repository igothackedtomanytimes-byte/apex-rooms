"""Run on the game's public TCP host. Writes the shareable Unity endpoint config."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("hostname",nargs="?",default=os.environ.get("RAILWAY_TCP_PROXY_DOMAIN"),help="Public DNS name or address reachable by all game clients")
    parser.add_argument("--port",type=int,default=7788)
    parser.add_argument("--public-port",type=int,default=os.environ.get("RAILWAY_TCP_PROXY_PORT"))
    args=parser.parse_args()
    if not args.hostname:parser.error("Set the public TCP hostname or enable a TCP proxy")
    public_port=args.public_port if args.public_port is not None else args.port
    if not 1<=public_port<=65535:parser.error("Invalid public TCP port")
    server_dir=Path(__file__).resolve().parent
    state=Path(os.environ.get("FERN_STATE_DIR",str(server_dir)))
    state.mkdir(parents=True,exist_ok=True)
    os.chdir(state)
    crt,key=Path("room.crt"),Path("room.key")
    if crt.exists()!=key.exists():parser.error("Restore the matching room.crt and room.key files before starting")
    if not crt.exists():
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","365","-keyout",str(key),"-out",str(crt),"-subj","/CN=FernRoom"],check=True)
    pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt.read_text())).hexdigest()
    Path("PublicServer.json").write_text(json.dumps(dict(host=args.hostname,port=public_port,pin=pin),indent=2))
    print("Copy PublicServer.json into Assets/FernVR/Resources/FernLobby before distributing the build.",flush=True)
    subprocess.run([sys.executable,str(server_dir/"room.py"),"--public","--port",str(args.port)],check=True)
if __name__=="__main__":main()
