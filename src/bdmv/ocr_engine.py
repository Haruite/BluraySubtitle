"""CPU inference for the two PP-OCRv6 small models supplied with the application."""

import math
from pathlib import Path

import cv2
import numpy as np

from src.core.app_config import MIN_OCR_CONFIDENCE


def _alphabet(model):
    # RapidOCR embeds a newline-separated CTC dictionary in an ONNX metadata
    # string. Read the length-delimited field without loading a second runtime.
    key = b"\x0a\x09character\x12"
    pos = model.rindex(key) + len(key)
    size = 0
    for shift in range(0, 35, 7):
        value = model[pos]
        pos += 1
        size |= (value & 127) << shift
        if value < 128:
            break
    if not size or pos + size > len(model):
        raise ValueError("Invalid PP-OCR dictionary")
    return ["", *model[pos:pos + size].decode("utf-8").split("\n"), " "]


def _regions(probabilities, width, height):
    # DB outputs a shrunken mask. Restore each text rectangle by expanding
    # its four sides in proportion to its area divided by its perimeter.
    mask = cv2.dilate((probabilities > .3).astype(np.uint8), np.ones((2, 2), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    scale = np.array([width / mask.shape[1], height / mask.shape[0]])
    for contour in contours[:1000]:
        center, (w, h), angle = cv2.minAreaRect(contour)
        if min(w, h) < 3:
            continue
        x, y, dx, dy = cv2.boundingRect(contour)
        if probabilities[y:y + dy, x:x + dx].mean() < .5:
            continue
        margin = round(1.6 * w * h / (w + h) / 2)
        points = cv2.boxPoints((center, (w + 2 * margin, h + 2 * margin), angle))
        points = np.clip(np.rint(points * scale), (0, 0), (width - 1, height - 1)).astype(np.float32)
        left, right = np.split(points[points[:, 0].argsort()], 2)
        top_left, bottom_left = left[left[:, 1].argsort()]
        top_right, bottom_right = right[right[:, 1].argsort()]
        yield np.array([top_left, top_right, bottom_right, bottom_left])


class MenuReader:
    def __init__(self, folder: Path):
        cv2.setNumThreads(min(4, max(1, cv2.getNumThreads())))
        # Loading bytes also supports non-ASCII installation paths on Windows.
        self.detector = cv2.dnn.readNetFromONNX(np.fromfile(folder / "PP-OCRv6_det_small.onnx", np.uint8))
        model = (folder / "PP-OCRv6_rec_small.onnx").read_bytes()
        self.alphabet = _alphabet(model)
        self.reader = cv2.dnn.readNetFromONNX(np.frombuffer(model, np.uint8))

    def _locate(self, image):
        h, w = image.shape[:2]
        scale = min(1., 1664 / max(h, w))
        size = tuple(max(32, round(int(side * scale) / 32) * 32) for side in (w, h))
        self.detector.setInput(cv2.dnn.blobFromImage(image, 1 / 127.5, size, (127.5,) * 3))
        for box in _regions(self.detector.forward()[0, 0], w, h):
            width = int(np.linalg.norm(box[1] - box[0]))
            height = int(np.linalg.norm(box[3] - box[0]))
            if min(width, height) < 4 or height > width * 1.5:
                continue
            destination = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
            transform = cv2.getPerspectiveTransform(box, destination)
            crop = cv2.warpPerspective(image, transform, (width, height), flags=cv2.INTER_CUBIC,
                                       borderMode=cv2.BORDER_REPLICATE)
            yield box.astype(int), crop

    def read(self, image, check_canceled=None, *, single_line=False):
        h, w = image.shape[:2]
        pad = 0
        if single_line:
            # A short caption can be below the detector's minimum text size.
            regions = [(np.array([[0, 0], [w, h]]), image)]
        else:
            if h <= 30 or w > h * 8:
                pad = max(30, w // 8) - h // 2
                image = cv2.copyMakeBorder(image, pad, pad, 0, 0, cv2.BORDER_CONSTANT)
            regions = sorted(self._locate(image), key=lambda r: r[1].shape[1] / r[1].shape[0])
        lines = []
        for start in range(0, len(regions), 6):
            if check_canceled:
                check_canceled()
            batch = regions[start:start + 6]
            widths = [min(1664, math.ceil(48 * crop.shape[1] / crop.shape[0])) for _, crop in batch]
            padded = max(320, (max(widths) + 7) // 8 * 8)
            values = np.zeros((len(batch), 3, 48, padded), dtype=np.float32)
            for i, ((_, crop), width) in enumerate(zip(batch, widths)):
                values[i, :, :, :width] = cv2.dnn.blobFromImage(crop, 1 / 127.5, (width, 48), (127.5,) * 3)[0]
            self.reader.setInput(values)
            for (box, _), scores in zip(batch, self.reader.forward(), strict=True):
                if scores.shape[1] != len(self.alphabet):
                    raise ValueError("PP-OCR dictionary size mismatch")
                # CTC blank separates repeated letters. Count each decoded character once.
                indices = scores.argmax(axis=1)
                keep = (indices != 0) & (indices != np.roll(indices, 1))
                keep[0] = indices[0] != 0
                if not keep.any():
                    continue
                text = "".join(self.alphabet[i] for i in indices[keep])
                confidence = float(scores[keep, indices[keep]].mean())
                x, y = box.min(axis=0)
                right, bottom = box.max(axis=0)
                if confidence >= MIN_OCR_CONFIDENCE / 100 and y - pad < h and bottom > pad:
                    lines.append((text, round(confidence, 4), int(x), max(0, int(y) - pad),
                                  int(right), min(h, int(bottom) - pad)))
        return sorted(lines, key=lambda line: (line[3], line[2]))
