#!/usr/bin/env python3
"""Easy Music Offline: link do YouTube -> faixas (capítulos) -> ZIP ou áudio inteiro.

Uso apenas com material próprio ou autorizado. Requer yt-dlp e ffmpeg no PATH.
Somente biblioteca padrão do Python.
"""
import json, os, re, secrets, shutil, subprocess, threading, time, urllib.request, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

BASE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("WORK_DIR", BASE / "work"))
WORK.mkdir(parents=True, exist_ok=True)
LINK_TTL = int(os.environ.get("LINK_TTL_SECONDS", "1800"))  # 30 min
PORT = int(os.environ.get("PORT", "8765"))
HOST = os.environ.get("HOST", "127.0.0.1")

JOBS = {}          # job_id -> dict(status, message, token, filename, expires)
TOKENS = {}        # token -> dict(path, filename, expires)
LOCK = threading.Lock()

FORMATS = {
    "mp3-128": {"ext": "mp3", "bitrate": "128"},
    "mp3-192": {"ext": "mp3", "bitrate": "192"},
    "mp3-320": {"ext": "mp3", "bitrate": "320"},
    "m4a":     {"ext": "m4a", "bitrate": None},
}

def valid_youtube_url(url: str) -> bool:
    try:
        u = urlparse(url.strip())
    except Exception:
        return False
    if u.scheme not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        return bool(u.path.strip("/"))
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if u.path == "/watch":
            return bool(parse_qs(u.query).get("v"))
        return bool(re.match(r"^/(shorts|live|embed)/[\w-]+", u.path))
    return False

def fmt_time(s):
    s = max(0, int(round(float(s or 0))))
    h, r = divmod(s, 3600); m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"

def safe_name(name, fallback="faixa"):
    name = re.sub(r"[^\w\- ]+", "", str(name or ""), flags=re.UNICODE).strip()
    name = re.sub(r"\s+", " ", name)[:80].strip(" .-")
    return name or fallback

def tracks_from_info(info):
    duration = float(info.get("duration") or 0)
    chapters = [c for c in (info.get("chapters") or [])
                if c.get("start_time") is not None]
    tracks = []
    if len(chapters) >= 2:
        for i, c in enumerate(chapters):
            start = float(c["start_time"])
            end = float(c.get("end_time") or (chapters[i+1]["start_time"]
                        if i + 1 < len(chapters) else duration))
            if end > start:
                tracks.append({"title": (c.get("title") or f"Faixa {i+1}").strip(),
                               "start": start, "end": end})
    if not tracks:
        tracks = [{"title": info.get("title") or "Áudio inteiro",
                   "start": 0, "end": duration}]
    for t in tracks:
        t["duration"] = round(t["end"] - t["start"], 1)
        t["start_label"] = fmt_time(t["start"])
        t["end_label"] = fmt_time(t["end"])
        t["duration_label"] = fmt_time(t["duration"])
    return tracks

YT_CLIENTS = ["default,mweb", None, "tv", "android_vr", "web_safari"]

def run_ytdlp(args, url, timeout=120):
    """Tenta clientes diferentes: IPs de servidor costumam ser barrados num deles."""
    last = None
    for client in YT_CLIENTS:
        cmd = ["yt-dlp", "--no-playlist", "--socket-timeout", "30",
               "--sleep-requests", "1"]
        if Path("/opt/bgutil/server").exists():
            cmd += ["--extractor-args",
                    "youtubepot-bgutilscript:server_home=/opt/bgutil/server"]
        if client:
            cmd += ["--extractor-args", f"youtube:player_client={client}"]
        cmd += args + [url]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if out.returncode == 0:
            return out
        last = out
        print(f"yt-dlp client={client} rc={out.returncode}: {(out.stderr or '')[-500:]}", flush=True)
    return last

def inspect_url(url):
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp não encontrado no servidor. Instale com: pip install yt-dlp")
    out = run_ytdlp(["-J", "--skip-download"], url)
    if out is None or out.returncode != 0:
        detail = ""
        if out is not None:
            lines = [l for l in (out.stderr or "").splitlines() if "ERROR" in l]
            detail = (" Detalhe: " + lines[-1][:300]) if lines else ""
        raise RuntimeError("Não consegui ler esse link agora. Tente de novo em instantes." + detail)
    info = json.loads(out.stdout)
    return {
        "title": info.get("title"), "uploader": info.get("uploader"),
        "album": info.get("album") or info.get("title"),
        "artist": info.get("artist") or info.get("creator") or info.get("uploader"),
        "duration": info.get("duration"),
        "duration_label": fmt_time(info.get("duration") or 0),
        "thumbnail": info.get("thumbnail"),
        "tracks": tracks_from_info(info),
        "has_chapters": len(info.get("chapters") or []) >= 2,
    }

