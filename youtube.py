#!/usr/bin/env python3

import argparse
import json
import os
import queue
import random
import signal
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from array import array
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import psycopg as pg
except ImportError:
    import psycopg2 as pg

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
CACHE_DIR = os.path.join(BASE_DIR, ".stream-cache")
SAMPLE_RATE = 48000
CHANNELS = 2
CHUNK = 65536
WEATHER_CODES = {0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",45: "Fog", 48: "Rime fog",51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",56: "Freezing drizzle", 57: "Freezing drizzle",61: "Light rain", 63: "Rain", 65: "Heavy rain",66: "Freezing rain", 67: "Freezing rain",71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",80: "Rain showers", 81: "Rain showers", 82: "Heavy showers",85: "Snow showers", 86: "Snow showers",95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}

def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)

def load_config(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log(f"config.json: {exc}")
        return {}

CONFIG = load_config(CONFIG_PATH)
CDN = CONFIG.get("cdn", "https://cdn.coonlink.com/cloud/don-t-torment-me/")
STREAM = CONFIG.get("stream") or {}
SERVICES = CONFIG.get("services") or {}

def stream_db_connection():
    internal = os.environ.get("DATABASE_URL_INTERNAL_CREDENTIALS")
    external = os.environ.get("DATABASE_URL_EXTERNAL_CREDENTIALS")
    prefer_internal = (
        os.environ.get("DATABASE_URL_PREFERENCE", "internal").strip().lower()
        == "internal"
    )
    urls = [internal, external] if prefer_internal else [external, internal]
    error = None
    for url in urls:
        if not url:
            continue
        try:
            return pg.connect(url, connect_timeout=5)
        except pg.OperationalError as exc:
            error = exc
    if error:
        raise error
    raise RuntimeError("PostgreSQL is not configured.")

def load_stream_state(directory):
    con = stream_db_connection()
    try:
        with con.cursor() as cur:
            cur.execute("CREATE TABLE IF NOT EXISTS stream_state (""id SMALLINT PRIMARY KEY CHECK (id = 1), ""state JSONB NOT NULL)")
            cur.execute("SELECT state FROM stream_state WHERE id = 1")
            row = cur.fetchone()
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    if row:
        state = row[0]
        if isinstance(state, str):
            state = json.loads(state)
        return state if isinstance(state, dict) else {}
    try:
        state_path = os.path.join(directory, "broadcast.json")
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    if state:
        save_stream_state(state)
    return state

def save_stream_state(state):
    con = stream_db_connection()
    try:
        with con.cursor() as cur:
            cur.execute("INSERT INTO stream_state (id, state) ""VALUES (1, %s::jsonb) ""ON CONFLICT (id) DO UPDATE ""SET state = stream_state.state || EXCLUDED.state",(json.dumps(state, ensure_ascii=False),))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()

def absolute(value):
    return value if "://" in value else CDN + value

def asset_url(key, default):
    return absolute(STREAM.get(key, default))

BG_VIDEO_URL = asset_url("bg_video", "bg.mp4")
MUSIC_LIST_URL = asset_url("music_list", "music_list.json")
FONT_URL = asset_url("font", "shift.ttf")
LOGO_URL = asset_url("logo", "logo.s.png")
FRAME_URL = asset_url("frame", "frame.png")
IP_INFO_URL = SERVICES.get("ip_info", "https://ipv4-check-perf.radar.cloudflare.com/")
WEATHER_URL = SERVICES.get("weather", "https://api.open-meteo.com/v1/forecast")
RTMP_URL = SERVICES.get("rtmp", "rtmp://a.rtmp.youtube.com/live2/")
SITE_URL = SERVICES.get("site_url", "http://localhost:3000")
TTS_URL = SERVICES.get("tts", "https://ttsai.coonlink.com")
YOUTUBE_API = SERVICES.get("youtube_api", "https://www.googleapis.com/youtube/v3")
YOUTUBE_OAUTH = SERVICES.get("youtube_oauth", "https://oauth2.googleapis.com/token")
STREAM_CHANNELS = CONFIG.get("channels") or [{"name": "youtube", "env": "YOUTUBE_STREAM_KEY"}]

def channel_urls(numbers, override_key=""):
    destinations = []
    for number in numbers:
        if not 1 <= number <= len(STREAM_CHANNELS):
            raise ValueError(f"unknown channel {number}: only {len(STREAM_CHANNELS)} configured")
        channel = STREAM_CHANNELS[number - 1]
        key_env = channel.get("env", "")
        key = override_key if number == 1 and override_key else os.environ.get(key_env, "")
        if not key:
            raise ValueError(f"channel {number} ({channel.get('name', '?')}) has no stream key: set {key_env}")
        rtmp = (channel.get("rtmp") or RTMP_URL).rstrip("/")
        destinations.append((channel.get("name", str(number)), f"{rtmp}/{key}"))
    return destinations
DONATION_URL = asset_url("donation_video", "letter-sent-to-santa-donation.webm")
ALERT_SOUND_URL = asset_url("alert_sound", "sound_of_a_piece_of.wav")

def fetch_json(url, timeout=15):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))

