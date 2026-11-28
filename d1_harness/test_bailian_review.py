from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import bailian_review as review


class BailianReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.at = datetime.fromtimestamp(1000, timezone.utc).isoformat()
        _, jpeg = cv2.imencode(".jpg", np.zeros((30,40,3), np.uint8))
        self.rows = []
        for i, lane in enumerate(review.CAMERAS):
            name = f"{lane}-1000-1.jpg"
            (self.root/name).write_bytes(jpeg.tobytes())
            self.rows.append({"stream":lane,"sourceStamp":{"sec":1000,"nanosec":i*10_000_000},
                              "sourceFresh":True,"sourceAgeMs":100,"cameraEpoch":1,"file":name})
        self.index()

    def index(self):
        (self.root/"samples.jsonl").write_text("\n".join(map(json.dumps,self.rows)),encoding="utf-8")

    def test_preview_and_other_cases_never_call_cloud(self):
        with patch.object(review, "build_opener") as network:
            for case in (4,6):
                self.assertEqual(review.review(case,self.root,self.at)["mode"], "preview")
            for case in (1,2,3,5):
                with self.assertRaises(review.ReviewError):
                    review.review(case,self.root,self.at,True)
            network.assert_not_called()

    def test_source_time_staleness_and_path_protection(self):
        for changes in ({"sourceStamp":{"sec":1000,"nanosec":90_000_000}},
                        {"sourceFresh":False},{"sourceAgeMs":3000},{"cameraEpoch":2},
                        {"file":"../right-1000-1.jpg"}):
            with self.subTest(changes=changes), patch.dict(self.rows[2],changes):
                self.index()
                with self.assertRaises(review.ReviewError):
                    review.pick_frames(self.root,self.at)

    def test_endpoint_and_response(self):
        obs = {"yellow":dict.fromkeys(review.COLORS,0),"mint":dict.fromkeys(review.COLORS),
               "left_grip":"empty","right_grip":"unknown","mint_in_box":"outside","mint_released":None,
               "evidence":dict.fromkeys(review.CAMERAS,"可见碗沿，夹持区域有遮挡")}
        raw = {"choices":[{"finish_reason":"stop","message":{"content":json.dumps(obs)}}]}
        env = {"AGENT_MODEL":"qwen3.8-flash","AGENT_API_KEY":"example-private-value",
               "AGENT_CHAT_URL":"https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"}
        with patch.dict(os.environ,env), patch.object(review,"build_opener") as builder:
            with patch.dict(os.environ,{"AGENT_CHAT_URL":env["AGENT_CHAT_URL"]+"?dest=other"}):
                with self.assertRaises(review.ReviewError):
                    review.review(4,self.root,self.at,True)
                builder.assert_not_called()
            builder.return_value.open.return_value = io.BytesIO(json.dumps(raw).encode())
            report = review.review(6,self.root,self.at,True)
            req = builder.return_value.open.call_args.args[0]
            body = json.loads(req.data)
            self.assertEqual(sum(b["type"]=="image_url" for b in body["messages"][0]["content"]),3)
            self.assertNotIn(env["AGENT_API_KEY"],json.dumps(report))
            self.assertEqual(report["observation"]["mint"]["blue"], None)
            with self.assertRaises(review.ReviewError):
                review.validate(dict(obs,yellow={"red":True}))


if __name__ == "__main__":
    unittest.main()
