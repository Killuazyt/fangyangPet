"""Read Windows Core Audio session state, never open an audio stream.

This module is loaded only on Windows, on a worker and only when a meeting
client is running. COM interface slots follow mmdeviceapi.h and audiopolicy.h.
Each acquired interface is released on the same thread, including early returns.
"""

from __future__ import annotations

from contextlib import contextmanager, suppress
import ctypes as ct
from ctypes import byref, c_uint, c_void_p
from uuid import UUID

from .activity import MEETING_ONLY


def _guid(value):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


_ENUMERATOR = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_ENUMERATOR = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_MANAGER = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
_IID_CONTROL = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
_UINT = ct.POINTER(c_uint)
_PTR = ct.POINTER(c_void_p)
_INPROC = 1
_CAPTURE, _RENDER = 1, 0
_ACTIVE = 1
_ole = ct.WinDLL("ole32")
_ole.CoInitializeEx.argtypes = (c_void_p, c_uint)
_ole.CoInitializeEx.restype = ct.c_long
_ole.CoUninitialize.argtypes = ()
_ole.CoUninitialize.restype = None
_ole.CoCreateInstance.argtypes = (c_void_p, c_void_p, c_uint, c_void_p, _PTR)
_ole.CoCreateInstance.restype = ct.c_long


def _call(ptr, slot, types=(), *args):
    table = ct.cast(ptr, ct.POINTER(_PTR)).contents
    method = ct.WINFUNCTYPE(ct.c_long, c_void_p, *types)(table[slot])
    code = method(ptr, *args)
    if code < 0:
        raise OSError(f"Windows audio session is unavailable (0x{code & 0xffffffff:08x})")


@contextmanager
def _interface(obj=None, slot=None, types=(), *args):
    ptr = c_void_p()
    if obj is None:
        if _ole.CoCreateInstance(_ENUMERATOR, None, _INPROC, _IID_ENUMERATOR, byref(ptr)) < 0:
            raise OSError("Windows audio service is unavailable")
    else:
        _call(obj, slot, (*types, _PTR), *args, byref(ptr))
    if not ptr:
        raise OSError("No session interface")
    try:
        yield ptr
    finally:
        _call(ptr, 2)  # IUnknown::Release


def _number(obj, slot):
    value = c_uint()
    _call(obj, slot, (_UINT,), byref(value))
    return value.value


def _on_device(device, clients):
    # IMMDevice::Activate -> IAudioSessionManager2::GetSessionEnumerator.
    with _interface(device, 3, (c_void_p, c_uint, c_void_p), _IID_MANAGER, _INPROC, None) as manager:
        with _interface(manager, 5) as sessions:
            for i in range(_number(sessions, 3)):
                with suppress(OSError), _interface(sessions, 4, (c_uint,), i) as control:
                    if _number(control, 3) != _ACTIVE:  # IAudioSessionControl::GetState
                        continue
                    with _interface(control, 0, (c_void_p,), _IID_CONTROL) as extended:
                        name = clients.get(_number(extended, 14))  # IAudioSessionControl2::GetProcessId
                        if name:
                            return name
    return ""


def active_call(clients: dict[int, str]) -> str:
    if not clients or _ole.CoInitializeEx(None, 0) < 0:
        return ""
    try:
        with suppress(OSError), _interface() as devices:
            # Chat clients also play short notification sounds. Only consider
            # their active input sessions. Dedicated meeting apps can be muted.
            for flow in (_CAPTURE, _RENDER):
                candidates = (
                    clients
                    if flow == _CAPTURE
                    else {pid: name for pid, name in clients.items() if name in MEETING_ONLY}
                )
                if not candidates:
                    continue
                with suppress(OSError), _interface(devices, 3, (c_uint, c_uint), flow, _ACTIVE) as endpoints:
                    for i in range(_number(endpoints, 3)):
                        with suppress(OSError), _interface(endpoints, 4, (c_uint,), i) as device:
                            result = _on_device(device, candidates)
                            if result:
                                return result
        return ""
    finally:
        _ole.CoUninitialize()