def download_audio(url, fmt_key, dest_dir):
    fmt = FORMATS[fmt_key]
    tmpl = str(dest_dir / "audio.%(ext)s")
    if fmt["ext"] == "m4a":
        args = ["-f", "bestaudio[ext=m4a]/bestaudio",
                "-x", "--audio-format", "m4a", "-o", tmpl]
    else:
        args = ["-f", "bestaudio/best",
                "-x", "--audio-format", "mp3",
                "--audio-quality", fmt["bitrate"] + "K", "-o", tmpl]
    out = run_ytdlp(args, url, timeout=3600)
    if out is None or out.returncode != 0:
        raise RuntimeError("Falha ao baixar o áudio desse vídeo.")
    files = sorted(dest_dir.glob("audio.*"))
    if not files:
        raise RuntimeError("Áudio não foi gerado.")
    return files[0]

def fetch_cover(thumbnail_url, dest_dir):
    """Baixa a capa (thumbnail) e converte para JPG. Sem internet/capa: None."""
    if not thumbnail_url:
        return None
    host = (urlparse(thumbnail_url).hostname or "").lower()
    if not (host.endswith(".ytimg.com") or host == "ytimg.com"
            or host.endswith(".googleusercontent.com")):
        return None
    try:
        req = urllib.request.Request(thumbnail_url,
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(5 * 1024 * 1024 + 1)
        if not data or len(data) > 5 * 1024 * 1024:
            return None
        raw = dest_dir / "capa-original"
        raw.write_bytes(data)
        cover = dest_dir / "capa.jpg"
        out = subprocess.run(["ffmpeg", "-y", "-i", str(raw),
                              "-frames:v", "1", "-q:v", "3", str(cover)],
                             capture_output=True, text=True, timeout=60)
        return cover if out.returncode == 0 and cover.exists() else None
    except Exception:
        return None

def metadata_args(title, track_no, total, album, artist):
    args = []
    for key, val in (("title", title), ("album", album),
                     ("artist", artist), ("album_artist", artist)):
        if val:
            args += ["-metadata", f"{key}={val}"]
    if track_no:
        args += ["-metadata", f"track={track_no}/{total}" if total else f"track={track_no}"]
    return args

def cover_args(cover, fmt_ext):
    """Argumentos ffmpeg para embutir a capa (APIC no MP3, attached_pic no M4A)."""
    if not cover:
        return [], []
    inputs = ["-i", str(cover)]
    maps = ["-map", "0:a", "-map", "1:v", "-codec:v", "copy",
            "-disposition:v", "attached_pic"]
    if fmt_ext == "mp3":
        maps += ["-id3v2_version", "3",
                 "-metadata:s:v", "title=Album cover",
                 "-metadata:s:v", "comment=Cover (front)"]
    return inputs, maps

def split_tracks(src, tracks, fmt_key, dest_dir, album=None, artist=None, cover=None):
    """Corta as faixas com ffmpeg e devolve lista de arquivos."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg não encontrado no servidor.")
    fmt = FORMATS[fmt_key]
    made = []
    for i, t in enumerate(tracks, 1):
        name = f"{i:02d} - {safe_name(t.get('title'), f'Faixa {i}')}.{fmt['ext']}"
        dst = dest_dir / name
        inputs, maps = cover_args(cover, fmt["ext"])
        cmd = ["ffmpeg", "-y", "-ss", str(float(t["start"])),
               "-to", str(float(t["end"])), "-i", str(src)] + inputs
        cmd += maps if cover else ["-vn"]
        if fmt["ext"] == "mp3":
            cmd += ["-codec:a", "libmp3lame", "-b:a", fmt["bitrate"] + "k"]
        else:
            cmd += ["-codec:a", "copy"]
        cmd += metadata_args(t.get("title") or f"Faixa {i}", i, len(tracks),
                             album, artist)
        cmd.append(str(dst))
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if out.returncode != 0 or not dst.exists():
            raise RuntimeError(f"Falha ao cortar a faixa {i}.")
        made.append(dst)
    return made

def embed_full(src, dst, fmt_key, title, album, artist, cover=None):
    """Áudio inteiro com capa e metadados, sem reconverter o áudio."""
    fmt = FORMATS[fmt_key]
    inputs, maps = cover_args(cover, fmt["ext"])
    cmd = ["ffmpeg", "-y", "-i", str(src)] + inputs
    cmd += maps if cover else ["-vn"]
    cmd += ["-codec:a", "copy"]
    cmd += metadata_args(title, None, None, album, artist)
    cmd.append(str(dst))
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if out.returncode != 0 or not dst.exists():
        shutil.copyfile(src, dst)  # sem capa/tag é melhor que falhar
    return dst

def make_zip(files, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, arcname=f.name)
    return zip_path

def cleanup_expired():
    now = time.time()
    with LOCK:
        for tok in [t for t, v in TOKENS.items() if v["expires"] < now]:
            p = TOKENS.pop(tok)["path"]
            shutil.rmtree(Path(p).parent, ignore_errors=True)

def run_job(job_id, url, fmt_key, mode, tracks, video_title):
    job_dir = WORK / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    try:
        with LOCK:
            JOBS[job_id].update(status="running", message="Baixando o áudio…")
        src = download_audio(url, fmt_key, job_dir)
        fmt = FORMATS[fmt_key]
        # Metadados/capa vêm do próprio vídeo (não do navegador).
        try:
            info = inspect_url(url)
        except Exception:
            info = {}
        album = info.get("album") or video_title
        artist = info.get("artist")
        title = info.get("title") or video_title
        cover = fetch_cover(info.get("thumbnail"), job_dir)
        base = safe_name(video_title, "audio")
        if mode == "zip":
            with LOCK:
                JOBS[job_id].update(message="Cortando as faixas e montando o ZIP…")
            parts_dir = job_dir / "faixas"; parts_dir.mkdir(exist_ok=True)
            files = split_tracks(src, tracks, fmt_key, parts_dir,
                                 album=album, artist=artist, cover=cover)
            final = make_zip(files, job_dir / f"{base}.zip")
        else:
            final = job_dir / f"{base}.{fmt['ext']}"
            embed_full(src, final, fmt_key, title, album, artist, cover)
        token = secrets.token_urlsafe(24)
        expires = time.time() + LINK_TTL
        with LOCK:
            TOKENS[token] = {"path": str(final), "filename": final.name,
                             "expires": expires}
            JOBS[job_id].update(status="done", message="Pronto.",
                                download_url=f"/download/{token}",
                                filename=final.name, expires=expires)
    except Exception as e:
        with LOCK:
            JOBS[job_id].update(status="error", message=str(e))
        shutil.rmtree(job_dir, ignore_errors=True)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        cleanup_expired()
        if self.path in ("/", "/index.html"):
            body = (BASE / "static" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        m = re.match(r"^/api/job/([\w-]+)$", self.path)
        if m:
            with LOCK:
                job = dict(JOBS.get(m.group(1)) or {})
            if not job:
                return self.send_json({"error": "Tarefa não encontrada."}, 404)
            return self.send_json(job)
        m = re.match(r"^/download/([\w\-]+)$", self.path)
        if m:
            with LOCK:
                entry = TOKENS.get(m.group(1))
            if not entry or entry["expires"] < time.time():
                return self.send_json(
                    {"error": "Link expirado. Gere o download de novo."}, 410)
            p = Path(entry["path"])
            if not p.exists():
                return self.send_json({"error": "Arquivo não encontrado."}, 404)
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition",
                             f'attachment; filename="{entry["filename"]}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data); return
        self.send_json({"error": "Não encontrado."}, 404)

    def do_POST(self):
        try:
            data = self.read_json()
        except Exception:
            return self.send_json({"error": "Pedido inválido."}, 400)
        url = str(data.get("url") or "").strip()
        m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|live/|embed/))([\w-]{6,})", url)
        if m:
            url = "https://www.youtube.com/watch?v=" + m.group(1)
        if not data.get("confirm_authorized"):
            return self.send_json({"error":
                "Confirme que o material é seu ou que você tem autorização para baixar."}, 400)
        if not valid_youtube_url(url):
            return self.send_json({"error": "Cole um link válido do YouTube."}, 400)
        if self.path == "/api/inspect":
            try:
                return self.send_json(inspect_url(url))
            except Exception as e:
                return self.send_json({"error": str(e)}, 502)
        if self.path == "/api/download":
            fmt_key = data.get("format") or "mp3-192"
            mode = data.get("mode") or "zip"
            tracks = data.get("tracks") or []
            if fmt_key not in FORMATS or mode not in ("zip", "full"):
                return self.send_json({"error": "Opção inválida."}, 400)
            if mode == "zip" and not tracks:
                return self.send_json({"error": "Nenhuma faixa para cortar."}, 400)
            job_id = secrets.token_urlsafe(12)
            with LOCK:
                JOBS[job_id] = {"status": "queued", "message": "Na fila…"}
            threading.Thread(target=run_job, daemon=True, args=(
                job_id, url, fmt_key, mode, tracks,
                data.get("video_title") or "audio")).start()
            return self.send_json({"job_id": job_id})
        self.send_json({"error": "Não encontrado."}, 404)

if __name__ == "__main__":
    print(f"Rodando em http://{HOST}:{PORT}  (link de download vale {LINK_TTL//60} min)")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
