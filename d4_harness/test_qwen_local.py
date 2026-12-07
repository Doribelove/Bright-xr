import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from qwen_local import review


class LocalReviewTests(unittest.TestCase):
    def test_three_views_keep_order_and_use_only_local_service(self):
        with TemporaryDirectory() as directory, patch("qwen_local.http.client.HTTPConnection") as connection:
            paths = []
            for name, color in zip(("head", "left", "right"), ("red", "green", "blue")):
                path = Path(directory) / f"{name}.jpg"
                Image.new("RGB", (160, 120), color).save(path)
                paths.append(path)
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"message":{"content":"visible"},"done":true}'

            self.assertEqual(review(paths, "qwen2.5vl:3b", 11434), "visible")
            connection.assert_called_once_with("127.0.0.1", 11434, timeout=120)
            method, route, body, headers = client.request.call_args.args
            self.assertEqual((method, route), ("POST", "/api/chat"))
            self.assertEqual(headers["Content-Type"], "application/json")
            payload = json.loads(body)
            self.assertEqual(payload["model"], "qwen2.5vl:3b")
            self.assertFalse(payload["stream"])
            encoded, = payload["messages"][0]["images"]
            with Image.open(io.BytesIO(base64.b64decode(encoded))) as panel:
                self.assertEqual(panel.size, (1440, 360))
                for channel, x in enumerate((240, 720, 1200)):
                    rgb = panel.getpixel((x, 180))
                    self.assertEqual(rgb.index(max(rgb)), channel)
            client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