def download(url, path, timeout=60):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    partial = path + ".part"
    request = urllib.request.Request(url, headers={"User-Agent": "youtube-stream/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response, open(partial, "wb") as target:
        shutil.copyfileobj(response, target, CHUNK * 4)
    os.replace(partial, path)
    return path

def probe_size(path):
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
        width, height = result.stdout.strip().split(",")
        return int(width), int(height)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1280, 720

def probe_duration(path):
    try:
        result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True, timeout=30)
        return float(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0

def parse_music_list(data):
    if isinstance(data, dict):
        data = data.get("tracks") or data.get("files") or data.get("music") or []
    files = []
    for item in data if isinstance(data, list) else []:
        name = item.get("file") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip() and name.strip() not in files:
            files.append(name.strip())
    return files

class MusicLibrary:
    def __init__(self, cache_dir, refresh=30, shuffle=False, cdn=CDN,list_url=MUSIC_LIST_URL, state=None):
        self.cache_dir = cache_dir
        self.refresh = refresh
        self.shuffle = shuffle
        self.cdn = cdn
        self.list_url = list_url
        self.cond = threading.Condition()
        self.files = []
        state = state or {}
        saved_queue = state.get("queue")
        self.queue = (
            [name for name in saved_queue if isinstance(name, str)]
            if isinstance(saved_queue, list) else []
        )
        saved_files = state.get("files")
        self.known_files = set(saved_files) if isinstance(saved_files, list) else set()
        current_track = state.get("current_track")
        self.resume_track = current_track if isinstance(current_track, str) else ""
        self.list_loaded = False
        try:
            self.resume_position = max(0.0, float(state.get("track_position") or 0))
        except (TypeError, ValueError):
            self.resume_position = 0.0
        self.downloads = queue.Queue()
        self.queued = set()
        self.failed = set()
        self.stop = threading.Event()

    def path(self, name):
        return os.path.join(self.cache_dir, name)

    def is_ready(self, name):
        return os.path.exists(self.path(name)) and os.path.getsize(self.path(name)) > 0

    def refresh_once(self):
        try:
            files = parse_music_list(fetch_json(self.list_url))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"music_list.json: {exc}")
            return
        with self.cond:
            added = [name for name in files if name not in self.files]
            new_tracks = [name for name in files if name not in self.known_files]
            self.files = files
            self.list_loaded = True
            self.known_files = set(files)
            self.queue = [
                name for name in self.queue
                if name in files and name != self.resume_track
            ]
            if self.resume_track and self.resume_track not in files:
                self.resume_track = ""
                self.resume_position = 0.0
            for name in added:
                if name not in self.queued:
                    self.queued.add(name)
                    self.downloads.put(name)
            for name in new_tracks:
                if name != self.resume_track and name not in self.queue:
                    self.queue.append(name)
            self.cond.notify_all()
        if added:
            log(f"new tracks: {', '.join(added)}")

    def watch(self):
        while not self.stop.is_set():
            self.refresh_once()
            self.stop.wait(self.refresh)

    def download_loop(self):
        while not self.stop.is_set():
            try:
                name = self.downloads.get(timeout=1)
            except queue.Empty:
                continue
            for attempt in range(1, 6):
                try:
                    download(self.cdn + name, self.path(name))
                    with self.cond:
                        self.failed.discard(name)
                        self.cond.notify_all()
                    log(f"downloaded {name}")
                    break
                except (urllib.error.URLError, OSError) as exc:
                    log(f"download {name} failed ({attempt}/5): {exc}")
                    self.stop.wait(2)
            else:
                with self.cond:
                    self.failed.add(name)
                    self.cond.notify_all()
                log(f"giving up on {name}")

    def next_track(self):
        with self.cond:
            while not self.stop.is_set():
                if self.resume_track:
                    if not self.list_loaded:
                        return None
                    if self.resume_track not in self.files:
                        self.resume_track = ""
                        self.resume_position = 0.0
                    elif not self.is_ready(self.resume_track):
                        return None
                    else:
                        name = self.resume_track
                        position = self.resume_position
                        self.resume_track = ""
                        self.resume_position = 0.0
                        return self.path(name), position
                if not self.queue:
                    if not self.files:
                        return None
                    order = list(self.files)
                    if self.shuffle:
                        random.shuffle(order)
                    self.queue = order
                ready = [name for name in self.queue if self.is_ready(name)]
                if not ready:
                    return None
                name = ready[0]
                self.queue.remove(name)
                return self.path(name), 0.0
        return None

    def pending_queue(self):
        with self.cond:
            return list(self.queue)

    def known_tracks(self):
        with self.cond:
            return list(self.known_files)

class AudioMix:
    def __init__(self, chime_path, duck=.3, ramp=9600):
        self.chime = self.decode(chime_path)
        self.duck = duck
        self.ramp = max(1, ramp)
        self.lock = threading.Lock()
        self.clips = []

    @staticmethod
    def decode(path):
        if not path:
            return None
        try:
            result = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-"],capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"audio: {exc}")
            return None
        if result.returncode != 0:
            log(f"audio: could not decode {path}")
            return None
        samples = array("h")
        samples.frombytes(result.stdout)
        if sys.byteorder == "big":
            samples.byteswap()
        return samples

    def trigger(self):
        if self.chime:
            with self.lock:
                self.clips.append([self.chime, 0, False])

    def trigger_voice(self, path):
        samples = self.decode(path)
        try:
            os.remove(path)
        except OSError:
            pass
        if samples:
            with self.lock:
                self.clips.append([samples, 0, True])

    def mix(self, chunk):
        with self.lock:
            if not self.clips:
                return chunk
            clips = self.clips
            self.clips = []
        length = len(chunk)
        voice = next((clip for clip in clips if clip[2]), None)
        if voice:
            samples, offset = voice[0], voice[1]
            total = len(samples)
            for index in range(length):
                position = offset + index
                level = min(1, position / self.ramp, max(0, total - position) / self.ramp)
                chunk[index] = round(chunk[index] * (1 - (1 - self.duck) * level))
        keep = []
        for samples, offset, is_voice in clips:
            for index, value in enumerate(samples[offset:offset + length]):
                mixed = chunk[index] + value
                chunk[index] = 32767 if mixed > 32767 else (-32768 if mixed < -32768 else mixed)
            if offset + length < len(samples):
                keep.append([samples, offset + length, is_voice])
        with self.lock:
            self.clips.extend(keep)
        return chunk

class TextToSpeech:
    def __init__(self, base_url, directory, timeout=15):
        self.base_url = base_url.rstrip("/")
        self.directory = directory
        self.timeout = timeout

    def synthesize(self, text):
        text = (text or "").strip()
        if not text:
            return None
        try:
            request = urllib.request.Request(self.base_url + "/tts",data=json.dumps({"text": text}).encode("utf-8"),headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=15) as response:
                job = json.loads(response.read().decode("utf-8")).get("job_id")
            if not job:
                return None
            deadline = time.time() + self.timeout
            while time.time() < deadline:
                time.sleep(1)
                with urllib.request.urlopen(f"{self.base_url}/jobs/{job}", timeout=15) as response:
                    data = response.read()
                if data[:4] == b"RIFF":
                    os.makedirs(self.directory, exist_ok=True)
                    path = os.path.join(self.directory, f"{job}.wav")
                    with open(path, "wb") as handle:
                        handle.write(data)
                    return path
                if json.loads(data.decode("utf-8")).get("status") not in ("queued", "processing"):
                    log("tts: job failed")
                    return None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"tts: {exc}")
            return None
        log("tts: timed out, alert goes without voice")
        return None

