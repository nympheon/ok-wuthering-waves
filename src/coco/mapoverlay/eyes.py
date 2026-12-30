"""用 Windows 自带的窗口截图(Windows.Graphics.Capture)连着看游戏画面: 比从桌面上拷快得多, 每张带准确的时刻, 也截不到自己画的东西。"""
import ctypes
import threading
import traceback
from ctypes import wintypes

import numpy as np

from .grab import user32

GAP = 1 / 30  # 隔这么久看一张


class Eyes(threading.Thread):
    """see(画面 BGRA, 只在这次调用里能用; 这一张的时刻, 和 time.perf_counter 是同一个钟) 在这个线程里叫。"""

    def __init__(self, hwnd, see):
        super().__init__(name='map-overlay-eyes', daemon=True)
        self._hwnd, self._see = hwnd, see
        self._stopping, self._arrived = False, threading.Event()
        self.error = ''

    def stop(self):
        self._stopping = True
        self._arrived.set()
        if self.is_alive():
            self.join(1)

    def run(self):
        try:
            self._run()
        except Exception:  # 老系统没有、窗口关了: 光标不显示, 别的照常
            self.error = traceback.format_exc()

    def _run(self):
        from ok.capture.windows import d3d11
        from ok.rotypes import IInspectable
        from ok.rotypes.roapi import GetActivationFactory
        from ok.rotypes.Windows.Foundation import TypedEventHandler
        from ok.rotypes.Windows.Graphics.Capture import (Direct3D11CaptureFramePool, IGraphicsCaptureItem,
                                                         IGraphicsCaptureItemInterop)
        from ok.rotypes.Windows.Graphics.DirectX import DirectXPixelFormat
        from ok.rotypes.Windows.Graphics.DirectX.Direct3D11 import (CreateDirect3D11DeviceFromDXGIDevice,
                                                                    IDirect3DDxgiInterfaceAccess)
        device, context = d3d11.ID3D11Device(), d3d11.ID3D11DeviceContext()
        d3d11.D3D11CreateDevice(None, d3d11.D3D_DRIVER_TYPE_HARDWARE, None, d3d11.D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                                None, 0, d3d11.D3D11_SDK_VERSION, ctypes.byref(device), None, ctypes.byref(context))
        factory = GetActivationFactory('Windows.Graphics.Capture.GraphicsCaptureItem')
        item = factory.astype(IGraphicsCaptureItemInterop).CreateForWindow(self._hwnd, IGraphicsCaptureItem.GUID)
        size = item.Size
        pool = Direct3D11CaptureFramePool.CreateFreeThreaded(
            CreateDirect3D11DeviceFromDXGIDevice(device), DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, size)
        arrived = TypedEventHandler(Direct3D11CaptureFramePool, IInspectable).delegate(lambda *_: self._arrived.set())
        pool.add_FrameArrived(arrived)
        session = pool.CreateCaptureSession(item)
        session.IsCursorCaptureEnabled = False
        try:
            session.IsBorderRequired = False
        except Exception:  # Win10 没有这一项, 会有一圈黄边
            pass
        copy, last = None, 0
        session.StartCapture()
        try:
            while not self._stopping and user32.GetForegroundWindow() == self._hwnd:
                if not self._arrived.wait(.2):
                    continue
                self._arrived.clear()
                frame = None
                while newer := pool.TryGetNextFrame():
                    if frame:
                        frame.Close()
                    frame = newer
                if not frame:
                    continue
                try:
                    now = frame.ContentSize
                    if (now.Width, now.Height) != (size.Width, size.Height):
                        raise OSError('窗口大小变了')  # aim 会重新开一个
                    when = frame.SystemRelativeTime / 1e7
                    if when - last < GAP * .8:
                        continue
                    last = when
                    texture = frame.Surface.astype(IDirect3DDxgiInterfaceAccess).GetInterface(
                        d3d11.ID3D11Texture2D.GUID).astype(d3d11.ID3D11Texture2D)
                    if copy is None:
                        about = texture.GetDesc()
                        about.Usage, about.CPUAccessFlags = d3d11.D3D11_USAGE_STAGING, d3d11.D3D11_CPU_ACCESS_READ
                        about.BindFlags = about.MiscFlags = 0
                        copy = device.CreateTexture2D(ctypes.byref(about), None)
                    context.CopyResource(copy, texture)
                    texture.Release()
                    mapped = context.Map(copy, 0, d3d11.D3D11_MAP_READ, 0)
                    try:
                        pixels = np.ctypeslib.as_array(ctypes.cast(mapped.pData, ctypes.POINTER(ctypes.c_ubyte)),
                                                       (size.Height, mapped.RowPitch // 4, 4))
                        self._see(self._inside(pixels, size), when)
                    finally:
                        context.Unmap(copy, 0)
                finally:
                    frame.Close()
        finally:
            session.Close()
            pool.Close()

    def _inside(self, pixels, size):
        """去掉标题栏和边框。"""
        rect = wintypes.RECT()
        user32.GetClientRect(self._hwnd, ctypes.byref(rect))
        side = (size.Width - rect.right) // 2
        top = size.Height - rect.bottom - side
        return pixels[top:top + rect.bottom, side:side + rect.right]
