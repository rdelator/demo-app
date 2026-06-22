import time
import threading
import os
import uuid
from datetime import datetime
from flask import Flask, jsonify, render_template, request, send_from_directory

app = Flask(__name__)

RECORDINGS_DIR = os.path.join(os.path.dirname(__file__), 'recordings')
os.makedirs(RECORDINGS_DIR, exist_ok=True)


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/recorder")
def recorder():
    return render_template("recorder.html")


@app.route("/api/save-recording", methods=["POST"])
def save_recording():
    audio = request.files.get('audio')
    if not audio:
        return jsonify(error="No audio data"), 400

    mime = audio.content_type or ''
    if 'ogg' in mime:
        ext = 'ogg'
    elif 'mp4' in mime or 'mpeg' in mime:
        ext = 'm4a'
    else:
        ext = 'webm'

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    filename = f"rec_{timestamp}_{uuid.uuid4().hex[:5]}.{ext}"
    path = os.path.join(RECORDINGS_DIR, filename)
    audio.save(path)

    return jsonify(filename=filename, size=os.path.getsize(path))


@app.route("/api/recordings")
def list_recordings():
    files = []
    for f in sorted(os.listdir(RECORDINGS_DIR), reverse=True):
        fp = os.path.join(RECORDINGS_DIR, f)
        if os.path.isfile(fp):
            files.append({
                'filename': f,
                'size': os.path.getsize(fp),
                'created': os.path.getctime(fp),
            })
    return jsonify(files=files)


@app.route("/recordings/<path:filename>", methods=["GET", "DELETE"])
def recording(filename):
    if request.method == 'DELETE':
        path = os.path.join(RECORDINGS_DIR, filename)
        if os.path.isfile(path):
            os.remove(path)
            return jsonify(ok=True)
        return jsonify(error="Not found"), 404
    return send_from_directory(RECORDINGS_DIR, filename)


@app.route("/api")
def api():
    return jsonify(message="Hello World from the API!")


@app.route("/load")
def load():
    def burn():
        end = time.time() + 30
        while time.time() < end:
            x = 0
            for i in range(10**6):
                x += i ** 2

    num_threads = os.cpu_count() or 4
    threads = []
    for _ in range(num_threads):
        t = threading.Thread(target=burn)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()

    return f"🔥 Heavy load generated on {num_threads} threads for 30s."


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
