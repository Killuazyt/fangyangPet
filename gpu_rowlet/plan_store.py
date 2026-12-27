"""Private, atomic, per-config storage for explicitly saved training plans.

Never read commands from the public/importable connection configuration.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .plans import MAX_PLANS, Plan, TrainingSpec


MAGIC = b"FANGYANG-PLAN-1\n"
LIMIT = 10 * 1024 * 1024


def _dpapi(data: bytes, context: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise OSError("本机不支持 Windows 用户数据保护。")
    import ctypes as ct
    from ctypes import wintypes as wt

    class Blob(ct.Structure):
        _fields_ = [("n", wt.DWORD), ("buf", ct.POINTER(ct.c_ubyte))]

        @classmethod
        def of(cls, raw):
            return cls(len(raw), (ct.c_ubyte * len(raw)).from_buffer_copy(raw))

    crypt = ct.WinDLL("crypt32", use_last_error=True)
    release = ct.WinDLL("kernel32", use_last_error=True).LocalFree
    release.argtypes = [ct.c_void_p]
    release.restype = ct.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    ptr = ct.POINTER(Blob)
    fn.argtypes = [ptr, ct.c_void_p, ptr, ct.c_void_p, ct.c_void_p, wt.DWORD, ptr]
    fn.restype = wt.BOOL
    source, extra, output = Blob.of(data), Blob.of(context), Blob()
    # User scope only. Disallow UI when running unattended at sign-in.
    if not fn(ct.byref(source), None, ct.byref(extra), None, None, 0x1, ct.byref(output)):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(output.buf, output.n)
    finally:
        if decrypt:
            ct.memset(output.buf, 0, output.n)
        release(output.buf)


class PlanStore:
    """A queue cannot silently be moved to another account/config path."""

    def __init__(self, config_path: Path):
        path = Path(config_path).resolve()
        self.path = path.with_name(path.name + ".queue")
        self.context = MAGIC + os.path.normcase(str(path)).encode("utf-8")

    def load(self) -> list[Plan]:
        try:
            with self.path.open("rb") as file:
                blob = file.read(LIMIT + 1)
        except FileNotFoundError:
            return []
        if not blob.startswith(MAGIC) or len(blob) > LIMIT:
            raise ValueError("等待队列格式错误")
        data = json.loads(_dpapi(blob[len(MAGIC) :], self.context, decrypt=True).decode("utf-8"))
        if not isinstance(data, list) or len(data) > MAX_PLANS:
            raise ValueError("等待队列内容无效")
        result = []
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("spec"), dict):
                raise ValueError("等待任务格式无效")
            item["spec"] = TrainingSpec(**item["spec"])
            result.append(Plan(**item))
        if len({p.request_id for p in result}) != len(result):
            raise ValueError("队列含重复编号")
        return result

    def save(self, plans: list[Plan]):
        if len(plans) > MAX_PLANS:
            raise ValueError("等待队列已满，请先清理历史任务。")
        payload = json.dumps([asdict(p) for p in plans], ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        encrypted = MAGIC + _dpapi(payload, self.context, decrypt=False)
        if len(encrypted) > LIMIT:
            raise ValueError("等待队列过大")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = NamedTemporaryFile("wb", suffix=".qtmp", dir=self.path.parent, delete=False)
        name = Path(tmp.name)
        try:
            with tmp:
                tmp.write(encrypted)
                tmp.flush()
                os.fsync(tmp.fileno())
            name.replace(self.path)
        finally:
            name.unlink(missing_ok=True)


class DemoStore:
    """Explicitly isolated. Demo plans disappear with the dashboard."""

    def load(self):
        return []

    def save(self, plans):
        pass
