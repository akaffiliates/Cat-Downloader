import os
import time
from urllib.parse import unquote

import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

BASE = "https://api.v02.savethevideo.com"
ORIGIN = "https://www.savethevideo.com"

HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": ORIGIN,
    "Referer": f"{ORIGIN}/",
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
    ),
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def create_task(url: str) -> dict:
    response = SESSION.post(
        f"{BASE}/tasks",
        json={"type": "info", "url": url},
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not data.get("id"):
        raise RuntimeError(f"SaveTheVideo did not return a task ID: {data}")
    return data


def poll_task(task: dict, timeout: int = 90, interval: float = 1.5) -> dict:
    """Use the create response first, then poll until the task finishes."""
    task_id = task["id"]
    deadline = time.monotonic() + timeout
    last_404 = None

    while True:
        state = str(task.get("state", "")).lower()
        if state == "completed":
            return task
        if state in ("error", "failed", "cancelled"):
            raise RuntimeError(f"SaveTheVideo task {state}: {task}")
        if time.monotonic() >= deadline:
            if last_404:
                raise RuntimeError(
                    f"SaveTheVideo returned 404 for task {task_id} repeatedly. "
                    f"The upstream task endpoint may be unavailable. Response: {last_404}"
                )
            raise TimeoutError(
                f"Task {task_id} timed out. Last response: {task}"
            )

        time.sleep(interval)
        try:
            response = SESSION.get(f"{BASE}/tasks/{task_id}", timeout=30)
            if response.status_code == 404:
                # A newly-created task may take a moment to become readable.
                last_404 = response.text[:500]
                continue
            response.raise_for_status()
            task = response.json()
            if not isinstance(task, dict):
                raise RuntimeError(f"Unexpected task response: {task}")
        except requests.RequestException as exc:
            raise RuntimeError(f"Could not check SaveTheVideo task {task_id}: {exc}") from exc



def parse_result(task: dict) -> dict:
    result = task.get("result") or []
    if isinstance(result, dict):
        items = [result]
    elif isinstance(result, list):
        items = result
    else:
        items = []

    videos = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("_type") == "video" or item.get("url") or item.get("formats"):
            formats = []
            for fmt in item.get("formats") or []:
                if isinstance(fmt, dict):
                    formats.append({
                        "url": fmt.get("url"),
                        "ext": fmt.get("ext"),
                        "format": fmt.get("format"),
                        "format_id": fmt.get("format_id"),
                        "protocol": fmt.get("protocol"),
                    })
            videos.append({
                "title": item.get("title"),
                "url": item.get("url"),
                "ext": item.get("ext"),
                "format": item.get("format"),
                "format_id": item.get("format_id"),
                "thumbnail": item.get("thumbnail"),
                "description": item.get("description"),
                "webpage_url": item.get("webpage_url"),
                "formats": formats,
            })
    return {"videos": videos, "count": len(videos)}


def extract_video(url: str) -> dict:
    url = unquote(url).strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("Invalid URL: must start with http:// or https://")

    created = create_task(url)
    completed = poll_task(created)
    parsed = parse_result(completed)
    return {
        "success": parsed["count"] > 0,
        "task_id": created["id"],
        "source_url": url,
        "count": parsed["count"],
        "videos": parsed["videos"],
    }


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "name": "All-in-One Downloader API",
        "status": "online",
        "usage": {
            "GET /api?url=<video_url>": "Extract video information and download links",
            "POST /api JSON {\"url\": \"...\"}": "Same operation",
        },
    })


@app.route("/api", methods=["GET", "POST"])
def api():
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or request.form or {}
            target = data.get("url") if hasattr(data, "get") else None
        else:
            target = request.args.get("url")

        if not target:
            return jsonify({"success": False, "error": "Missing 'url' parameter"}), 400

        result = extract_video(target)
        return jsonify(result), (200 if result["success"] else 502)

    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400
    except (RuntimeError, TimeoutError) as exc:
        return jsonify({"success": False, "error": str(exc)}), 502
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "unknown"
        return jsonify({
            "success": False,
            "error": f"Upstream HTTP error ({status}): {exc}",
        }), 502
    except requests.RequestException as exc:
        return jsonify({"success": False, "error": f"Upstream connection error: {exc}"}), 502
    except Exception as exc:
        app.logger.exception("Unexpected API error")
        return jsonify({"success": False, "error": f"Internal server error: {exc}"}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
