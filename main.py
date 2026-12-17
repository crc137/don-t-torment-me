#!/usr/bin/env python3
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "3000"))
HOST = os.environ.get("HOST", "0.0.0.0")
ROOT = os.path.dirname(os.path.abspath(__file__))

class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,".mp4": "video/mp4",".mp3": "audio/mpeg",".webp": "image/webp",".png": "image/png"}

if __name__ == "__main__":
    os.chdir(ROOT)
    with ThreadingHTTPServer((HOST, PORT), Handler) as httpd:
        print(f"Serving {ROOT} on http://{HOST}:{PORT}", flush=True)
        httpd.serve_forever()
