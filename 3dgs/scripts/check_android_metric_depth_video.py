"""Compare fixed-size FP32 and mobile-export depth on RGB frames, without any network."""
import argparse
import time

import cv2
import numpy as np
import onnxruntime as ort


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("video")
    arg.add_argument("fp32")
    arg.add_argument("mobile")
    args = arg.parse_args()
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 2
    settings.inter_op_num_threads = 1
    settings.add_session_config_entry("session.intra_op.allow_spinning", "0")
    fp = ort.InferenceSession(args.fp32, sess_options=settings, providers=["CPUExecutionProvider"])
    mobile = ort.InferenceSession(args.mobile, sess_options=settings, providers=["CPUExecutionProvider"])
    cap = cv2.VideoCapture(args.video)
    assert cap.isOpened(), "Unable to read a sample video"
    measurements = []
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
    for sample in np.linspace(0.12, 0.88, 12):
        cap.set(cv2.CAP_PROP_POS_MSEC, total / fps * sample * 1000)
        ok, frame = cap.read()
        assert ok
        h, w = frame.shape[:2]
        scale = min(336 / w, 252 / h)
        width, height = round(w * scale), round(h * scale)
        image = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
        x, y = (336 - width) // 2, (252 - height) // 2
        padded = cv2.copyMakeBorder(image, y, 252 - height - y, x, 336 - width - x, cv2.BORDER_REPLICATE)
        rgb = padded[:, :, ::-1].astype(np.float32) / 255
        rgb -= np.array([0.485, 0.456, 0.406], dtype=np.float32)
        rgb /= np.array([0.229, 0.224, 0.225], dtype=np.float32)
        feed = {"rgb": np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])}
        expected = fp.run(None, feed)[0][0, y:y + height, x:x + width]
        start = time.perf_counter()
        depth = mobile.run(None, feed)[0][0, y:y + height, x:x + width]
        latency = (time.perf_counter() - start) * 1e3
        assert np.isfinite(depth).all() and depth.min() > 0 and depth.max() < 20
        rel = np.abs(expected - depth) / np.maximum(0.1, expected)
        measurements.append((np.median(rel), np.percentile(rel, 95), latency, np.median(depth)))
    cap.release()
    data = np.array(measurements)
    print(f"frames={len(data)} median_relative_difference={np.median(data[:, 0]):.4f} "
          f"max_frame_p95_relative_difference={data[:, 1].max():.4f} "
          f"desktop_cpu_p50_ms={np.median(data[:, 2]):.1f} "
          f"frame_median_depth_metres={data[:, 3].min():.2f}–{data[:, 3].max():.2f}")
    assert data[:, 1].max() < 0.12, "Export differs too much from FP32"


if __name__ == "__main__":
    main()
