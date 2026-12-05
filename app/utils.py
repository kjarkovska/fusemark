import os
import shutil
import sys


def ffmpeg_exe() -> str:
    """Return the correct ffmpeg executable path for the current runtime."""
    if getattr(sys, 'frozen', False):
        return os.path.join(os.path.dirname(sys.executable), "ffmpeg.exe")
    return "ffmpeg"


def ffmpeg_available() -> bool:
    """Return True if the ffmpeg binary can be located for the current runtime.

    Used for a clear startup warning — without ffmpeg, recording and audio
    import fail deep inside a subprocess with a confusing error.
    """
    exe = ffmpeg_exe()
    if os.path.isabs(exe):  # packaged build: ffmpeg.exe next to the executable
        return os.path.isfile(exe)
    return shutil.which(exe) is not None  # dev: resolve via PATH


def send_to_recycle_bin(path: str) -> None:
    """Move a file to the Windows Recycle Bin (restorable), not delete it.

    Uses the shell's SHFileOperationW with FOF_ALLOWUNDO via ctypes — no
    extra dependency. Silent: no confirmation dialog, no progress UI, no
    error popups. Raises OSError if the file could not be recycled.
    """
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    full = os.path.abspath(path)
    if not os.path.isfile(full):
        raise FileNotFoundError(full)
    op = SHFILEOPSTRUCTW(
        wFunc=FO_DELETE,
        pFrom=full + "\0",  # the API wants a double-NUL-terminated list
        fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI,
    )
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted or os.path.exists(full):
        raise OSError(f"Could not move {full} to the Recycle Bin (code {result})")
