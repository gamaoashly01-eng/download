#!/usr/bin/env python3
"""
Universal Video Downloader - Local Backend Server
Supports any link via yt-dlp + direct URL fallback, and converts to
MP4 (default), WEBM, MKV, MOV, AVI, GIF, MP3, MP2, M4A, WAV, FLAC, OGG, OPUS, AAC.
"""

import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(os.environ.get("PORT", "8765"))
HOST = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
AUTO_CLEAN_SECONDS = int(os.environ.get("AUTO_CLEAN_SECONDS", "1800" if "PORT" in os.environ else "0"))

BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "vidoe downloader.html"
COMPRESSOR_HTML_FILE = BASE_DIR / "vidoe compressor.html"
DOWNLOAD_DIR = BASE_DIR / "downloads"
DOWNLOAD_DIR.mkdir(exist_ok=True)

VIDEO_FORMATS = {"mp4", "webm", "mkv", "mov", "avi", "gif"}
AUDIO_FORMATS = {"mp3", "mp2", "m4a", "wav", "flac", "ogg", "opus", "aac"}
ALL_FORMATS = VIDEO_FORMATS | AUDIO_FORMATS

JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def find_ffmpeg() -> str | None:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    # Check common Windows install locations (e.g. WinGet) if PATH hasn't refreshed
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app) / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe",
        Path("C:/ffmpeg/bin/ffmpeg.exe"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ytdlp_cmd() -> list[str] | None:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    try:
        import yt_dlp  # noqa: F401
        return [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        return None


def update_job(job_id: str, **kwargs):
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id].update(kwargs)


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:150] or "download"


def convert_with_ffmpeg(
    src: Path, dst: Path, fmt: str, mode: str, quality: str, ffmpeg_path: str
) -> None:
    cmd = [ffmpeg_path, "-y", "-i", str(src)]
    bitrate = f"{quality}k" if quality.isdigit() else "192k"

    if fmt == "gif":
        vf = "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
        cmd += ["-vf", vf, str(dst)]
    elif mode == "audio" or fmt in AUDIO_FORMATS:
        cmd += ["-vn"]
        if fmt == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", bitrate]
        elif fmt == "mp2":
            cmd += ["-c:a", "mp2", "-b:a", bitrate]
        elif fmt == "m4a":
            cmd += ["-c:a", "aac", "-b:a", bitrate]
        elif fmt == "aac":
            cmd += ["-c:a", "aac", "-b:a", bitrate]
        elif fmt == "wav":
            cmd += ["-c:a", "pcm_s16le"]
        elif fmt == "flac":
            cmd += ["-c:a", "flac"]
        elif fmt == "ogg":
            cmd += ["-c:a", "libvorbis", "-b:a", bitrate]
        elif fmt == "opus":
            cmd += ["-c:a", "libopus", "-b:a", bitrate]
        cmd.append(str(dst))
    else:
        # Video conversion
        if fmt == "mp4":
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-c:a", "aac", "-movflags", "+faststart"]
        elif fmt == "webm":
            cmd += ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-c:a", "libopus"]
        elif fmt == "mkv":
            cmd += ["-c", "copy"]
        elif fmt == "mov":
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]
        elif fmt == "avi":
            cmd += ["-c:v", "mpeg4", "-q:v", "5", "-c:a", "libmp3lame", "-b:a", "192k"]
        cmd.append(str(dst))

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        # Fallback: let ffmpeg pick default codecs for the container
        fallback = [ffmpeg_path, "-y", "-i", str(src)]
        if mode == "audio" or fmt in AUDIO_FORMATS:
            fallback += ["-vn"]
        fallback.append(str(dst))
        proc2 = subprocess.run(fallback, capture_output=True, text=True)
        if proc2.returncode != 0:
            raise RuntimeError(proc2.stderr[-400:] or proc.stderr[-400:] or "ffmpeg conversion failed")


