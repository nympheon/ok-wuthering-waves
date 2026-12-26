"""Local fixed-rate MP4 support for OpenCV builds with and without video I/O."""

import shutil
import subprocess

import cv2
import numpy as np


VIDEO_FPS = 12


def _ffmpeg(*args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL):
    executable = shutil.which('ffmpeg')
    if not executable:
        return None
    try:
        return subprocess.Popen(
            [executable, '-nostdin', '-loglevel', 'error', *args],
            stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except OSError:
        return None


def _finish(process):
    # The encoder needs EOF to write the MP4 index. The decoder can stop immediately.
    try:
        if process.stdin:
            process.stdin.close()
        else:
            process.stdout.close()
            process.terminate()
    except OSError:
        pass
    try:
        return process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait()


class _PipeWriter:
    def __init__(self, process):
        self.process = process

    def write(self, image):
        self.process.stdin.write(np.ascontiguousarray(image))

    def release(self):
        return _finish(self.process)


def open_writer(path, size):
    if callable(getattr(cv2, 'VideoWriter', None)) and hasattr(cv2, 'VideoWriter_fourcc'):
        try:
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'mp4v'), VIDEO_FPS, size)
            if writer.isOpened():
                return writer
            writer.release()
        except cv2.error:
            pass
    width, height = size
    process = _ffmpeg('-f', 'rawvideo', '-pix_fmt', 'bgr24', '-s', f'{width}x{height}',
                      '-framerate', str(VIDEO_FPS), '-i', 'pipe:0', '-threads', '2',
                      '-c:v', 'mpeg4', '-q:v', '3', '-pix_fmt', 'yuv420p', '-y', str(path),
                      stdin=subprocess.PIPE)
    return _PipeWriter(process) if process else None


class VideoReader:
    """Reuse one decoder for sequential frames. Only a seek restarts the FFmpeg pipe."""

    def __init__(self, path):
        self.path = path
        self.capture = None
        self.process = None
        if callable(getattr(cv2, 'VideoCapture', None)) and hasattr(cv2, 'CAP_PROP_POS_FRAMES'):
            try:
                capture = cv2.VideoCapture(str(path))
                if capture.isOpened():
                    self.capture = capture
                else:
                    capture.release()
            except cv2.error:
                pass

    def release(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        if self.process is not None:
            _finish(self.process)
            self.process = None

    def read(self, index, sequential):
        if self.capture is not None:
            if not sequential:
                self.capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, image = self.capture.read()
            return image if ok else None
        if not sequential:
            self.release()
        if self.process is None:
            self.process = _ffmpeg('-threads', '2', '-ss', str(index / VIDEO_FPS),
                                   '-protocol_whitelist', 'file,pipe', '-f', 'mov', '-i', str(self.path),
                                   '-an', '-c:v', 'bmp', '-pix_fmt', 'bgr24', '-f', 'image2pipe',
                                   'pipe:1', stdout=subprocess.PIPE)
            if self.process is None:
                return None
        # BMP includes a frame length, so old recordings need no separate width/height probe.
        pipe = self.process.stdout
        header = pipe.read(6)
        if len(header) != 6 or not header.startswith(b'BM'):
            return None
        size = int.from_bytes(header[2:], 'little')
        frame = bytearray(size)
        frame[:6] = header
        if pipe.readinto(memoryview(frame)[6:]) != size - 6:
            return None
        return cv2.imdecode(np.frombuffer(frame, np.uint8), cv2.IMREAD_COLOR)
