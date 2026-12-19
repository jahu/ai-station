"""These tests do not start WSL, Docker, access a GPU or download any files."""

import json
import runpy
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
probe = runpy.run_path(str(HERE / "cuda.py"))
A = "GPU-12345678-abcd-abcd-abcd-0123456789ab"
B = "GPU-01234567-abcd-abcd-abcd-0123456789ab"
LOG = "info - CUDA0   : NVIDIA\noffloaded 29/29 layers to GPU\n CUDA0 model buffer size = 604.15 MiB"
REPLY = {"choices": [{"finish_reason": "stop", "message": {"content": "Answer is 42."}}]}


class CudaTests(unittest.TestCase):
    def test_device(self):
        self.assertEqual(probe["choose_device"](f"{A}, 2301\n{B}, 4500"), B)
        for text in ["", f"{A}, 2001", f"{B}, N/A", "0, 9000"]:
            with self.assertRaises(ValueError):
                probe["choose_device"](text)

    def test_incomplete(self):
        self.assertEqual(probe["verify"](LOG, REPLY)["layers"], 29)
        for bad in ["", LOG.replace("29/29", "28/29"), LOG.replace("604", "0"), LOG + "\n - CUDA1 : NVIDIA"]:
            with self.assertRaises(ValueError):
                probe["verify"](bad, REPLY)
        for finish, answer in [("length", "42"), ("stop", "420")]:
            with self.assertRaises(ValueError):
                probe["verify"](LOG, {"choices": [{"finish_reason": finish, "message": {"content": answer}}]})

    def test_fixture(self):
        root = HERE.parents[1]
        model = json.loads((root / "packaging/macos/inference-fixture.json").read_text())["model"]
        self.assertEqual(
            (model["sha256"], model["size_bytes"], model["url"]),
            (probe["DIGEST"], probe["SIZE"], probe["MODEL"]),
        )
        self.assertIn(probe["IMAGE"], (root / "host-runner/ai_station_runner/runtime_setup.py").read_text())
        (HERE / "cuda.py").read_text(encoding="ascii")


if __name__ == "__main__":
    unittest.main()
