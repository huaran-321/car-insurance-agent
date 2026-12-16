"""答辩用：静态服务前端 dist（SPA history 回退到 index.html）。python serve_dist.py [port]"""
import http.server, os, sys, functools

ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                    "frontend", "frontend", "dist")
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 4173

class SPAHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                      ".mp4": "video/mp4", ".wasm": "application/wasm"}
    def send_head(self):
        path = self.translate_path(self.path)
        if not os.path.exists(path) and "/api" not in self.path:
            self.path = "/index.html"
        return super().send_head()
    def log_message(self, fmt, *args):
        pass

os.chdir(ROOT)
http.server.ThreadingHTTPServer(("0.0.0.0", PORT),
                                functools.partial(SPAHandler)).serve_forever()
