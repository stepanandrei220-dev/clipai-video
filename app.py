import os
import io
import secrets
import subprocess
import tempfile
from pathlib import Path
from threading import BoundedSemaphore
from flask import Flask, request, jsonify, send_file

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
slot = BoundedSemaphore(1)

square = (
    "scale=320:320:force_original_aspect_ratio=increase,"
    "crop=320:320,setsar=1,fps=15"
)

mask = "lte((X-W/2)^2+(Y-H/2)^2,(W/2-1)^2)"

green = (
    square + ",format=yuv420p,geq="
    f"lum='if({mask},lum(X,Y),145)':"
    f"cb='if({mask},cb(X,Y),54)':"
    f"cr='if({mask},cr(X,Y),34)'"
)

filters = {
    "vertical": (
        "scale=360:640:force_original_aspect_ratio=increase,"
        "crop=360:640,setsar=1,fps=24"
    ),
    "circle": square,
    "green": green,
    "compress": "scale=480:-2,fps=20",
    "trim": "scale=480:-2,fps=24"
}

@app.get("/")
def home():
    return "ClipAI Video Service is online!"

@app.post("/process")
def process():
    key = os.environ.get("VIDEO_SECRET", "")
    supplied = request.headers.get("X-Video-Secret", "")

    if not key or not secrets.compare_digest(
        key.encode(), supplied.encode()
    ):
        return jsonify(error="Forbidden"), 403

    video = request.files.get("video")
    mode = request.form.get("mode", "vertical")

    if not video:
        return jsonify(error="Video required"), 400

    if mode not in filters and mode != "audio":
        return jsonify(error="Invalid mode"), 400

    if not slot.acquire(blocking=False):
        return jsonify(error="Server busy"), 429

    try:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "input.mp4"
            video.save(source)

            if source.stat().st_size > 15 * 1024 * 1024:
                return jsonify(error="File too large"), 413

            audio = mode == "audio"
            ext = "mp3" if audio else "mp4"
            output = Path(folder) / ("result." + ext)

            cmd = [
                "ffmpeg", "-y", "-nostdin",
                "-loglevel", "error",
                "-threads", "1",
                "-filter_threads", "1",
                "-protocol_whitelist", "file,pipe",
                "-f", "mov", "-i", str(source),
                "-t", "20"
            ]

            if audio:
                cmd += [
                    "-vn", "-map", "0:a:0",
                    "-c:a", "libmp3lame",
                    "-b:a", "96k"
                ]
            else:
                cmd += [
                    "-map", "0:v:0",
                    "-map", "0:a:0?",
                    "-vf", filters[mode],
                    "-c:v", "libx264",
                    "-preset", "ultrafast",
                    "-crf", "28",
                    "-threads", "1",
                    "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    "-b:a", "64k",
                    "-movflags", "+faststart"
                ]

            cmd.append(str(output))

            subprocess.run(
                cmd,
                check=True,
                timeout=90,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )

            return send_file(
                io.BytesIO(output.read_bytes()),
                mimetype="audio/mpeg" if audio else "video/mp4",
                as_attachment=True,
                download_name="ClipAI." + ext
            )

    except subprocess.TimeoutExpired:
        return jsonify(error="Processing timeout"), 504

    except Exception:
        return jsonify(error="Processing failed"), 422

    finally:
        slot.release()
