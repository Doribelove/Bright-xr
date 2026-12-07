"""Review three saved camera images with a local Ollama vision model."""
import argparse
import base64
import http.client
import io
import json
import os
from pathlib import Path

from PIL import Image, ImageOps


def camera_panel(paths):
    panel = Image.new("RGB", (1440, 360), "black")
    for index, path in enumerate(paths):
        with Image.open(path) as source:
            view = ImageOps.contain(source.convert("RGB"), (480, 360))
        panel.paste(view, (index * 480 + (480 - view.width) // 2, (360 - view.height) // 2))
    data = io.BytesIO()
    panel.save(data, format="JPEG", quality=88)
    return base64.b64encode(data.getvalue()).decode("ascii")


def review(paths, model, port):
    prompt = (
        "这是同一时刻的主视角、左腕和右腕画面，从左到右排列。"
        "描述能看见的工件、夹持状态和遮挡。看不清时写未知。"
        "只描述这一帧，不推断动作历史或给出控制指令。"
    )
    payload = {"model": model, "stream": False, "messages": [
        {"role": "user", "content": prompt, "images": [camera_panel(paths)]}
    ]}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        conn.request("POST", "/api/chat", json.dumps(payload).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"Ollama HTTP {response.status}. Check the local service and installed model tag.")
        result = json.load(response)
        content = result["message"]["content"]
        if result.get("done") is not True or not isinstance(content, str) or not content.strip():
            raise ValueError("Incomplete Ollama response.")
        return content
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for view in ("head", "left", "right"):
        parser.add_argument(view, type=Path)
    args = parser.parse_args()
    try:
        port = int(os.getenv("BRIGHT_OLLAMA_PORT") or 11434)
        if not 1 <= port <= 65535:
            raise ValueError("BRIGHT_OLLAMA_PORT must be in the range 1..65535.")
        model = os.getenv("BRIGHT_QWEN_MODEL") or "qwen2.5vl:3b"
        print(review([args.head, args.left, args.right], model, port))
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        parser.exit(1, f"Review failed: {exc}\n")


if __name__ == "__main__":
    main()