class Overlay:
    def __init__(self, directory, font_path, logo_path, frame_path, donation_path=None, alert_seconds=6, sound=None, width=1920, height=1080, lat=None, lon=None, city="", video_url="", day_one=None, timezone=None, started_at=None):
        self.font_path = font_path
        self.logo_path = logo_path
        self.frame_path = frame_path
        self.donation_path = donation_path
        self.alert_seconds = alert_seconds
        self.sound = sound
        self.on_alert = None
        self.alert_lock = threading.Lock()
        self.alerts = deque()
        self.active_alert = None
        self.width = width
        self.height = height
        self.scale = height / self.BASE_HEIGHT
        self.FPS = self.ALERT_FPS = max(1, int(STREAM.get("output_fps", STREAM.get("fps", 12))))
        self.tz = timezone
        self.lat = lat
        self.lon = lon
        self.city = city
        self.video_url = video_url
        self.day_one = day_one
        self.started_at = started_at
        os.makedirs(directory, exist_ok=True)
        self.dir = directory
        self.fifo = os.path.join(directory, "overlay.pipe")
        self.lock = threading.Lock()
        self.texts = {name: "" for name in self.ORDER if name != "subs" or video_url}
        self.stopping = threading.Event()
        self.fonts = {}
        self.frame_cache = {}
        self.insets = {}
        self._frame_source = None
        self._logo = None
        self._alert_layer = None
        self._alert_layer_id = None
        self._plain = None
        try:
            os.remove(self.fifo)
        except FileNotFoundError:
            pass
        os.mkfifo(self.fifo)
        self.donation_size = (self.scaled(640), max(2, round(self.scaled(640) * 9 / 16)))
        self.donation_frames = self.load_donation_frames()
        self._base = None
        self._base_key = None

    def write(self, name, text):
        with self.lock:
            self.texts[name] = text

    def load_donation_frames(self):
        if not self.donation_path:
            return []
        width, height = self.donation_size
        command = ["ffmpeg", "-v", "error", "-c:v", "libvpx-vp9", "-i", self.donation_path, "-vf", f"fps={self.ALERT_FPS},scale={width}:{height}", "-f", "rawvideo", "-pix_fmt", "rgba", "-"]
        try:
            result = subprocess.run(command, capture_output=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"donation video: {exc}")
            return []
        if result.returncode != 0:
            log(f"donation video: {result.stderr.decode('utf-8', 'replace').strip()[:200]}")
            return []
        size = width * height * 4
        return [result.stdout[i:i + size] for i in range(0, len(result.stdout) - size + 1, size)]

    BASE_HEIGHT = 1080
    PAD = 12
    FPS = 12
    ALERT_FPS = 12
    ORDER = ("uptime", "clock", "date", "subs", "weather")

    def scaled(self, value):
        return max(1, round(value * self.scale))

    def font(self, name):
        from PIL import ImageFont
        size = self.scaled(44 if name == "clock" else 26)
        if size not in self.fonts:
            self.fonts[size] = ImageFont.truetype(self.font_path, size)
        return self.fonts[size]

    def ornament_inset(self, height):
        if height not in self.insets:
            from PIL import Image
            source = self.frame_source()
            x0, x1 = self.CUTS["left"]
            scale = height / source.height
            piece = source.crop((x0, 0, x1, source.height)).resize((max(1, round((x1 - x0) * scale)), height), Image.LANCZOS)
            alpha = piece.getchannel("A")
            inset = 0
            for y in range(round(height * .35), round(height * .65)):
                for x in range(piece.width - 1, -1, -1):
                    if alpha.getpixel((x, y)) > 30:
                        inset = max(inset, x + 1)
                        break
            self.insets[height] = inset
        return self.insets[height]

    CUTS = {"left": (0, 722), "center": (724, 1446), "right": (1449, 2171), "strip": (1449, 1670)}

    def compose_frame(self, source, width, height, Image):
        scale = height / source.height

        def piece(name):
            x0, x1 = self.CUTS[name]
            image = source.crop((x0, 0, x1, source.height))
            return image.resize((max(1, round(image.width * scale)), height), Image.LANCZOS)

        left, center, right, strip = piece("left"), piece("center"), piece("right"), piece("strip")
        composed = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        composed.alpha_composite(left, (0, 0))
        composed.alpha_composite(right, (max(0, width - right.width), 0))
        center_x = (width - center.width) // 2
        if center.width <= width - left.width - right.width:
            composed.alpha_composite(center, (center_x, 0))
            gaps = [(left.width, center_x), (center_x + center.width, width - right.width)]
        else:
            gaps = [(left.width, width - right.width)]
        for x0, x1 in gaps:
            if x1 > x0:
                composed.alpha_composite(strip.resize((x1 - x0, height), Image.LANCZOS), (x0, 0))
        return composed

    def frame_source(self):
        if self._frame_source is None:
            from PIL import Image
            self._frame_source = Image.open(self.frame_path).convert("RGBA")
        return self._frame_source

    def composed_frame(self, name, width, height):
        cached = self.frame_cache.get(name)
        if cached and cached[0] == (width, height):
            return cached[1]
        from PIL import Image
        image = self.compose_frame(self.frame_source(), width, height, Image)
        self.frame_cache[name] = ((width, height), image)
        return image

    def logo_image(self):
        if self._logo is None:
            from PIL import Image
            try:
                logo = Image.open(self.logo_path).convert("RGBA")
                height = self.scaled(135)
                self._logo = logo.resize((max(1, round(logo.width * height / logo.height)), height), Image.LANCZOS)
            except OSError as exc:
                log(f"logo: {exc}")
                self._logo = False
        return self._logo or None

    def add_alert(self, item):
        with self.alert_lock:
            if self.active_alert and self.active_alert[0].get("id") == item.get("id"):
                return
            if any(alert.get("id") == item.get("id") for alert in self.alerts):
                return
            self.alerts.append(item)

    def current_alert(self):
        with self.alert_lock:
            now = time.time()
            if self.active_alert and now - self.active_alert[1] >= self.active_alert[2]:
                self.active_alert = None
            if self.active_alert is None and self.alerts:
                item = self.alerts.popleft()
                duration = max(self.alert_seconds, float(item.get("voice_seconds") or 0) + 1)
                self.active_alert = (item, now, duration)
                if self.sound:
                    self.sound.trigger()
                    if item.get("voice_file"):
                        self.sound.trigger_voice(item["voice_file"])
                if self.on_alert:
                    self.on_alert(item)
            return self.active_alert

    @staticmethod
    def wrap(draw, text, font, max_width, max_lines):
        words = text.split()
        lines = []
        while words and len(lines) < max_lines:
            line = words.pop(0)
            while words and draw.textlength(line + " " + words[0], font=font) <= max_width:
                line += " " + words.pop(0)
            lines.append(line)
        if words and lines:
            line = lines[-1]
            while line and draw.textlength(line + "...", font=font) > max_width:
                line = line[:-1]
            lines[-1] = line.rstrip() + "..."
        return lines

    def alert_layer(self, item):
        if self._alert_layer_id != item.get("id"):
            from PIL import Image, ImageDraw, ImageFont
            layer = Image.new("RGBA", (self.width, self.scaled(122)), (0, 0, 0, 0))
            draw = ImageDraw.Draw(layer)
            stroke = dict(stroke_width=max(1, self.scaled(2)), stroke_fill=(0, 0, 0, 170))
            draw.text((self.width / 2, 0), str(item.get("name", "")), font=ImageFont.truetype(self.font_path, self.scaled(38)), anchor="mt", fill=(255, 255, 255, 240), **stroke)
            wish_font = ImageFont.truetype(self.font_path, self.scaled(24))
            y = self.scaled(52)
            for line in self.wrap(draw, str(item.get("wish", "")), wish_font, self.scaled(900), 2):
                draw.text((self.width / 2, y), line, font=wish_font, anchor="mt", fill=(255, 255, 255, 215), **stroke)
                y += self.scaled(30)
            self._alert_layer, self._alert_layer_id = layer, item.get("id")
        return self._alert_layer

    def draw_alert(self, image, item, elapsed, duration):
        from PIL import Image
        text, gap = self.alert_layer(item), self.scaled(16)
        frame_w, frame_h = self.donation_size
        has_video = bool(self.donation_frames)
        top = (self.height - (text.height + (frame_h + gap if has_video else 0))) // 2
        if has_video:
            image.alpha_composite(Image.frombytes("RGBA", (frame_w, frame_h), self.donation_frames[min(int(elapsed * self.ALERT_FPS), len(self.donation_frames) - 1)]), ((self.width - frame_w) // 2, top))
            top += frame_h + gap
        fade = max(0, min(1, (elapsed - .2) / .4, (duration - .1 - elapsed) / .7))
        if fade <= 0:
            return
        if fade < 1:
            text = text.copy()
            text.putalpha(text.getchannel("A").point([round(v * fade) for v in range(256)]))
        image.alpha_composite(text, (0, top))

    def placements(self, draw):
        margin = self.scaled(18)
        main_h = self.scaled(90)
        clock_h = self.scaled(120)
        gap = self.scaled(8)
        with self.lock:
            texts = dict(self.texts)
        items = []
        for name in self.ORDER:
            text = texts.get(name, "")
            if not text:
                continue
            font = self.font(name)
            box = draw.textbbox((0, 0), text, font=font)
            frame_h = clock_h if name == "clock" else main_h
            pad = self.ornament_inset(frame_h) + self.scaled(self.PAD)
            frame_w = box[2] - box[0] + 2 * pad
            if name == "uptime":
                x, y = margin, margin
            elif name == "clock":
                x, y = self.width - margin - frame_w, margin
            elif name == "date":
                x, y = margin, self.height - margin - frame_h
            elif name == "weather":
                x, y = self.width - margin - frame_w, self.height - margin - frame_h
            else:
                x, y = self.width - margin - frame_w, self.height - margin - 2 * frame_h - gap
            items.append((name, text, font, box, x, y, frame_w, frame_h))
        return items

    def base_image(self):
        with self.lock:
            key = tuple((name, self.texts.get(name, "")) for name in self.ORDER)
        if key != self._base_key:
            self._base_key = key
            self._base = self.render_base()
        return self._base

    def render_base(self):
        from PIL import Image, ImageDraw
        image = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        items = self.placements(draw)
        for name, text, font, box, x, y, frame_w, frame_h in items:
            image.alpha_composite(self.composed_frame(name, frame_w, frame_h), (x, y))
        for name, text, font, box, x, y, frame_w, frame_h in items:
            text_w, text_h = box[2] - box[0], box[3] - box[1]
            draw.text((x + (frame_w - text_w) / 2 - box[0], y + (frame_h - text_h) / 2 - box[1]), text, font=font, fill=(255, 255, 255, 217))
        logo = self.logo_image()
        if logo:
            image.alpha_composite(logo, ((self.width - logo.width) // 2, self.scaled(28)))
        return image

    def render(self):
        base = self.base_image()
        alert = self.current_alert()
        if not alert:
            if self._plain is None or self._plain[0] is not base:
                self._plain = (base, base.tobytes())
            return self._plain[1]
        image = base.copy()
        self.draw_alert(image, alert[0], time.time() - alert[1], alert[2])
        return image.tobytes()

    def start_writer(self):
        threading.Thread(target=self.write_loop, daemon=True).start()

    def write_loop(self):
        blank = bytes(self.width * self.height * 4)
        while not self.stopping.is_set():
            try:
                with open(self.fifo, "wb", buffering=0) as pipe:
                    while not self.stopping.is_set():
                        started = time.time()
                        try:
                            payload = self.render()
                        except Exception as exc:
                            log(f"overlay: {exc}")
                            payload = blank
                        view = memoryview(payload)
                        while view:
                            written = pipe.write(view)
                            if not written:
                                raise BrokenPipeError
                            view = view[written:]
                        interval = 1 / self.FPS
                        time.sleep(max(0.02, interval - (time.time() - started)))
            except OSError as exc:
                log(f"overlay pipe: {exc}")
                self.stopping.wait(1)

    def filter_complex(self):
        return "[0:v][2:v]overlay=0:0:format=auto[vout]"

    def start(self):
        threading.Thread(target=self.clock_loop, daemon=True).start()
        threading.Thread(target=self.weather_loop, daemon=True).start()
        if self.video_url:
            threading.Thread(target=self.subscribers_loop, daemon=True).start()

    def clock_loop(self):
        started = self.started_at or datetime.now(self.tz)
        while True:
            now = datetime.now(self.tz)
            seconds = int((now - started).total_seconds())
            hours, rest = divmod(seconds, 3600)
            minutes, secs = divmod(rest, 60)
            day = (now.date() - (self.day_one or started.date())).days + 1
            self.write("clock", now.strftime("%H.%M.%S"))
            self.write("uptime", f"LIVE {hours}h {minutes:02d}m {secs:02d}s | started {started.strftime('%H.%M')}")
            self.write("date", f"{now.strftime('%A, %d %B %Y')} | day {day}")
            time.sleep(1)

    def weather_loop(self):
        lat, lon, city = self.lat, self.lon, self.city
        while True:
            try:
                if lat is None or lon is None:
                    info = fetch_json(IP_INFO_URL)
                    lat = lat if lat is not None else float(info["latitude"])
                    lon = lon if lon is not None else float(info["longitude"])
                    city = city or str(info.get("city") or "")
                query = urlencode({"latitude": lat, "longitude": lon, "current": "temperature_2m,wind_speed_10m,precipitation,weather_code", "timezone": "auto"})
                current = fetch_json(WEATHER_URL + "?" + query).get("current") or {}
                temperature = current.get("temperature_2m")
                if temperature is not None:
                    description = WEATHER_CODES.get(current.get("weather_code"), "Weather")
                    parts = [f"{city + ' | ' if city else ''}{round(temperature)}°C"]
                    wind = current.get("wind_speed_10m")
                    if wind is not None:
                        parts.append(f"{round(wind)} km/h")
                    parts.append(description)
                    rain = current.get("precipitation")
                    if rain:
                        parts.append(f"{rain:g} mm")
                    self.write("weather", " | ".join(parts))
            except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
                log(f"weather: {exc}")
            time.sleep(600)

    def subscribers_loop(self):
        while True:
            try:
                result = subprocess.run(["yt-dlp", "--dump-single-json", "--no-warnings", "--skip-download", self.video_url],capture_output=True, text=True, timeout=120)
                if result.returncode == 0:
                    count = json.loads(result.stdout).get("channel_follower_count")
                    if isinstance(count, int):
                        self.write("subs", f"Subscribers {count:,}".replace(",", " "))
                else:
                    log("subscribers: yt-dlp could not read the channel")
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                log(f"subscribers: {exc}")
            time.sleep(600)

class Donations:
    def __init__(self, url, cursor_path, overlay, poll=5, on_item=None):
        self.url = url
        self.cursor_path = cursor_path
        self.overlay = overlay
        self.poll = poll
        self.on_item = on_item or overlay.add_alert
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.cursor = self.load_cursor()
        self.shown = self.cursor

    def load_cursor(self):
        try:
            with open(self.cursor_path, encoding="utf-8") as handle:
                return int(handle.read().strip() or 0)
        except (OSError, ValueError):
            return None

    def mark_shown(self, item_id):
        with self.lock:
            if self.shown is not None and item_id <= self.shown:
                return
            self.shown = item_id
            try:
                os.makedirs(os.path.dirname(self.cursor_path), exist_ok=True)
                tmp = self.cursor_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as handle:
                    handle.write(str(self.shown))
                os.replace(tmp, self.cursor_path)
            except OSError as exc:
                log(f"donations cursor: {exc}")

    def run(self):
        last_error = None
        while not self.stop.is_set():
            try:
                query = "" if self.cursor is None else f"?after={self.cursor}"
                data = fetch_json(self.url + query)
                last_error = None
                if self.cursor is None:
                    self.cursor = int(data.get("last") or 0)
                    self.mark_shown(self.cursor)
                else:
                    for item in data.get("items") or []:
                        if int(item.get("id") or 0) > self.cursor:
                            self.on_item(item)
                            self.cursor = int(item["id"])
            except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
                if str(exc) != last_error:
                    log(f"donations: {exc}")
                    last_error = str(exc)
            self.stop.wait(self.poll)

class Broadcast:
    def __init__(self, directory, dry_run=False):
        self.directory = directory
        self.dry_run = dry_run
        self.state_path = os.path.join(directory, "broadcast.json")
        self.client_id = os.environ.get("YOUTUBE_CLIENT_ID", "")
        self.client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "")
        self.refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "")

    def load_state(self):
        return load_stream_state(self.directory)

    def save_state(self, state):
        save_stream_state(state)
        os.makedirs(self.directory, exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)

    def access_token(self):
        if not (self.client_id and self.client_secret and self.refresh_token):
            raise RuntimeError("YouTube is not configured: set YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and YOUTUBE_REFRESH_TOKEN.")
        body = urlencode({"client_id": self.client_id, "client_secret": self.client_secret, "refresh_token": self.refresh_token, "grant_type": "refresh_token"}).encode("utf-8")
        with urllib.request.urlopen(YOUTUBE_OAUTH, data=body, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))["access_token"]

    def api(self, method, path, payload=None):
        url = YOUTUBE_API + path
        if self.dry_run:
            log(f"DRY {method} {url}" + (f" {json.dumps(payload, ensure_ascii=False)}" if payload else ""))
            return {}
        request = urllib.request.Request(url,data=json.dumps(payload).encode("utf-8") if payload is not None else None,method=method,headers={"Authorization": f"Bearer {self.access_token()}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8") or "{}")

    def start(self, title):
        state = self.load_state()
        if state.get("broadcast") or state.get("stream"):
            if not (state.get("broadcast") and state.get("stream")):
                raise RuntimeError("Saved YouTube broadcast state is incomplete; refusing to create another.")
            try:
                existing = self.api("GET",f"/liveBroadcasts?part=id,snippet,status,contentDetails&id={state['broadcast']}")
                items = (existing or {}).get("items") or []
                if not items:
                    raise RuntimeError("Saved YouTube broadcast was not found; refusing to create another.")
                broadcast = items[0]
                lifecycle = (broadcast.get("status") or {}).get("lifeCycleStatus", "")
                if lifecycle in ("created", "ready", "testing", "live"):
                    bound = (broadcast.get("contentDetails") or {}).get("boundStreamId")
                    if bound != state["stream"]:
                        self.api("POST",f"/liveBroadcasts/bind?part=id,contentDetails&id={state['broadcast']}&streamId={state['stream']}")
                    if lifecycle in ("created", "ready"):
                        self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=testing&id={state['broadcast']}")
                        self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=live&id={state['broadcast']}")
                    elif lifecycle == "testing":
                        self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=live&id={state['broadcast']}")
                    return state
                if lifecycle not in ("complete", "revoked"): raise RuntimeError(f"Saved YouTube broadcast cannot be resumed (status: {lifecycle or 'unknown'}).")
                log(f"saved broadcast is {lifecycle}, creating a new one")
            except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
                raise RuntimeError(f"Could not verify saved YouTube broadcast; refusing to create another: {exc}") from exc

        now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        broadcast = self.api("POST", "/liveBroadcasts?part=snippet,status,contentDetails", {"snippet": {"title": title, "scheduledStartTime": now},"status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False}})
        streams = (self.api("GET", "/liveStreams?part=id,cdn&mine=true") or {}).get("items") or []
        stream = streams[0] if streams else self.api("POST", "/liveStreams?part=snippet,cdn,contentDetails,status", {"snippet": {"title": title},"cdn": {"frameRate": "variable", "ingestionType": "rtmp", "resolution": "variable"},"contentDetails": {"isReusable": True}})
        broadcast_id = broadcast.get("id") or ("<broadcast>" if self.dry_run else "")
        stream_id = stream.get("id") or ("<stream>" if self.dry_run else "")
        key = (stream.get("cdn") or {}).get("ingestionInfo", {}).get("streamName", state.get("key", ""))
        new_state = {"broadcast": broadcast_id,"stream": stream_id,"key": key,"created_at": now}
        if not self.dry_run:
            self.save_state(new_state)
        if broadcast_id:
            self.api("POST", f"/liveBroadcasts/bind?part=id,contentDetails&id={broadcast_id}&streamId={stream_id}")
            self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=testing&id={broadcast_id}")
            self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=live&id={broadcast_id}")
        return new_state

    def end(self):
        state = self.load_state()
        if not state.get("broadcast"):
            raise RuntimeError("No broadcast to end: run --broadcast-start first.")
        result = self.api("POST", f"/liveBroadcasts/transition?part=status&broadcastStatus=complete&id={state['broadcast']}")
        if not self.dry_run:
            state["last_completed_broadcast"] = state["broadcast"]
            state.update({"broadcast": "", "stream": ""})
            state.update({"current_track": "", "track_position": 0.0, "queue": []})
            self.save_state(state)
        return state

def encoder_args(live, record, destinations=None):
    if live:
        fps = max(1, int(STREAM.get("output_fps", STREAM.get("fps", 12))))
        bitrate = str(STREAM.get("bitrate", "2500k"))
        options = ["-c:v", "libx264","-preset", str(STREAM.get("preset", "ultrafast")),"-tune", "zerolatency","-pix_fmt", "yuv420p","-b:v", bitrate,"-maxrate", bitrate,"-bufsize", str(STREAM.get("bufsize", "4400k")),"-g", str(fps * 2), "-keyint_min", str(fps * 2),"-sc_threshold", "0","-threads", str(STREAM.get("threads", 0)),"-c:a", "aac", "-b:a", str(STREAM.get("audio_bitrate", "128k")),"-max_muxing_queue_size", "1024"]
        if destinations and len(destinations) > 1:
            return options + ["-f", "tee", "|".join(f"[f=flv:onfail=ignore]{url}" for _, url in destinations)]
        return options + ["-flvflags", "no_duration_filesize", "-f", "flv", destinations[0][1] if destinations else RTMP_URL]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", record]

def main():
    parser = argparse.ArgumentParser(description="Background video with music, recorded locally or streamed to YouTube.")
    parser.add_argument("--duration", type=float, default=0, help="seconds to run; 0 = until Ctrl+C")
    parser.add_argument("--record", default="stream-test.mp4", help="output file in test mode")
    parser.add_argument("--refresh", type=float, default=30, help="how often to re-read music_list.json")
    parser.add_argument("--shuffle", action="store_true", help="shuffle the playlist")
    parser.add_argument("--fast", action="store_true", help="encode the test recording as fast as possible instead of real time")
    parser.add_argument("--cache", default=CACHE_DIR, help="where to keep downloaded video and music")
    parser.add_argument("--live", action="store_true", help="stream to YouTube (needs a stream key)")
    parser.add_argument("--key", default=os.environ.get("YOUTUBE_STREAM_KEY", ""), help="YouTube stream key (or YOUTUBE_STREAM_KEY)")
    parser.add_argument("--cdn", default=CDN, help="base URL for music files")
    parser.add_argument("--music-list", default=MUSIC_LIST_URL, help="URL of the track list")
    parser.add_argument("--no-overlay", action="store_true", help="do not draw the info overlay")
    parser.add_argument("--lat", type=float, default=59.4222, help="weather latitude")
    parser.add_argument("--lon", type=float, default=24.6459, help="weather longitude")
    parser.add_argument("--city", default="Tallinn", help="place name shown next to the weather")
    parser.add_argument("--timezone", default="Europe/Tallinn", help="timezone for the clock overlay")
    parser.add_argument("--day-one", default="", help="YYYY-MM-DD to count overlay days from")
    parser.add_argument("--youtube-video", default="", help="YouTube video URL for the subscriber count (contacts YouTube)")
    parser.add_argument("--donations-url", default=SITE_URL.rstrip("/") + "/api/donations", help="site API that returns new letters")
    parser.add_argument("--alert-seconds", type=float, default=6, help="how long a donation alert stays on screen")
    parser.add_argument("--no-alerts", action="store_true", help="do not show donation alerts")
    parser.add_argument("--test-alert", action="store_true", help="show a fake donation alert after 2 seconds (preview)")
    parser.add_argument("--broadcast-start", action="store_true", help="create a broadcast scheduled for now and go live")
    parser.add_argument("--broadcast-end", action="store_true", help="end the current broadcast")
    parser.add_argument("--title", default="Leave me alone", help="broadcast title")
    parser.add_argument("--dry-run", action="store_true", help="print the YouTube API requests without sending them")
    parser.add_argument("--tts-timeout", type=float, default=15, help="how long to wait for the spoken letter before showing the alert without it")
    parser.add_argument("--channels", default="1", help="which channels to stream to, e.g. '1 2 3'")
    args = parser.parse_args()

    destinations = []
    if args.live:
        try:
            numbers = [int(part) for part in args.channels.replace(",", " ").split()]
            destinations = channel_urls(numbers, args.key)
        except ValueError as exc:
            parser.error(str(exc))
    elif args.key:
        log("stream key ignored: --live not given")

    day_one = None
    if args.day_one:
        try:
            day_one = datetime.strptime(args.day_one, "%Y-%m-%d").date()
        except ValueError:
            parser.error("--day-one must be YYYY-MM-DD")

    try:
        tz = ZoneInfo(args.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        parser.error(f"unknown timezone: {args.timezone}")

    cache_dir = os.path.abspath(args.cache)
    os.makedirs(cache_dir, exist_ok=True)
    if args.broadcast_start or args.broadcast_end:
        broadcast = Broadcast(cache_dir, dry_run=args.dry_run)
        try:
            state = broadcast.start(args.title) if args.broadcast_start else broadcast.end()
        except (RuntimeError, urllib.error.URLError, OSError, ValueError) as exc:
            log(f"broadcast: {exc}")
            sys.exit(1)
        if state.get("key"):
            log(f"stream key: {state['key']}")
        log("broadcast started" if args.broadcast_start else "broadcast ended")
        return
    log("preparing background video")
    stream_state = load_stream_state(cache_dir) if args.live else {}
    bg_path = download(BG_VIDEO_URL, os.path.join(cache_dir, "bg.mp4"))
    library = MusicLibrary(cache_dir, refresh=args.refresh, shuffle=args.shuffle, cdn=args.cdn, list_url=args.music_list, state=stream_state)
    for target in (library.watch, library.download_loop):
        threading.Thread(target=target, daemon=True).start()

    overlay = None
    logo_path = None
    frame_path = None
    sound = None
    tts = None
    voice_queue = queue.Queue()
    if not args.no_overlay:
        try:
            font_path = download(FONT_URL, os.path.join(cache_dir, "shift.ttf"))
            logo_path = download(LOGO_URL, os.path.join(cache_dir, "logo.s.png"))
            frame_path = download(FRAME_URL, os.path.join(cache_dir, "frame.png"))
            donation_path = download(DONATION_URL, os.path.join(cache_dir, "donation.webm"))
            try:
                sound = AudioMix(download(ALERT_SOUND_URL, os.path.join(cache_dir, "alert.wav")))
            except (urllib.error.URLError, OSError) as exc:
                sound = AudioMix(None)
                log(f"alert sound: {exc}")
            tts = TextToSpeech(TTS_URL, os.path.join(cache_dir, "tts"), timeout=args.tts_timeout)
            width, height = probe_size(bg_path)
            started_at = None
            created_at = stream_state.get("created_at")
            if isinstance(created_at, str):
                try:
                    started_at = datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(tz)
                except ValueError:
                    pass
            overlay = Overlay(os.path.join(cache_dir, "overlay"), font_path, logo_path, frame_path, donation_path=donation_path, alert_seconds=args.alert_seconds, sound=sound, width=width, height=height, lat=args.lat, lon=args.lon, city=args.city, video_url=args.youtube_video, day_one=day_one, timezone=tz, started_at=started_at)
            overlay.start()
        except (urllib.error.URLError, OSError) as exc:
            overlay = None
            log(f"overlay disabled: {exc}")

    if args.live:
        log(f"streaming to: {', '.join(name for name, _ in destinations)}")
        for remaining in range(5, 0, -1):
            log(f"LIVE in {remaining}s - Ctrl+C to cancel")
            time.sleep(1)

    command = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y"]
    if args.live or not args.fast:
        command += ["-re"]
        if not args.live:
            log("recording in real time (use --fast to encode faster)")
    command += ["-thread_queue_size", str(STREAM.get("input_queue", 512)), "-stream_loop", "-1", "-i", bg_path, "-thread_queue_size", str(STREAM.get("input_queue", 512))]
    if args.live:
        command += ["-re"]
    command += ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-i", "pipe:0"]
    if overlay:
        command += ["-thread_queue_size", str(STREAM.get("input_queue", 512)), "-analyzeduration", "0", "-fpsprobesize", "0", "-f", "rawvideo", "-pixel_format", "rgba", "-video_size", f"{width}x{height}", "-framerate", str(overlay.FPS), "-i", overlay.fifo]
    if args.duration > 0:
        command += ["-t", str(args.duration)]
    if overlay:
        command += ["-filter_complex", overlay.filter_complex(), "-map", "[vout]", "-map", "1:a:0"]
    else:
        command += ["-map", "0:v:0", "-map", "1:a:0"]
    if args.live:
        command += ["-r", str(max(1, int(STREAM.get("output_fps", STREAM.get("fps", 12))))), "-fps_mode", "cfr"]
    command += encoder_args(args.live, args.record, destinations)
    line = " ".join(command)
    for _, url in destinations:
        line = line.replace(url, "<destination>")
    log(line)
    
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def pump_stderr():
        for line in process.stderr:
            text = line.decode("utf-8", "replace").rstrip()
            if "Resumed reading at pts" in text:
                continue
            print(text, file=sys.stderr, flush=True)
    threading.Thread(target=pump_stderr, daemon=True).start()
    if overlay:
        overlay.start_writer()

    def voice_worker():
        while True:
            item = voice_queue.get()
            if item is None:
                return
            if item.get("voice") and tts:
                voice = tts.synthesize(str(item.get("wish", "")).replace("[link]", ""))
                if voice:
                    item["voice_file"] = voice
                    item["voice_seconds"] = probe_duration(voice)
            overlay.add_alert(item)

    if overlay:
        threading.Thread(target=voice_worker, daemon=True).start()
    donations = None
    if overlay and not args.no_alerts:
        donations = Donations(args.donations_url, os.path.join(cache_dir, "donations.cursor"), overlay, on_item=voice_queue.put)
        overlay.on_alert = lambda item: donations.mark_shown(int(item.get("id") or 0))
        threading.Thread(target=donations.run, daemon=True).start()
    if overlay and args.test_alert:
        def fake_alert():
            time.sleep(2)
            voice_queue.put({"id": -1, "name": "Alex", "wish": "I want a warm scarf and a very long holiday with my family somewhere far from work"})
        threading.Thread(target=fake_alert, daemon=True).start()

    silence = bytes(SAMPLE_RATE * CHANNELS * 2 // 4)
    playback_state = {"current_track": stream_state.get("current_track", ""),"track_position": library.resume_position,"queue": library.pending_queue(),"files": library.known_tracks()}
    playback_lock = threading.Lock()
    checkpoint_lock = threading.Lock()
    checkpoint_stop = threading.Event()

    def save_playback_state():
        with checkpoint_lock:
            with playback_lock:
                state = dict(playback_state)
            state["queue"] = library.pending_queue()
            state["files"] = library.known_tracks()
            save_stream_state(state)

    def checkpoint_playback():
        while not checkpoint_stop.wait(5):
            try:
                save_playback_state()
            except Exception as exc:
                log(f"playback checkpoint: {exc}")

    checkpoint_thread = None
    if args.live:
        checkpoint_thread = threading.Thread(target=checkpoint_playback, daemon=True)
        checkpoint_thread.start()

    def feed_audio():
        while not library.stop.is_set() and process.poll() is None:
            selected = library.next_track()
            if not selected:
                try:
                    process.stdin.write(silence)
                    process.stdin.flush()
                except (BrokenPipeError, ValueError):
                    return
                time.sleep(.25)
                continue
            track, start_position = selected
            track_name = os.path.basename(track)
            position = start_position
            if args.live:
                with playback_lock:
                    playback_state.update({"current_track": track_name, "track_position": position})
                try:
                    save_playback_state()
                except Exception as exc:
                    log(f"playback checkpoint: {exc}")
            decoder_args = ["ffmpeg", "-v", "error"]
            if start_position > 0:
                decoder_args += ["-ss", f"{start_position:.3f}"]
            decoder_args += ["-i", track, "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-"]
            decoder = subprocess.Popen(decoder_args, stdout=subprocess.PIPE)
            track_finished = False
            try:
                while True:
                    chunk = decoder.stdout.read(CHUNK)
                    if not chunk:
                        break
                    if sound:
                        samples = array("h")
                        samples.frombytes(chunk)
                        process.stdin.write(sound.mix(samples).tobytes())
                    else:
                        process.stdin.write(chunk)
                    process.stdin.flush()
                    position += len(chunk) / (SAMPLE_RATE * CHANNELS * 2)
                    if args.live:
                        with playback_lock:
                            playback_state["track_position"] = position
                track_finished = True
                log(f"played {os.path.basename(track)}")
            except (BrokenPipeError, ValueError):
                pass
            finally:
                decoder.stdout.close()
                if decoder.poll() is None:
                    if track_finished:
                        try:
                            decoder.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            decoder.kill()
                    else:
                        decoder.kill()
                decoder.wait()
                track_finished = track_finished and decoder.returncode == 0
            if args.live and track_finished:
                with playback_lock:
                    playback_state.update({"current_track": "", "track_position": 0.0})
                try:
                    save_playback_state()
                except Exception as exc:
                    log(f"playback checkpoint: {exc}")

    audio_thread = threading.Thread(target=feed_audio, daemon=True)
    audio_thread.start()

    def handle_sigterm(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        process.wait()
    except KeyboardInterrupt:
        log("stopping")
    finally:
        checkpoint_stop.set()
        if checkpoint_thread:
            checkpoint_thread.join(timeout=2)
        library.stop.set()
        if overlay:
            overlay.stopping.set()
        if donations:
            donations.stop.set()
        try:
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        if process.poll() is None:
            process.terminate()
        process.wait()
        audio_thread.join(timeout=5)
        if args.live:
            try:
                save_playback_state()
            except Exception as exc:
                log(f"playback checkpoint: {exc}")

    if not args.live:
        log(f"saved {args.record}")

if __name__ == "__main__":
    main()