def download_direct_url(job_id: str, url: str, temp_dir: Path) -> Path:
    update_job(job_id, stage="Downloading direct link...", progress=10)
    parsed = urllib.parse.urlparse(url)
    raw_name = os.path.basename(parsed.path) or "media"
    raw_name = sanitize_filename(urllib.parse.unquote(raw_name))
    if "." not in raw_name:
        raw_name += ".mp4"
    out_path = temp_dir / raw_name

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype.startswith("text/") or ctype in {"application/xhtml+xml", "application/json", "application/xml"}:
            raise ValueError(f"URL returned {ctype or 'HTML'}, not a direct media file")
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        start = time.time()
        with open(out_path, "wb") as f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if total > 0:
                    pct = min(90, int(downloaded * 90 / total))
                    elapsed = max(0.1, time.time() - start)
                    speed_mb = (downloaded / (1024 * 1024)) / elapsed
                    update_job(
                        job_id,
                        progress=pct,
                        speed=f"{speed_mb:.2f} MB/s",
                        detail=raw_name,
                    )
    return out_path


def run_download_job(job_id: str, url: str, mode: str, fmt: str, quality: str):
    temp_dir = DOWNLOAD_DIR / f".tmp_{job_id}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_path = find_ffmpeg()
    ytdlp_cmd = find_ytdlp_cmd()

    try:
        downloaded_file: Path | None = None

        if ytdlp_cmd:
            update_job(job_id, status="downloading", stage="Fetching media...", progress=5)
            out_tmpl = str(temp_dir / "%(title).120s.%(ext)s")

            cmd = [
                *ytdlp_cmd,
                "--no-playlist",
                "--newline",
                "--no-warnings",
                "--restrict-filenames",
                "-o",
                out_tmpl,
            ]

            if ffmpeg_path:
                cmd += ["--ffmpeg-location", ffmpeg_path]

            if mode == "audio" or fmt in AUDIO_FORMATS:
                cmd += ["-f", "bestaudio/best"]
                # Formats natively supported by yt-dlp --audio-format
                native_audio = {"mp3", "m4a", "wav", "flac", "opus", "aac"}
                if ffmpeg_path and fmt in native_audio:
                    cmd += ["-x", "--audio-format", fmt]
                    if quality.isdigit():
                        cmd += ["--audio-quality", f"{quality}K"]
            else:
                if quality.isdigit():
                    q = int(quality)
                    if ffmpeg_path:
                        if fmt in {"mp4", "mov"}:
                            fmt_sel = (
                                f"bestvideo[height<={q}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                                f"bestvideo[height<={q}]+bestaudio[ext=m4a]/"
                                f"bestvideo[height<={q}]+bestaudio/"
                                f"best[height<={q}][acodec!=none][vcodec!=none]/best[acodec!=none]/best"
                            )
                        else:
                            fmt_sel = f"bestvideo[height<={q}]+bestaudio/best[height<={q}][acodec!=none][vcodec!=none]/best"
                    else:
                        fmt_sel = (
                            f"best[height<={q}][ext=mp4][acodec!=none][vcodec!=none]/"
                            f"best[height<={q}][acodec!=none][vcodec!=none]/"
                            f"best[acodec!=none][vcodec!=none]/best"
                        )
                else:
                    if ffmpeg_path:
                        if fmt in {"mp4", "mov"}:
                            fmt_sel = (
                                "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
                                "bestvideo+bestaudio[ext=m4a]/"
                                "bestvideo+bestaudio/"
                                "best[acodec!=none][vcodec!=none]/best"
                            )
                        else:
                            fmt_sel = "bestvideo+bestaudio/best[acodec!=none][vcodec!=none]/best"
                    else:
                        fmt_sel = "best[ext=mp4][acodec!=none][vcodec!=none]/best[acodec!=none][vcodec!=none]/best"
                cmd += ["-f", fmt_sel]
                if ffmpeg_path and fmt in {"mp4", "mkv", "webm"}:
                    cmd += ["--merge-output-format", fmt]

            cmd.append(url)

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%(?:.*?at\s+(\S+))?(?:.*?ETA\s+(\S+))?")
            last_lines: list[str] = []

            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                last_lines.append(line)
                if len(last_lines) > 12:
                    last_lines.pop(0)

                m = pct_re.search(line)
                if m:
                    pct = float(m.group(1))
                    speed = m.group(2) or ""
                    eta = m.group(3) or ""
                    update_job(
                        job_id,
                        stage="Downloading...",
                        progress=min(88, pct * 0.88),
                        speed=speed,
                        eta=eta,
                    )
                elif "[ExtractAudio]" in line or "[Merger]" in line or "[VideoConvertor]" in line:
                    update_job(job_id, stage="Processing media...", progress=90, speed="", eta="")

            ret = proc.wait()
            files = [p for p in temp_dir.iterdir() if p.is_file() and not p.name.endswith(".part")]

            if ret == 0 and files:
                downloaded_file = max(files, key=lambda p: p.stat().st_mtime)
            else:
                # Try direct URL fallback if yt-dlp couldn't handle it
                try:
                    downloaded_file = download_direct_url(job_id, url, temp_dir)
                except Exception:
                    err_tail = "\n".join(last_lines[-4:]) or "yt-dlp failed to download this link."
                    raise RuntimeError(err_tail)
        else:
            downloaded_file = download_direct_url(job_id, url, temp_dir)

        assert downloaded_file is not None
        current_ext = downloaded_file.suffix.lstrip(".").lower()
        final_stem = sanitize_filename(downloaded_file.stem)
        final_path = DOWNLOAD_DIR / f"{final_stem}.{fmt}"

        # Avoid overwriting existing files with the same name
        counter = 1
        while final_path.exists():
            final_path = DOWNLOAD_DIR / f"{final_stem}_{counter}.{fmt}"
            counter += 1

        if current_ext != fmt:
            if not ffmpeg_path:
                # No ffmpeg installed — deliver original file as-is
                final_path = DOWNLOAD_DIR / f"{final_stem}.{current_ext or 'mp4'}"
                shutil.move(str(downloaded_file), str(final_path))
            else:
                update_job(
                    job_id,
                    status="converting",
                    stage=f"Converting to {fmt.upper()}...",
                    progress=92,
                    speed="",
                    eta="",
                    detail=final_path.name,
                )
                convert_with_ffmpeg(downloaded_file, final_path, fmt, mode, quality, ffmpeg_path)
        else:
            shutil.move(str(downloaded_file), str(final_path))

        update_job(
            job_id,
            status="done",
            stage="Complete",
            progress=100,
            speed="",
            eta="",
            filename=final_path.name,
            filepath=str(final_path),
        )
    except Exception as exc:
        update_job(job_id, status="error", error=str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


class DownloaderHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Keep console output clean
        sys.stdout.write(f"[server] {self.address_string()} - {format % args}\n")

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html", "/downloader", "/vidoe downloader.html", "/vidoe%20downloader.html"):
            if not HTML_FILE.exists():
                self._send_json(404, {"error": "vidoe downloader.html not found"})
                return
            data = HTML_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path in ("/compressor", "/vidoe compressor.html", "/vidoe%20compressor.html"):
            if not COMPRESSOR_HTML_FILE.exists():
                self._send_json(404, {"error": "vidoe compressor.html not found"})
                return
            data = COMPRESSOR_HTML_FILE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "yt_dlp": find_ytdlp_cmd() is not None,
                    "ffmpeg": find_ffmpeg() is not None,
                    "downloads_dir": str(DOWNLOAD_DIR),
                },
            )
            return

        if path.startswith("/api/status/"):
            job_id = path.split("/api/status/", 1)[1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
            if not job:
                self._send_json(404, {"error": "Job not found"})
                return
            safe_job = {k: v for k, v in job.items() if k != "filepath"}
            self._send_json(200, safe_job)
            return

        if path.startswith("/api/file/"):
            job_id = path.split("/api/file/", 1)[1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
            if not job or not job.get("filepath"):
                self._send_json(404, {"error": "File not ready"})
                return
            fp = Path(job["filepath"])
            if not fp.exists():
                self._send_json(404, {"error": "File missing on disk"})
                return
            ctype, _ = mimetypes.guess_type(fp.name)
            ctype = ctype or "application/octet-stream"
            quoted_name = urllib.parse.quote(fp.name)
            self.send_response(200)
            self._cors_headers()
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(fp.stat().st_size))
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{fp.name.encode('ascii', 'ignore').decode() or 'download'}\"; filename*=UTF-8''{quoted_name}",
            )
            self.end_headers()
            with open(fp, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/info":
            try:
                body = self._read_json()
                url = (body.get("url") or "").strip()
                if not url:
                    return self._send_json(400, {"error": "Missing URL"})
                ytdlp_cmd = find_ytdlp_cmd()
                if not ytdlp_cmd:
                    return self._send_json(
                        500, {"error": "yt-dlp is not installed. Run: pip install yt-dlp"}
                    )
                proc = subprocess.run(
                    [*ytdlp_cmd, "--no-playlist", "--dump-single-json", "--no-warnings", url],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=35,
                )
                if proc.returncode != 0:
                    return self._send_json(
                        400, {"error": proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "Unable to read link info."}
                    )
                info = json.loads(proc.stdout)
                self._send_json(
                    200,
                    {
                        "title": info.get("title") or url,
                        "thumbnail": info.get("thumbnail") or "",
                        "duration": info.get("duration") or 0,
                        "uploader": info.get("uploader") or info.get("channel") or "",
                        "extractor": info.get("extractor_key") or "",
                    },
                )
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
            return

        if path == "/api/download":
            try:
                body = self._read_json()
                url = (body.get("url") or "").strip()
                mode = (body.get("mode") or "video").lower()
                fmt = (body.get("format") or "mp4").lower()
                quality = str(body.get("quality") or "best")

                if not url:
                    return self._send_json(400, {"error": "Missing URL"})
                if fmt not in ALL_FORMATS:
                    return self._send_json(400, {"error": f"Unsupported format: {fmt}"})

                job_id = uuid.uuid4().hex[:12]
                with JOBS_LOCK:
                    JOBS[job_id] = {
                        "id": job_id,
                        "status": "queued",
                        "stage": "Queued...",
                        "progress": 0,
                        "speed": "",
                        "eta": "",
                        "detail": "",
                        "filename": "",
                        "filepath": "",
                        "error": "",
                    }

                t = threading.Thread(
                    target=run_download_job,
                    args=(job_id, url, mode, fmt, quality),
                    daemon=True,
                )
                t.start()
                self._send_json(200, {"job_id": job_id})
            except Exception as exc:
                self._send_json(500, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Not found"})


def cleanup_old_files_loop():
    if AUTO_CLEAN_SECONDS <= 0:
        return
    while True:
        time.sleep(300)
        now = time.time()
        for p in DOWNLOAD_DIR.iterdir():
            try:
                if p.is_file() and (now - p.stat().st_mtime) > AUTO_CLEAN_SECONDS:
                    p.unlink(missing_ok=True)
            except Exception:
                pass


def main():
    if AUTO_CLEAN_SECONDS > 0:
        threading.Thread(target=cleanup_old_files_loop, daemon=True).start()
    print("=" * 56)
    print("  Universal Video Downloader Server")
    print(f"  Open in browser: http://{HOST}:{PORT}")
    print(f"  Downloads saved: {DOWNLOAD_DIR}")
    print(f"  yt-dlp found:    {find_ytdlp_cmd() is not None}")
    print(f"  ffmpeg found:    {find_ffmpeg() is not None}")
    print("=" * 56)
    server = ThreadingHTTPServer((HOST, PORT), DownloaderHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()


if __name__ == "__main__":
    main()
