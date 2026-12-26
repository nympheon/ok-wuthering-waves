"""Parallel color filtering for full-screen local 4K enemy health bars."""

from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from ok import Box, Logger, color_range_to_bound
from ok.device.capture_methods.base import BaseWindowsCaptureMethod

logger = Logger.get_logger(__name__)


class HealthBarDetector:
    """One executor thread owns the mask. Workers only write disjoint row ranges."""

    def __init__(self):
        self._workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='echo-health')
        self._mask = None
        self.stopped = False

    def stop(self):
        self.stopped = True
        self._workers.shutdown(wait=True)
        self._mask = None

    def mask(self, frame, color):
        """The returned mask is valid only until the next call."""
        if self._mask is None or self._mask.shape != frame.shape[:2]:
            self._mask = np.empty(frame.shape[:2], dtype=np.uint8)
        mask = self._mask
        lower, upper = color_range_to_bound(color)
        height = len(frame)
        jobs = []
        for index in range(4):
            rows = slice(height * index // 4, height * (index + 1) // 4)
            jobs.append(self._workers.submit(cv2.inRange, frame[rows], lower, upper, mask[rows]))
        for job in jobs:
            job.result()
        return mask

    def find(self, frame, color, min_width, min_height, max_height):
        # ok.util.color.find_color_rectangles takes pixels, not a precomputed mask.
        # Keep its full-image contour order and rectangle criteria after the join.
        mask = self.mask(frame, color)
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes = []
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if width >= min_width and min_height <= height <= max_height:
                roi = mask[y:y + height, x:x + width]
                fill = np.sum(roi == 255) / roi.size
                if fill >= 0.95:
                    boxes.append(Box(x, y, width, height, confidence=fill))
        return boxes


def local_health_bars(executor, frame, color, min_width, min_height, max_height, browser):
    """Return None to use the framework path on the very same frame."""
    if (not isinstance(getattr(executor, 'method', None), BaseWindowsCaptureMethod)
            or executor.is_executor_thread() is not True):
        return None
    detector = getattr(executor, '_health_bar_detector', None)
    if (browser or not isinstance(frame, np.ndarray) or frame.shape != (2160, 3840, 3)
            or frame.dtype != np.uint8 or not frame.flags.c_contiguous):
        if detector is not None:
            detector._mask = None
        return None
    try:
        if detector is None:
            detector = executor._health_bar_detector = HealthBarDetector()
            executor.exit_event.bind_stop(detector)
        if detector.stopped:
            return None
        return detector.find(frame, color, min_width, min_height, max_height)
    except Exception as error:
        # Join even the workers whose results weren't consumed before the failure.
        if detector is not None:
            detector.stop()
        logger.warning(f'并行检测血条失败，改用原图全屏检测：{error}')
        return None
