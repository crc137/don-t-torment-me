#!/usr/bin/env python3

import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from urllib.parse import parse_qs, urlencode, urlparse

try:
    import psycopg as pg
except ImportError:
    import psycopg2 as pg

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.json")

def load_env(path):
    try:
        with open(path, encoding="utf-8") as env_file:
            for line in env_file:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    except OSError:
        pass

load_env(os.path.join(ROOT, ".env"))

def load_config(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        print(f"config.json not found: {path}", flush=True)
        return {}
    except (OSError, ValueError) as exc:
        print(f"config.json: {exc}", flush=True)
        return {}

CONFIG = load_config(CONFIG_PATH)
PAYMENT = CONFIG.get("payment") or {}
PAYMENT_MIN = float(PAYMENT.get("min_amount", 1))
VOICE_PRICE = float(PAYMENT.get("voice_price", 4.58))
BUSY_AFTER = int(PAYMENT.get("busy_after", 10))
LOAD_WINDOW = int(PAYMENT.get("window_minutes", 10))

def config_tokens(config):
    cdn = config.get("cdn", "")
    tokens = {"cdn": cdn}
    def collect(prefix, values, resolve):
        for key, value in values.items():
            if isinstance(value, dict):
                collect(f"{prefix}{key}.", value, resolve)
            elif isinstance(value, str):
                tokens[f"{prefix}{key}"] = (value if "://" in value else cdn + value) if resolve else value
    for section, values in config.items():
        if isinstance(values, dict):
            collect(f"{section}.", values, section == "site")
    return tokens

TOKENS = config_tokens(CONFIG)

def render_tokens(text):
    for token, value in TOKENS.items():
        text = text.replace("{{" + token + "}}", value)
    return text

TURNSTILE_VERIFY_URL = (CONFIG.get("services") or {}).get("turnstile_verify", "https://challenges.cloudflare.com/turnstile/v0/siteverify")
SUMUP_API = (CONFIG.get("services") or {}).get("sumup_api", "https://api.sumup.com/v0.1")

def sumup_request(method, path, payload=None):
    request = urllib.request.Request(SUMUP_API + path,data=json.dumps(payload).encode("utf-8") if payload is not None else None,method=method,headers={"Authorization": f"Bearer {os.environ.get('SUMUP_API_KEY', '')}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        body = response.read().decode("utf-8")
    return json.loads(body) if body else {}

def paid_checkout(checkout_id):
    if not isinstance(checkout_id, str) or not re.fullmatch(r"[A-Za-z0-9-]{6,64}", checkout_id):
        return None
    try:
        checkout = sumup_request("GET", "/checkouts/" + checkout_id)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if checkout.get("status") != "PAID":
        return None
    if checkout.get("merchant_code") and checkout["merchant_code"] != os.environ.get("SUMUP_MERCHANT_CODE", ""):
        return None
    return checkout

def turnstile_enabled():
    return bool(os.environ.get("TURNSTILE_SECRET")) and os.environ.get("PY_ENV", "").strip().lower() != "development"

def verify_turnstile(token, client_ip):
    if not turnstile_enabled():
        return True
    secret = os.environ.get("TURNSTILE_SECRET", "")
    if not isinstance(token, str) or not token:
        return False
    body = urlencode({"secret": secret, "response": token, "remoteip": client_ip}).encode("utf-8")
    try:
        with urllib.request.urlopen(TURNSTILE_VERIFY_URL, data=body, timeout=10) as response:
            return bool(json.loads(response.read().decode("utf-8")).get("success"))
    except (urllib.error.URLError, OSError, ValueError):
        return False

TOKENS["turnstile.sitekey"] = os.environ.get("TURNSTILE_SITE_KEY", "")
TOKENS["turnstile.head"] = f'<script src="{TOKENS["turnstile.script"]}" async defer></script>' if turnstile_enabled() else ""
TOKENS["turnstile.widget"] = f'<div class="cf-turnstile" data-sitekey="{TOKENS["turnstile.sitekey"]}" data-theme="light"></div>' if turnstile_enabled() else ""

PORT = int(os.environ.get("PORT", "3000"))
HOST = os.environ.get("HOST", "0.0.0.0")
INBOX = os.path.join(ROOT, "letters.jsonl")
DB_PATH = os.path.join(ROOT, "letters.db")
STREAM_PID = os.path.join(ROOT, ".stream.pid")
STREAM_LOG = os.path.join(ROOT, ".stream-cache", "stream.log")
STREAM_LOCK = threading.Lock()
TOKEN_COOKIE = "wish_token"
MAX_LETTERS_PER_IP = 3
BLOCKED_WORDS = {"блядь", "бля", "сука", "хуй", "хуя", "пизда", "пиздец", "ебать", "еблан","мудак", "мудила", "гандон", "долбоеб", "шлюха", "чмо","fuck", "fucking", "shit", "bitch", "asshole", "bastard", "motherfucker","cunt", "dickhead", "retard"}
LEET = str.maketrans({"0": "o", "1": "i", "!": "i", "3": "e", "4": "a","@": "a", "5": "s", "$": "s", "7": "t"})
RATE_LIMIT = defaultdict(deque)
DB_LOCK = threading.Lock()

_db_url = None

def database_urls():
    internal = os.environ.get("DATABASE_URL_INTERNAL_CREDENTIALS")
    external = os.environ.get("DATABASE_URL_EXTERNAL_CREDENTIALS")
    prefer_internal = os.environ.get("DATABASE_URL_PREFERENCE", "internal").strip().lower() == "internal"
    ordered = [internal, external] if prefer_internal else [external, internal]
    return [url for url in ordered if url]

def connect_db():
    global _db_url
    if _db_url:
        return pg.connect(_db_url, connect_timeout=5)
    urls = database_urls()
    if not urls:
        raise RuntimeError("Database is not configured: set DATABASE_URL_INTERNAL_CREDENTIALS or DATABASE_URL_EXTERNAL_CREDENTIALS.")
    error = None
    for url in urls:
        try:
            con = pg.connect(url, connect_timeout=5)
            _db_url = url
            return con
        except pg.OperationalError as exc:
            error = exc
    raise error

@contextmanager
def db_connection():
    with DB_LOCK:
        con = connect_db()
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

def init_db():
    with db_connection() as con, con.cursor() as cur:
        cur.execute("""CREATE TABLE IF NOT EXISTS wishes (id BIGSERIAL PRIMARY KEY,received_at TEXT NOT NULL,name TEXT NOT NULL,wish TEXT NOT NULL,fingerprint TEXT NOT NULL UNIQUE,ip TEXT NOT NULL,user_agent TEXT)""")
        cur.execute("CREATE INDEX IF NOT EXISTS wishes_ip ON wishes(ip)")
        cur.execute("CREATE TABLE IF NOT EXISTS spent (fingerprint TEXT PRIMARY KEY, reason TEXT, created_at TEXT NOT NULL)")
        cur.execute("ALTER TABLE wishes ADD COLUMN IF NOT EXISTS tier TEXT NOT NULL DEFAULT 'free'")
        cur.execute("ALTER TABLE wishes ADD COLUMN IF NOT EXISTS checkout_ref TEXT")
        cur.execute("ALTER TABLE wishes DROP CONSTRAINT IF EXISTS wishes_fingerprint_key")
    migrate_from_sqlite()

def migrate_from_sqlite():
    if not os.path.exists(DB_PATH):
        return
    try:
        old = sqlite3.connect(DB_PATH)
        try:
            wishes = old.execute("SELECT received_at, name, wish, fingerprint, ip, user_agent FROM wishes").fetchall()
            try:
                spent = old.execute("SELECT fingerprint, reason, created_at FROM spent").fetchall()
            except sqlite3.OperationalError:
                spent = []
        finally:
            old.close()
    except sqlite3.Error:
        return
    if not wishes and not spent:
        return
    with db_connection() as con, con.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM wishes")
        if cur.fetchone()[0] == 0:
            for row in wishes:
                cur.execute("INSERT INTO wishes (received_at, name, wish, fingerprint, ip, user_agent) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", row)
        cur.execute("SELECT COUNT(*) FROM spent")
        if cur.fetchone()[0] == 0:
            for row in spent:
                cur.execute("INSERT INTO spent (fingerprint, reason, created_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", row)

def wish_spent(fingerprint):
    with db_connection() as con, con.cursor() as cur:
        cur.execute("SELECT 1 FROM wishes WHERE fingerprint = %s UNION ALL SELECT 1 FROM spent WHERE fingerprint = %s LIMIT 1", (fingerprint, fingerprint))
        return cur.fetchone() is not None

def record_spent(fingerprint, reason):
    with db_connection() as con, con.cursor() as cur:
        cur.execute("INSERT INTO spent (fingerprint, reason, created_at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (fingerprint, reason, datetime.now(timezone.utc).isoformat()))

def normalize_for_check(value):
    value = unicodedata.normalize("NFKC", value).casefold().translate(LEET)
    return "".join(ch for ch in value if ch.isalnum())

NORMALIZED_BLOCKED = {normalize_for_check(word) for word in BLOCKED_WORDS}

def contains_blocked_word(value):
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold(), flags=re.UNICODE)
    normalized_words = [normalize_for_check(word) for word in words]
    if any(word in NORMALIZED_BLOCKED for word in normalized_words):
        return True

    compact = normalize_for_check(value)
    return any(word and word in compact for word in NORMALIZED_BLOCKED)

LINK_MASK = "[link]"
TLDS = "com|net|org|info|biz|ru|ee|su|ua|kz|io|xyz|top|cc|tk|ml|ga|cf|gg|ly|pw|ws|cn|de|fi|lv|lt|bet|vip|casino|club|site|online|shop|click|link"
LINK_RE = re.compile(rf"[\w-]{{2,}}(?:\s*(?:\.|\(\.\)|\[\.\])\s*|\s+(?:dot|точка)\s+)(?:{TLDS})\b", re.I)
STRONG_RE = re.compile(r"https?:|www\.|\bt\s*\.\s*me\b|@\w|(?:\d[\s().-]*){9,}", re.I)
SPAM_RE = re.compile(r"\b(?:casino|казино|казик|1?xbet|букмекер|ставк|betting|крипто|crypto|usdt|bitcoin|биткоин|forex|форекс|займ(?:ы|а|у|ом|е|ов)?\b|заработ(?:ок|ка|ку|ке|ки)\b|промокод|promocode|бонус|bonus|порно|porn|секс|viagra|onlyfans|jackpot|джекпот)", re.I)

def mask_links(text):
    return LINK_RE.sub(LINK_MASK, text)

def looks_like_garbage(text):
    letters = [c for c in text if c.isalpha()]
    words = re.findall(r"[^\W\d_]+", text)
    if len(letters) < 5 or len(letters) < .6 * len(re.sub(r"\s", "", text)): return True
    if any(re.search("[\u0400-\u04ff]", w) and re.search("[a-z]", w, re.I) for w in words): return True
    if any(len(w) > 25 or (len(w) >= 7 and not re.search("[aeiouyаеёиоуыэюяäöüõ]", w, re.I)) for w in words): return True
    return any(n >= 4 for n in Counter(w.casefold() for w in words if len(w) > 2).values())

def validate_letter(name, wish):
    if not isinstance(name, str) or not isinstance(wish, str):
        return "Please enter a valid name and message.", False

    name = name.strip()
    wish = wish.strip()

    if not name or len(name) > 60:
        return "Name must be between 1 and 60 characters.", False
    if not wish or len(wish) > 1000:
        return "Message must be between 1 and 1000 characters.", False

    if not all(
        unicodedata.category(ch)[0] in ("L", "M") or ch in " ._'’-"
        for ch in name
    ):
        return "Please use a normal name or nickname without symbols or code.", False

    if len(name) < 2:
        return "Please enter a name that is at least 2 characters long.", False

    if contains_blocked_word(name):
        return "Please choose a different name.", True

    suspicious_patterns = [r"<\s*/?\s*[a-z][^>]*>",r"javascript\s*:",r"data\s*:\s*text/html",r"on\w+\s*=",r"document\s*\.\s*(cookie|write)",r"window\s*\.\s*location",r"<\s*script",r"\b(eval|exec)\s*\(",r"https?://|www\."]
    if any(re.search(pattern, wish, re.IGNORECASE) for pattern in suspicious_patterns):
        return "Links and code are not allowed in letters.", True

    if STRONG_RE.search(wish) or STRONG_RE.search(name):
        return "Links, contacts and code are not allowed in letters.", True
    if SPAM_RE.search(wish) or SPAM_RE.search(name):
        return "This kind of message is not allowed here.", True
    if looks_like_garbage(wish):
        return "Please write a normal wish in a few words.", False

    if contains_blocked_word(wish):
        return "Please remove insults or offensive language from your letter.", True

    if re.search(r"(.)\1{11,}", wish, re.DOTALL):
        return "Please remove repeated spam characters.", True

    return None, False

class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,".mp4": "video/mp4",".mp3": "audio/mpeg",".webp": "image/webp",".png": "image/png",".woff2": "font/woff2",".ttf": "font/ttf"}

    def end_headers(self):
        if not self.path.startswith("/api"): self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def client_ip(self):
        for header in ("CF-Connecting-IP", "X-Forwarded-For", "X-Real-IP"):
            value = (self.headers.get(header) or "").strip()
            if value:
                return value.split(",")[0].strip()
        return self.client_address[0]

    def same_origin(self):
        hosts = {(self.headers.get("Host") or "").split(":")[0].lower()}
        forwarded_host = self.headers.get("X-Forwarded-Host")
        if forwarded_host:
            hosts.add(forwarded_host.split(":")[0].lower())
        origin = self.headers.get("Origin")
        if origin:
            return urlparse(origin).hostname in hosts
        referer = self.headers.get("Referer")
        return bool(referer) and urlparse(referer).hostname in hosts

    TEMPLATED_EXTENSIONS = {".html", ".css", ".js"}

    def stream_pid(self):
        try:
            with open(STREAM_PID, encoding="utf-8") as handle:
                pid = int(handle.read().strip() or 0)
        except (OSError, ValueError):
            return 0
        if not pid:
            return 0
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
                if handle.read().split(") ", 1)[1][:1] in ("Z", "X"):
                    return 0
        except (OSError, IndexError):
            pass
        try:
            os.kill(pid, 0)
        except OSError:
            return 0
        return pid

    @staticmethod
    def stream_log_tail(lines=10):
        try:
            with open(STREAM_LOG, encoding="utf-8", errors="replace") as handle:
                return "\n".join(handle.read().splitlines()[-lines:])
        except OSError:
            return ""

    def stream_endpoint(self, action):
        token = parse_qs(urlparse(self.path).query).get("key", [""])[0]
        expected = os.environ.get("STREAM_TOKEN", "")
        if expected and not secrets.compare_digest(token, expected):
            self.send_json(403, {"ok": False, "message": "Bad key."})
            return
        script = os.path.join(ROOT, "youtube.py")
        with STREAM_LOCK:
            pid = self.stream_pid()
            if action == "start":
                if pid:
                    self.send_json(200, {"ok": True, "pid": pid, "already": True, "message": "Stream is already running."})
                    return
                if not os.environ.get("YOUTUBE_STREAM_KEY"):
                    self.send_json(400, {"ok": False, "message": "YOUTUBE_STREAM_KEY is not set."})
                    return
                os.makedirs(os.path.dirname(STREAM_LOG), exist_ok=True)
                try:
                    broadcast = subprocess.run([sys.executable, script, "--broadcast-start"], cwd=ROOT, capture_output=True, timeout=120, text=True) if all(os.environ.get(k) for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")) else None
                    if broadcast and broadcast.returncode != 0:
                        with open(STREAM_LOG, "a", encoding="utf-8") as log_file:
                            log_file.write("broadcast-start failed:\n" + (broadcast.stdout + broadcast.stderr).strip() + "\n")
                        detail = (broadcast.stdout + broadcast.stderr).strip()[-500:]
                        print("broadcast-start failed:", detail, flush=True)
                        self.send_json(502, {"ok": False, "message": "YouTube broadcast could not be resumed. Stream was not started.", "log": detail})
                        return
                except (OSError, subprocess.SubprocessError) as exc:
                    self.send_json(502, {"ok": False, "message": f"YouTube broadcast could not be checked: {exc}"})
                    return
                with open(STREAM_LOG, "ab") as log_file:
                    process = subprocess.Popen([sys.executable, script, "--live"], cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True)
                with open(STREAM_PID, "w", encoding="utf-8") as handle:
                    handle.write(str(process.pid))
                time.sleep(2)
                tail = self.stream_log_tail()
                if process.poll() is not None:
                    try:
                        os.remove(STREAM_PID)
                    except OSError:
                        pass
                    self.send_json(500, {"ok": False, "message": "Stream exited right after start.", "log": tail})
                    return
                self.send_json(200, {"ok": True, "pid": process.pid, "log": tail})
            else:
                if not pid:
                    self.send_json(200, {"ok": True, "already": True, "message": "Stream is not running."})
                    return
                try:
                    os.killpg(pid, signal.SIGTERM)
                except OSError:
                    pass
                for _ in range(20):
                    if not self.stream_pid():
                        break
                    time.sleep(.25)
                if self.stream_pid():
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        pass
                    time.sleep(.5)
                try:
                    os.remove(STREAM_PID)
                except OSError:
                    pass
                self.send_json(200, {"ok": True})

    def templated_path(self):
        path = self.translate_path(urlparse(self.path).path)
        if os.path.isdir(path):
            path = os.path.join(path, "index.html")
        if os.path.splitext(path)[1] in self.TEMPLATED_EXTENSIONS and os.path.isfile(path):
            return path
        return None

    def send_templated(self, path, with_body=True):
        try:
            with open(path, encoding="utf-8") as handle:
                payload = render_tokens(handle.read()).encode("utf-8")
        except OSError:
            return False
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if with_body:
            self.wfile.write(payload)
        return True

    def do_HEAD(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/.") or parsed.path in ("/letters.db", "/letters.jsonl"):
            self.send_error(404)
            return
        path = self.templated_path()
        if path and self.send_templated(path, with_body=False):
            return
        super().do_HEAD()

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/.") or parsed.path in ("/letters.db", "/letters.jsonl"):
            self.send_error(404)
            return
        if parsed.path in ("/api/stream/start", "/api/stream/stop"):
            self.stream_endpoint(parsed.path.rsplit("/", 1)[-1])
            return
        if parsed.path == "/api/token":
            token = secrets.token_hex(16)
            body = json.dumps({"token": token}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", f"{TOKEN_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=3600")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/api/status":
            fingerprint = parse_qs(parsed.query).get("fp", [""])[0]
            sent = bool(re.fullmatch(r"[0-9a-f]{64}", fingerprint or "")) and wish_spent(fingerprint)
            self.send_json(200, {"sent": sent})
            return
        if parsed.path == "/api/donations":
            after = parse_qs(parsed.query).get("after", ["0"])[0]
            try:
                after_id = max(0, int(after))
            except ValueError:
                after_id = 0
            with db_connection() as con, con.cursor() as cur:
                cur.execute("SELECT id, received_at, name, wish, tier FROM wishes WHERE id > %s ORDER BY id LIMIT 20", (after_id,))
                items = [{"id": row[0], "received_at": row[1], "name": mask_links(row[2]), "wish": mask_links(row[3])[:160], "voice": row[4] == "voice"} for row in cur.fetchall()]
                cur.execute("SELECT COALESCE(MAX(id), 0) FROM wishes")
                last = cur.fetchone()[0]
            self.send_json(200, {"items": items, "last": last})
            return
        if parsed.path == "/api/load":
            since = (datetime.now(timezone.utc) - timedelta(minutes=LOAD_WINDOW)).isoformat()
            with db_connection() as con, con.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM wishes WHERE received_at > %s", (since,))
                waiting = cur.fetchone()[0]
            self.send_json(200, {"busy": waiting >= BUSY_AFTER, "waiting": waiting, "min_amount": PAYMENT_MIN, "voice_price": VOICE_PRICE, "turnstile": turnstile_enabled()})
            return
        if parsed.path == "/api/checkout":
            checkout_id = parse_qs(parsed.query).get("id", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9-]{6,64}", checkout_id or ""):
                self.send_json(400, {"ok": False, "message": "Invalid checkout id."})
                return
            try:
                checkout = sumup_request("GET", "/checkouts/" + checkout_id)
            except (urllib.error.URLError, OSError, ValueError):
                self.send_json(502, {"ok": False, "message": "Payment provider is unavailable."})
                return
            if checkout.get("merchant_code") and checkout["merchant_code"] != os.environ.get("SUMUP_MERCHANT_CODE", ""):
                self.send_json(403, {"ok": False, "message": "Unknown checkout."})
                return
            self.send_json(200, {"status": checkout.get("status", "PENDING"), "transaction": checkout.get("transaction_code") or checkout.get("transaction_id")})
            return
        path = self.templated_path()
        if path and self.send_templated(path):
            return
        super().do_GET()

    def create_checkout(self):
        if not self.same_origin():
            self.send_json(403, {"ok": False, "message": "This request did not come from the site."})
            return
        merchant = os.environ.get("SUMUP_MERCHANT_CODE", "")
        if not os.environ.get("SUMUP_API_KEY") or not merchant:
            self.send_json(503, {"ok": False, "message": "Payments are not configured."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length).decode("utf-8")) if 0 < length <= 4096 else {}
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            data = {}
        try:
            amount = round(float(data.get("amount", 0)), 2)
        except (TypeError, ValueError):
            amount = 0
        if not 0.5 <= amount <= 100:
            self.send_json(400, {"ok": False, "message": "Invalid amount."})
            return
        scheme = self.headers.get("X-Forwarded-Proto", "http")
        host = self.headers.get("Host") or "localhost"
        try:
            checkout = sumup_request("POST", "/checkouts", {"amount": amount,"checkout_reference": f"WISH-{secrets.token_hex(8)}","currency": "EUR","merchant_code": merchant,"description": str(data.get("description") or "Santa letter")[:120],"redirect_url": f"{scheme}://{host}/?payment=1"})
        except (urllib.error.URLError, OSError, ValueError):
            self.send_json(502, {"ok": False, "message": "Payment provider is unavailable."})
            return
        self.send_json(200, {"ok": True, "id": checkout.get("id"), "url": checkout.get("hosted_checkout_url", "")})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/api/stream/start", "/api/stream/stop"):
            self.stream_endpoint(parsed.path.rsplit("/", 1)[-1])
            return
        if self.path == "/api/checkout":
            self.create_checkout()
            return
        if self.path != "/api/letter":
            self.send_json(404, {"ok": False, "message": "Not found."})
            return

        if not self.same_origin():
            self.send_json(403, {"ok": False, "message": "This request did not come from the site."})
            return
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site and fetch_site != "same-origin":
            self.send_json(403, {"ok": False, "message": "This request did not come from the site."})
            return
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        cookie_token = cookie.get(TOKEN_COOKIE)
        header_token = self.headers.get("X-Wish-Token", "")
        if not cookie_token or not header_token or not secrets.compare_digest(cookie_token.value, header_token):
            self.send_json(403, {"ok": False, "message": "Session expired. Please reload the page."})
            return
        if "application/json" not in self.headers.get("Content-Type", ""):
            self.send_json(415, {"ok": False, "message": "Unsupported request."})
            return

        client_ip = self.client_ip()
        now = time.time()
        requests = RATE_LIMIT[client_ip]
        while requests and now - requests[0] > 60:
            requests.popleft()
        if len(requests) >= 5:
            self.send_json(429, {"ok": False, "message": "Please wait a moment before sending another letter."})
            return
        requests.append(now)

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16_384:
                self.send_json(413, {"ok": False, "message": "The letter is too large."})
                return
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(400, {"ok": False, "message": "Invalid request."})
            return

        name = data.get("name") if isinstance(data, dict) else None
        wish = data.get("wish") if isinstance(data, dict) else None
        fingerprint = data.get("fingerprint") if isinstance(data, dict) else None

        letter_ip = client_ip
        reported_ip = data.get("ip") if isinstance(data, dict) else None
        if letter_ip in ("127.0.0.1", "::1") and isinstance(reported_ip, str):
            try:
                letter_ip = str(ip_address(reported_ip.strip()))
            except ValueError:
                pass

        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            self.send_json(400, {"ok": False, "message": "Could not identify this device. Please reload the page."})
            return
        checkout_id = data.get("checkout") if isinstance(data, dict) else None
        voice = bool(data.get("voice")) if isinstance(data, dict) else False
        paid = paid_checkout(checkout_id) if checkout_id else None
        if checkout_id and not paid:
            self.send_json(400, {"ok": False, "retry": True, "code": "payment", "message": "Payment was not completed. Please try again."})
            return
        if paid:
            try:
                amount = float(paid.get("amount") or 0)
            except (TypeError, ValueError):
                amount = 0
            if amount + 1e-9 < PAYMENT_MIN + (VOICE_PRICE if voice else 0):
                self.send_json(400, {"ok": False, "retry": True, "code": "payment", "message": "The payment does not cover the voice option."})
                return
        if not paid and wish_spent(fingerprint):
            self.send_json(409, {"ok": False, "message": "A wish from this device has already been sent."})
            return
        captcha = data.get("captcha") if isinstance(data, dict) else None
        if not paid and not verify_turnstile(captcha, letter_ip):
            self.send_json(400, {"ok": False, "retry": True, "message": "Please complete the check and try again."})
            return

        problem, violation = validate_letter(name, wish)
        if problem:
            if violation:
                record_spent(fingerprint, problem)
            self.send_json(400, {"ok": False, "message": problem})
            return

        entry = {"received_at": datetime.now(timezone.utc).isoformat(),"name": name.strip(),"wish": wish.strip(),"fingerprint": fingerprint,"ip": letter_ip}
        try:
            with db_connection() as con, con.cursor() as cur:
                if paid:
                    cur.execute("SELECT 1 FROM wishes WHERE checkout_ref = %s", (checkout_id,))
                    if cur.fetchone():
                        self.send_json(409, {"ok": False, "message": "This payment was already used."})
                        return
                if not paid:
                    cur.execute("SELECT 1 FROM wishes WHERE fingerprint = %s", (fingerprint,))
                    if cur.fetchone():
                        self.send_json(409, {"ok": False, "message": "A wish from this device has already been sent."})
                        return
                    cur.execute("SELECT COUNT(*) FROM wishes WHERE ip = %s AND received_at LIKE %s", (letter_ip, f"{datetime.now(timezone.utc).year}%"))
                    if cur.fetchone()[0] >= MAX_LETTERS_PER_IP:
                        self.send_json(429, {"ok": False, "message": "Too many letters from this network. Please try again later."})
                        return
                cur.execute(
                    "INSERT INTO wishes (received_at, name, wish, fingerprint, ip, user_agent, tier, checkout_ref) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (entry["received_at"], entry["name"], entry["wish"], fingerprint, letter_ip, self.headers.get("User-Agent", ""), "voice" if paid and voice else ("paid" if paid else "free"), checkout_id),
                )
            with open(INBOX, "a", encoding="utf-8") as inbox:
                inbox.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except (OSError, pg.Error):
            self.send_json(500, {"ok": False, "message": "The letter could not be saved. Please try again later."})
            return

        self.send_json(200, {"ok": True})

init_db()

if __name__ == "__main__":
    os.chdir(ROOT)
    with ThreadingHTTPServer((HOST, PORT), Handler) as httpd:
        print(f"Serving {ROOT} on http://{HOST}:{PORT}", flush=True)
        print(f"Accepted letters are saved to: {INBOX} and Postgres (DATABASE_URL_* from .env)", flush=True)
        httpd.serve_forever()
