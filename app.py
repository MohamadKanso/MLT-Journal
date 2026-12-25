import os, json, requests, subprocess, sys, threading, asyncio, io
from flask import Flask, render_template, request, jsonify, send_from_directory, Response
from werkzeug.utils import secure_filename
import database as db
from urllib.parse import urlsplit

def start_mt5_bridge():
    """Launch the MT5 bridge as a background subprocess if not already running."""
    try:
        requests.get("http://127.0.0.1:5001/status", timeout=1)
        return  # already running
    except Exception:
        pass
    bridge_path = os.path.join(os.path.dirname(__file__), "mt5_bridge.py")
    subprocess.Popen(
        [sys.executable, bridge_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )

FRONTEND_DIST = os.path.join(os.path.dirname(__file__), "frontend", "dist")
app = Flask(__name__)
app.config["UPLOAD_FOLDER"] = os.path.join(os.path.dirname(__file__), "static", "uploads")
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

ALLOWED = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
def allowed(f): return "." in f and f.rsplit(".", 1)[1].lower() in ALLOWED

DEMO_MODE = os.environ.get("DEMO_MODE", "0") == "1"
def demo_block():
    return jsonify({"error": "Read-only demo — download the app locally to add your own trades.", "demo": True}), 403

MT5_BRIDGE = "http://127.0.0.1:5001"

# ── Who may talk to the app ───────────────────────────────────────────────────
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

def bind_host():
    """Only this computer by default. The app has no login, so opening it up is opt-in."""
    return os.environ.get("MLT_HOST", "127.0.0.1")

@app.before_request
def refuse_other_websites():
    # A website can point its own domain at 127.0.0.1, so check the name too.
    if bind_host() in LOCAL_HOSTS and urlsplit(f"//{request.host}").hostname not in LOCAL_HOSTS:
        return jsonify({"error": "Unknown host"}), 403
    origin = request.headers.get("Origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin and urlsplit(origin).netloc != request.host:
        return jsonify({"error": "Cross-site request refused"}), 403

@app.errorhandler(db.UnknownField)
def unknown_field(e):
    return jsonify({"error": str(e)}), 400

def remove_upload(filename):
    """Delete an uploaded image. Never touches anything outside the uploads folder."""
    name = secure_filename(filename or "")
    path = os.path.join(app.config["UPLOAD_FOLDER"], name)
    if name and os.path.isfile(path):
        os.remove(path)

def remove_trade_images(trade):
    for field in ["chart_images", "dxy_chart_images"]:
        for img in json.loads(trade.get(field) or "[]"):
            remove_upload(img.get("filename") if isinstance(img, dict) else img)

# ── Serve React SPA ───────────────────────────────────────────────────────────
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_react(path):
    # Serve actual files (JS/CSS/assets) if they exist in the dist folder
    if path:
        full = os.path.join(FRONTEND_DIST, path)
        if os.path.isfile(full):
            return send_from_directory(FRONTEND_DIST, path)
    # Everything else → index.html (React Router handles it)
    return send_from_directory(FRONTEND_DIST, "index.html")

@app.route("/static/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

# ── Trades API ────────────────────────────────────────────────────────────────
@app.route("/api/trades", methods=["GET"])
def list_trades():
    filters = {k: v for k, v in request.args.items() if v and v != "all"}
    return jsonify(db.get_all_trades(filters))

@app.route("/api/trades", methods=["POST"])
def create_trade():
    if DEMO_MODE: return demo_block()
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data"}), 400
    tid = db.save_trade(data)
    return jsonify({"id": tid, "success": True}), 201

@app.route("/api/trades/<int:tid>", methods=["GET"])
def get_trade(tid):
    t = db.get_trade(tid)
    if not t: return jsonify({"error": "Not found"}), 404
    return jsonify(t)

@app.route("/api/trades/<int:tid>", methods=["PUT"])
def update_trade(tid):
    if DEMO_MODE: return demo_block()
    data = request.get_json()
    db.update_trade(tid, data)
    return jsonify({"success": True})

@app.route("/api/trades/<int:tid>", methods=["DELETE"])
def delete_trade(tid):
    if DEMO_MODE: return demo_block()
    db.delete_trade(tid)
    return jsonify({"success": True})

@app.route("/api/trades/bulk-delete", methods=["POST"])
def bulk_delete_trades():
    if DEMO_MODE: return demo_block()
    data = request.get_json()
    ids  = data.get("ids", [])
    for tid in ids:
        db.delete_trade(tid)
    return jsonify({"success": True, "deleted": len(ids)})

# ── Trash API ─────────────────────────────────────────────────────────────────
@app.route("/api/trash", methods=["GET"])
def list_trash():
    return jsonify(db.get_trash())

@app.route("/api/trash/restore/<int:tid>", methods=["POST"])
def restore_trade(tid):
    if DEMO_MODE: return demo_block()
    db.restore_trade(tid)
    return jsonify({"success": True})

@app.route("/api/trash/<int:tid>", methods=["DELETE"])
def permanent_delete(tid):
    if DEMO_MODE: return demo_block()
    t = db.get_trade(tid)  # get_trade reads by id regardless of deleted_at
    if t:
        remove_trade_images(t)
    db.permanent_delete_trade(tid)
    return jsonify({"success": True})

@app.route("/api/trash/empty", methods=["DELETE"])
def empty_trash():
    if DEMO_MODE: return demo_block()
    trashed = db.get_trash()
    for t in trashed:
        remove_trade_images(t)
        db.permanent_delete_trade(t["id"])
    return jsonify({"success": True, "deleted": len(trashed)})

@app.route("/api/stats", methods=["GET"])
def stats():
    return jsonify(db.get_stats())

# ── Neural TTS via edge-tts (Microsoft Edge neural voices) ────────────────────
@app.route("/api/tts", methods=["POST"])
def text_to_speech():
    try:
        import edge_tts
    except ImportError:
        return jsonify({"error": "edge_tts not installed — run: pip install edge-tts"}), 500

    data  = request.get_json() or {}
    text  = data.get("text", "").strip()
    voice = data.get("voice", "en-US-AriaNeural")
    if not text:
        return jsonify({"error": "No text provided"}), 400

    async def _generate():
        communicate = edge_tts.Communicate(text, voice)
        buf = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buf.write(chunk["data"])
        return buf.getvalue()

    try:
        audio_bytes = asyncio.run(_generate())
        return Response(audio_bytes, mimetype="audio/mpeg",
                        headers={"Cache-Control": "no-store"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ── Image Upload ──────────────────────────────────────────────────────────────
@app.route("/api/upload", methods=["POST"])
def upload_image():
    if DEMO_MODE: return demo_block()
    if "file" not in request.files:
        return jsonify({"error": "No file"}), 400
    f = request.files["file"]
    if not f.filename or not allowed(f.filename):
        return jsonify({"error": "Invalid file"}), 400
    import uuid
    ext = f.filename.rsplit(".", 1)[1].lower()
    fname = f"{uuid.uuid4().hex}.{ext}"
    f.save(os.path.join(app.config["UPLOAD_FOLDER"], fname))
    return jsonify({"filename": fname, "url": f"/static/uploads/{fname}"})

@app.route("/api/upload/delete", methods=["POST"])
def delete_image():
    if DEMO_MODE: return demo_block()
    data = request.get_json()
    remove_upload(data.get("filename"))
    return jsonify({"success": True})

# ── MT5 Bridge Proxy ──────────────────────────────────────────────────────────
def mt5_get(path):
    try:
        r = requests.get(f"{MT5_BRIDGE}{path}", timeout=3)
        return r.json()
    except:
        return {"error": "bridge_offline", "connected": False}

def mt5_post(path, payload):
    try:
        r = requests.post(f"{MT5_BRIDGE}{path}", json=payload, timeout=5)
        return r.json()
    except:
        return {"error": "bridge_offline", "success": False}

@app.route("/api/live/status")
def live_status(): return jsonify(mt5_get("/status"))

@app.route("/api/live/account")
def live_account(): return jsonify(mt5_get("/account"))

@app.route("/api/live/positions")
def live_positions(): return jsonify(mt5_get("/positions"))

@app.route("/api/live/trades")
def live_trades(): return jsonify(mt5_get("/trades"))

@app.route("/api/live/stats")
def live_stats(): return jsonify(mt5_get("/stats"))

@app.route("/api/live/connect", methods=["POST"])
def live_connect():
    if DEMO_MODE: return demo_block()
    data = request.get_json()
    result = mt5_post("/connect", data)
    return jsonify(result)

@app.route("/api/live/disconnect", methods=["POST"])
def live_disconnect():
    if DEMO_MODE: return demo_block()
    result = mt5_post("/disconnect", {})
    return jsonify(result)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    threading.Thread(target=start_mt5_bridge, daemon=True).start()
    print("\n  ╔═══════════════════════════════╗")
    print("  ║   MLT JOURNAL  v2.0          ║")
    print(f"  ║   http://localhost:{port:<12}║")
    print("  ╚═══════════════════════════════╝\n")
    app.run(debug=False, port=port, host=bind_host())
