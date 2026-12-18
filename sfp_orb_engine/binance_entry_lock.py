"""Cross-process serialization and account-capacity checks for Binance entries."""
from __future__ import annotations

import ctypes
import os
import tempfile
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

_MUTEX_NAME = "Local\\Begonya00_Trawma_Binance_Entry_Lock_v1"


@contextmanager
def binance_entry_lock(timeout_seconds: int = 30):
    """Serialize live entries from Begonya and Trawma within the Windows session."""
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel.WaitForSingleObject.restype = ctypes.c_uint32
        kernel.ReleaseMutex.argtypes = (ctypes.c_void_p,)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.CreateMutexW(None, False, _MUTEX_NAME)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        acquired = False
        try:
            result = kernel.WaitForSingleObject(handle, max(1, int(timeout_seconds)) * 1000)
            if result not in (0x00000000, 0x00000080):  # WAIT_OBJECT_0 / WAIT_ABANDONED
                raise TimeoutError("Timed out waiting for the shared Binance entry lock")
            acquired = True
            yield
        finally:
            if acquired:
                kernel.ReleaseMutex(handle)
            kernel.CloseHandle(handle)
        return

    import fcntl

    lock_path = Path(tempfile.gettempdir()) / "begonya00_trawma_binance_entry.lock"
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def serialize_binance_entry(method):
    """Decorator applying the shared entry lock to a Binance order routine."""
    @wraps(method)
    def wrapped(*args, **kwargs):
        with binance_entry_lock():
            return method(*args, **kwargs)
    return wrapped


def check_binance_entry_capacity(executor, symbol: str, max_positions: int):
    """Fail closed on unreadable account state, occupied symbols, or a full slot cap."""
    if not (getattr(executor, "live_trading", False) and executor.is_configured()):
        return {"status": "ACCOUNT_STATE_UNVERIFIED", "reason": "Live Binance account is not configured."}

    positions = executor._request("GET", "/fapi/v2/positionRisk", signed=True)
    orders = executor._request("GET", "/fapi/v1/openOrders", signed=True)
    if not isinstance(positions, list) or not isinstance(orders, list):
        return {"status": "ACCOUNT_STATE_UNVERIFIED", "reason": "Could not read Binance positions and open orders."}

    active_symbols = {
        str(row.get("symbol", "")).upper()
        for row in positions
        if abs(float(row.get("positionAmt") or 0.0)) > 1e-8
    }
    pending_symbols = {
        str(row.get("symbol", "")).upper()
        for row in orders
        if str(row.get("reduceOnly", "false")).lower() != "true"
        and str(row.get("closePosition", "false")).lower() != "true"
    }
    occupied = active_symbols | pending_symbols
    symbol = str(symbol or "").upper()
    if symbol in occupied:
        return {"status": "SYMBOL_ALREADY_EXPOSED", "reason": f"{symbol} already has an exchange position or entry order."}
    if max_positions > 0 and len(occupied) >= max_positions:
        return {
            "status": "ACCOUNT_POSITION_CAP",
            "reason": f"The shared Binance account already uses {len(occupied)}/{max_positions} position slots.",
        }
    return None
