"""Windows user-bound encryption; no plaintext fallback."""
import ctypes
import json
import os
from pathlib import Path
import tempfile
from ctypes import wintypes


class SecretError(Exception):
    pass


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def crypt(data: bytes, *, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise SecretError("此版本使用 Windows DPAPI，请在 Windows 下运行。")
    source_buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    library = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = library.CryptUnprotectData if decrypt else library.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                          ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise SecretError("凭据加密/解密失败（Windows 错误码 " + str(ctypes.get_last_error()) +
                          "），请使用配置时的 Windows 用户和计算机。")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


def atomic_write(path: Path, content: bytes, *, overwrite: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and path.exists():
        # 部分文件系统把硬链接冲突报成其他错误码，这里先显式判定。
        raise FileExistsError(str(path))
    descriptor, temporary = tempfile.mkstemp(prefix=".gettoken-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        if overwrite:
            os.replace(temporary, path)
        else:
            # Atomic, no-clobber creation; Windows rename never replaces a target.
            os.link(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save_secret(path: Path, value: dict) -> None:
    atomic_write(path, crypt(json.dumps(value, ensure_ascii=False).encode("utf-8")))


def load_secret(path: Path) -> dict:
    try:
        value = json.loads(crypt(path.read_bytes(), decrypt=True))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, OSError) as error:
        raise SecretError("无法读取本地凭据，请重新 configure 或 login。") from error


class ProfileLock:
    """OS-held byte lock: automatically released even after a process crash."""
    def __init__(self, path: Path):
        self.path = path
        self.stream = None

    def __enter__(self):
        import msvcrt
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        self.stream.seek(0, 2)
        if self.stream.tell() == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.stream.close()
            raise SecretError("此账号已被另一进程使用，请先关闭对应程序。") from None
        return self

    def __exit__(self, *args):
        import msvcrt
        self.stream.seek(0)
        msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
        self.stream.close()
