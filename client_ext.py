"""Windows x64 local controller for the separately built Hoshimi-EXT DLL.

Run with -B. This tool neither starts the server nor opens account saves.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
import uuid

TOLUA_SHA256 = "73e66dae0933855d9fa17649b464c20243406dff9dc914b784ab8fee8c7d587b"
HEADER = struct.Struct("<IHHQ")
INVALID_HANDLE = c.c_void_p(-1).value


class NativeProtocolError(ValueError):
    """Identify malformed native data separately from pipe or disk failures."""


class LogError(OSError):
    """Keep persistence failures from being classified as transport closure."""


class ClientExitedError(ProcessLookupError):
    """Report the observed process code without inferring a native crash."""

    def __init__(self, info):
        """Retain the actual signaled-process observation for the session result."""
        self.info = info
        super().__init__(f"客户端已退出（退出码 {info['exit_code']}，{info['exit_code_hex']}）")


class CaptureCancelledError(InterruptedError):
    """Stop a controller worker when its owning server shuts down."""


def check_cancel(cancel):
    """Observe server cancellation before launching or entering another startup stage."""
    if cancel is not None and cancel.is_set():
        raise CaptureCancelledError("采集接入已取消；已启动的客户端继续运行")


def failure_kind(error):
    """Classify only concrete pipe closure as disconnection; preserve protocol and file failures."""
    if isinstance(error, LogError):
        return "log_error"
    if isinstance(error, ClientExitedError):
        return "target_exit"
    if isinstance(error, (NativeProtocolError, UnicodeError, json.JSONDecodeError)):
        return "protocol_error"
    if isinstance(error, (KeyboardInterrupt, CaptureCancelledError)):
        return "interrupt"
    if getattr(error, "winerror", None) in (109, 232, 233) or type(error) is ConnectionError:
        return "pipe_disconnected"
    return "controller_error"


def unsigned_counter(value):
    """Validate a JSON uint64 without accepting booleans as Python integers."""
    return type(value) is int and 0 <= value <= 0xffffffffffffffff


def validate_status(payload):
    """Require explicit typed native state fields, keeping missing counters distinct from zero."""
    if type(payload.get("capturing")) is not bool or not unsigned_counter(payload.get("queued")) or payload["queued"] > 0xffffffff or not unsigned_counter(payload.get("last_sequence")) or not unsigned_counter(payload.get("dropped_total")):
        raise NativeProtocolError("DLL 状态缺少有效字段")
    return payload


def validate_native_log(payload):
    """Validate the new source boundary without replacing undecodable prefixes with guessed text."""
    source, encoding = payload.get("source"), payload.get("encoding")
    code_page, copied = payload.get("code_page"), payload.get("copied_length")
    if payload.get("origin", "target") not in ("target", "collector_probe"):
        raise NativeProtocolError("原生输出的来源标记无效")
    if type(code_page) is not int or type(copied) is not int:
        raise NativeProtocolError("原生输出的代码页或字节数无效")
    ansi = source == "OutputDebugStringA" and encoding == "windows-ansi" and 0 < code_page <= 65535
    wide = source == "OutputDebugStringW" and encoding == "utf-16le" and code_page == 1200 and copied % 2 == 0
    if not (ansi or wide) or not 0 < copied <= 1024 or type(payload.get("truncated")) is not bool or (payload.get("text") is None) == (payload.get("bytes_base64") is None):
        raise NativeProtocolError("原生输出缺少有效来源、编码或文本前缀")
    if payload.get("bytes_base64") is not None:
        try:
            raw = base64.b64decode(payload["bytes_base64"], validate=True)
        except ValueError as error:
            raise NativeProtocolError("原生输出的 Base64 前缀无效") from error
        if len(raw) != copied:
            raise NativeProtocolError("原生输出的 Base64 前缀长度无效")


class CaptureStats:
    """Retain durable counters and at most 128 distinct Lua error groups, owned by the reader."""

    def __init__(self):
        """Represent unobserved native counters with null until a valid start reply arrives."""
        self.events, self.sequence, self.dropped = 0, None, None
        self.groups, self.keys, self.ungrouped = [], {}, 0
        self.native_debug_events = 0
        self.native_probes = {"OutputDebugStringA": 0, "OutputDebugStringW": 0}

    def accept(self, payload):
        """Validate an event before advancing counters and grouping equivalent Lua errors."""
        sequence, dropped = payload.get("sequence"), payload.get("dropped_total")
        if not unsigned_counter(sequence) or sequence != self.events + 1 or not unsigned_counter(dropped) or (self.dropped is not None and dropped < self.dropped):
            raise NativeProtocolError("事件序号不连续或丢弃计数无效")
        identity = {name: payload.get(name, default) for name, default in (
            ("type", ""), ("lua_status", 0), ("error_type", 0),
            ("text", None), ("bytes_base64", None), ("truncated", False))}
        if not isinstance(identity["type"], str) or type(identity["lua_status"]) is not int or type(identity["error_type"]) is not int or type(identity["truncated"]) is not bool or any(value is not None and not isinstance(value, str) for value in (identity["text"], identity["bytes_base64"])):
            raise NativeProtocolError("DLL 事件字段无效")
        if identity["type"] == "native_log":
            validate_native_log(payload)
        self.events, self.sequence, self.dropped = self.events + 1, sequence, dropped
        if identity["type"] == "native_log":
            if payload.get("origin", "target") == "collector_probe":
                self.native_probes[payload["source"]] += 1
            else:
                self.native_debug_events += 1
        if identity["type"] != "lua_error":
            return
        key = tuple(identity.values())
        if key in self.keys:
            group = self.groups[self.keys[key]]
            group["count"] += 1
            group["last_sequence"] = sequence
        elif len(self.groups) == 128:
            self.ungrouped += 1
        else:
            self.keys[key] = len(self.groups)
            self.groups.append({**identity, "count": 1, "first_sequence": sequence, "last_sequence": sequence})


class Overlapped(c.Structure):
    """Match the Windows x64 OVERLAPPED layout."""
    _fields_ = [("internal", c.c_size_t), ("internal_high", c.c_size_t),
                ("offset", w.DWORD), ("offset_high", w.DWORD), ("event", w.HANDLE)]


class ModuleEntry(c.Structure):
    """Match MODULEENTRY32W, including its pointer alignment."""
    _fields_ = [("size", w.DWORD), ("module_id", w.DWORD), ("pid", w.DWORD),
                ("global_usage", w.DWORD), ("process_usage", w.DWORD),
                ("base", c.c_void_p), ("image_size", w.DWORD), ("module", w.HMODULE),
                ("name", w.WCHAR * 256), ("path", w.WCHAR * 260)]


class StartupInfo(c.Structure):
    """Match STARTUPINFOW for directly launching the selected executable."""
    _fields_ = [("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR),
                ("title", w.LPWSTR), ("x", w.DWORD), ("y", w.DWORD),
                ("x_size", w.DWORD), ("y_size", w.DWORD), ("x_chars", w.DWORD),
                ("y_chars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_data", c.c_void_p),
                ("input", w.HANDLE), ("output", w.HANDLE), ("error", w.HANDLE)]


class ProcessInfo(c.Structure):
    """Retain the process handle returned by CreateProcess, rather than rediscovering its PID."""
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE),
                ("pid", w.DWORD), ("thread_id", w.DWORD)]


class StartupInfoEx(c.Structure):
    """Restrict inheritance to this session's three standard handles."""
    _fields_ = [("basic", StartupInfo), ("attributes", c.c_void_p)]


class API:
    """Declare Win32 signatures once; keep all process access scoped to the supplied PID."""

    def __init__(self):
        """Bind pointer-sized Win32 functions without loading the extension into this controller."""
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.security = c.WinDLL("advapi32", use_last_error=True)
        signatures = {
            "CloseHandle": (w.BOOL, w.HANDLE),
            "CreateEventW": (w.HANDLE, c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR),
            "WaitForSingleObject": (w.DWORD, w.HANDLE, w.DWORD),
            "WaitForMultipleObjects": (w.DWORD, w.DWORD, c.c_void_p, w.BOOL, w.DWORD),
            "SetEvent": (w.BOOL, w.HANDLE),
            "GetOverlappedResult": (w.BOOL, w.HANDLE, c.POINTER(Overlapped), c.POINTER(w.DWORD), w.BOOL),
            "CancelIoEx": (w.BOOL, w.HANDLE, c.c_void_p),
            "ReadFile": (w.BOOL, w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.POINTER(Overlapped)),
            "WriteFile": (w.BOOL, w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.POINTER(Overlapped)),
            "CreateNamedPipeW": (w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, c.c_void_p),
            "ConnectNamedPipe": (w.BOOL, w.HANDLE, c.POINTER(Overlapped)),
            "GetNamedPipeClientProcessId": (w.BOOL, w.HANDLE, c.POINTER(w.ULONG)),
            "GetCurrentProcess": (w.HANDLE,),
            "OpenProcess": (w.HANDLE, w.DWORD, w.BOOL, w.DWORD),
            "QueryFullProcessImageNameW": (w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)),
            "IsWow64Process2": (w.BOOL, w.HANDLE, c.POINTER(w.WORD), c.POINTER(w.WORD)),
            "GetProcessTimes": (w.BOOL, w.HANDLE, c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p),
            "GetExitCodeProcess": (w.BOOL, w.HANDLE, c.POINTER(w.DWORD)),
            "CreateProcessW": (w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                               w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR,
                               c.POINTER(StartupInfo), c.POINTER(ProcessInfo)),
            "DuplicateHandle": (w.BOOL, w.HANDLE, w.HANDLE, w.HANDLE, c.POINTER(w.HANDLE), w.DWORD, w.BOOL, w.DWORD),
            "InitializeProcThreadAttributeList": (w.BOOL, c.c_void_p, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)),
            "UpdateProcThreadAttribute": (w.BOOL, c.c_void_p, w.DWORD, c.c_size_t, c.c_void_p, c.c_size_t, c.c_void_p, c.c_void_p),
            "DeleteProcThreadAttributeList": (None, c.c_void_p),
            "CreateToolhelp32Snapshot": (w.HANDLE, w.DWORD, w.DWORD),
            "Module32FirstW": (w.BOOL, w.HANDLE, c.POINTER(ModuleEntry)),
            "Module32NextW": (w.BOOL, w.HANDLE, c.POINTER(ModuleEntry)),
            "VirtualAllocEx": (c.c_void_p, w.HANDLE, c.c_void_p, c.c_size_t, w.DWORD, w.DWORD),
            "VirtualFreeEx": (w.BOOL, w.HANDLE, c.c_void_p, c.c_size_t, w.DWORD),
            "WriteProcessMemory": (w.BOOL, w.HANDLE, c.c_void_p, c.c_void_p, c.c_size_t, c.POINTER(c.c_size_t)),
            "CreateRemoteThread": (w.HANDLE, w.HANDLE, c.c_void_p, c.c_size_t, c.c_void_p, c.c_void_p, w.DWORD, c.c_void_p),
            "GetExitCodeThread": (w.BOOL, w.HANDLE, c.POINTER(w.DWORD)),
            "GetModuleHandleW": (w.HMODULE, w.LPCWSTR),
            "GetProcAddress": (c.c_void_p, w.HMODULE, c.c_char_p),
            "GetModuleHandleExW": (w.BOOL, w.DWORD, c.c_void_p, c.POINTER(w.HMODULE)),
            "GetModuleFileNameW": (w.DWORD, w.HMODULE, w.LPWSTR, w.DWORD),
            "LocalFree": (c.c_void_p, c.c_void_p),
        }
        for name, signature in signatures.items():
            function = getattr(self.kernel, name)
            function.restype, function.argtypes = signature[0], list(signature[1:])
        for name, signature in {
            "OpenProcessToken": (w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)),
            "GetTokenInformation": (w.BOOL, w.HANDLE, w.DWORD, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)),
            "ConvertSidToStringSidW": (w.BOOL, c.c_void_p, c.POINTER(c.c_void_p)),
            "ConvertStringSecurityDescriptorToSecurityDescriptorW": (w.BOOL, w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p),
        }.items():
            function = getattr(self.security, name)
            function.restype, function.argtypes = signature[0], list(signature[1:])

    @staticmethod
    def check(result):
        """Raise the concrete Windows failure before cleanup changes last error."""
        if not result:
            raise c.WinError(c.get_last_error())
        return result

    def modules(self, pid):
        """Inventory the supplied process; retry only the documented transient snapshot error."""
        snapshot = INVALID_HANDLE
        for _ in range(4):
            snapshot = self.kernel.CreateToolhelp32Snapshot(0x18, pid)
            if snapshot != INVALID_HANDLE:
                break
            if c.get_last_error() != 24:
                raise c.WinError(c.get_last_error())
        if snapshot == INVALID_HANDLE:
            raise c.WinError(c.get_last_error())
        try:
            row = ModuleEntry()
            row.size = c.sizeof(row)
            self.check(self.kernel.Module32FirstW(snapshot, c.byref(row)))
            result = []
            while True:
                result.append({"name": row.name, "path": row.path, "base": row.base, "image_size": row.image_size})
                if not self.kernel.Module32NextW(snapshot, c.byref(row)):
                    if c.get_last_error() != 18:
                        raise c.WinError(c.get_last_error())
                    return result
        finally:
            self.kernel.CloseHandle(snapshot)

    def descriptor(self):
        """Build a local pipe ACL for the current token's user SID and SYSTEM."""
        token = w.HANDLE()
        self.check(self.security.OpenProcessToken(self.kernel.GetCurrentProcess(), 8, c.byref(token)))
        try:
            size = w.DWORD()
            self.security.GetTokenInformation(token, 1, None, 0, c.byref(size))
            if c.get_last_error() != 122:
                raise c.WinError(c.get_last_error())
            buffer = c.create_string_buffer(size.value)
            self.check(self.security.GetTokenInformation(token, 1, buffer, size, c.byref(size)))
            sid = c.c_void_p.from_buffer(buffer).value
            string = c.c_void_p()
            self.check(self.security.ConvertSidToStringSidW(sid, c.byref(string)))
            try:
                sddl = f"D:P(A;;GA;;;SY)(A;;GA;;;{c.wstring_at(string)})"
            finally:
                self.kernel.LocalFree(string)
            descriptor = c.c_void_p()
            self.check(self.security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(descriptor), None))
            return descriptor
        finally:
            self.kernel.CloseHandle(token)


class PendingIO:
    """Keep the event and OVERLAPPED alive until a pending operation has been joined."""

    def __init__(self, api, handle, cancel_event=None):
        """Allocate one event for a single outstanding operation."""
        self.api, self.handle = api, handle
        self.operation = Overlapped()
        self.operation.event = api.check(api.kernel.CreateEventW(None, True, False, None))
        self.pending = False
        self.cancel_event = cancel_event

    def finish(self, timeout_ms=5000):
        """Wait for completion; cancellation always joins before releasing native storage."""
        if self.cancel_event:
            handles = (w.HANDLE * 2)(self.operation.event, self.cancel_event)
            result = self.api.kernel.WaitForMultipleObjects(2, handles, False, timeout_ms)
            if result == 1:
                raise ConnectionAbortedError("采集接收已取消")
        else:
            result = self.api.kernel.WaitForSingleObject(self.operation.event, timeout_ms)
        if result != 0:
            if result == 258:
                raise TimeoutError("命名管道 I/O 超时")
            raise c.WinError(c.get_last_error())
        count = w.DWORD()
        self.api.check(self.api.kernel.GetOverlappedResult(self.handle, c.byref(self.operation), c.byref(count), False))
        self.pending = False
        return count.value

    def close(self):
        """Cancel and join even when a wait is interrupted by Ctrl+C or another exception."""
        if self.pending:
            self.api.kernel.CancelIoEx(self.handle, c.byref(self.operation))
            count = w.DWORD()
            self.api.kernel.GetOverlappedResult(self.handle, c.byref(self.operation), c.byref(count), True)
            self.pending = False
        self.api.kernel.CloseHandle(self.operation.event)


class Pipe:
    """Own one local byte pipe, permitting one simultaneous read and write."""

    def __init__(self, api, name):
        """Reserve a new private session name before loading the target DLL."""
        class Attributes(c.Structure):
            _fields_ = [("size", w.DWORD), ("descriptor", c.c_void_p), ("inherit", w.BOOL)]
        self.api = api
        descriptor = api.descriptor()
        try:
            attributes = Attributes(c.sizeof(Attributes), descriptor, False)
            self.handle = api.kernel.CreateNamedPipeW(name, 3 | 0x40000000 | 0x80000, 8, 1, 65536, 65536, 0, c.byref(attributes))
            if self.handle == INVALID_HANDLE:
                raise c.WinError(c.get_last_error())
        finally:
            api.kernel.LocalFree(descriptor)
        self.cancel_event = api.kernel.CreateEventW(None, True, False, None)
        if not self.cancel_event:
            error = c.get_last_error()
            api.kernel.CloseHandle(self.handle)
            raise c.WinError(error)

    def transfer(self, data, size, writing, timeout_ms=5000):
        """Transfer the exact segment with partial-read support and bounded command writes."""
        buffer = c.create_string_buffer(data, size) if writing else c.create_string_buffer(size)
        offset = 0
        while offset < size:
            if self.api.kernel.WaitForSingleObject(self.cancel_event, 0) == 0:
                raise ConnectionAbortedError("采集接收已取消")
            operation = PendingIO(self.api, self.handle, self.cancel_event)
            try:
                count = w.DWORD()
                function = self.api.kernel.WriteFile if writing else self.api.kernel.ReadFile
                ready = function(self.handle, c.byref(buffer, offset), size - offset, c.byref(count), c.byref(operation.operation))
                if not ready:
                    if c.get_last_error() != 997:
                        raise c.WinError(c.get_last_error())
                    operation.pending = True
                    count.value = operation.finish(timeout_ms)
                if count.value == 0:
                    raise ConnectionError("命名管道在帧传输过程中关闭")
                offset += count.value
            finally:
                operation.close()
        return buffer.raw

    def receive(self, timeout_ms=5000):
        """Reject incompatible, oversized, non-object or invalid UTF-8 native frames."""
        size, version, kind, request = HEADER.unpack(self.transfer(None, 16, False, timeout_ms))
        if version != 1 or not 0 < size <= 8192 or kind not in (1, 5, 6, 7):
            raise NativeProtocolError("DLL 返回非法帧头")
        payload = json.loads(self.transfer(None, size, False).decode("utf-8"))
        if not isinstance(payload, dict):
            raise NativeProtocolError("DLL 载荷必须是 JSON 对象")
        return {"kind": kind, "request_id": request, "payload": payload}

    def send(self, kind, request):
        """Send one empty v1 control request."""
        self.transfer(HEADER.pack(0, 1, kind, request), 16, True)

    def close(self):
        """Close only after outstanding operations have been joined by their owners."""
        self.api.kernel.CloseHandle(self.handle)
        self.api.kernel.CloseHandle(self.cancel_event)

    def cancel(self):
        """Reject future I/O as well as current I/O so cancellation cannot race the reader's next operation."""
        self.api.check(self.api.kernel.SetEvent(self.cancel_event))
        self.api.kernel.CancelIoEx(self.handle, None)


def exports(path):
    """Resolve extension exports from PE bytes without executing its DllMain locally."""
    image = path.read_bytes()
    if len(image) < 64 or image[:2] != b"MZ":
        raise ValueError("扩展文件不是 PE")
    pe = struct.unpack_from("<I", image, 0x3c)[0]
    if image[pe:pe + 4] != b"PE\0\0" or struct.unpack_from("<H", image, pe + 4)[0] != 0x8664:
        raise ValueError("扩展必须是 Windows x64 DLL")
    sections = struct.unpack_from("<H", image, pe + 6)[0]
    optional_size = struct.unpack_from("<H", image, pe + 20)[0]
    optional = pe + 24
    if struct.unpack_from("<H", image, optional)[0] != 0x20b or not struct.unpack_from("<H", image, pe + 22)[0] & 0x2000:
        raise ValueError("扩展必须是 PE32+ DLL")

    def offset(rva):
        """Accept only a file-backed, in-bounds section RVA."""
        for index in range(sections):
            entry = optional + optional_size + 40 * index
            virtual_size, start, raw_size, raw = struct.unpack_from("<IIII", image, entry + 8)
            if start <= rva < start + max(virtual_size, raw_size) and rva - start < raw_size and raw + rva - start < len(image):
                return raw + rva - start
        raise ValueError("PE 导出 RVA 不在文件节内")

    export_rva, export_size = struct.unpack_from("<II", image, optional + 112)
    directory = offset(export_rva)
    _, _, _, _, _, _, function_count, count, functions, names, ordinals = struct.unpack_from("<IIHHIIIIIII", image, directory)
    if count > len(image) // 4 or function_count > len(image) // 4:
        raise ValueError("PE 导出表越界")
    result = {}
    for index in range(count):
        start = offset(struct.unpack_from("<I", image, offset(names) + 4 * index)[0])
        name = image[start:image.index(b"\0", start)].decode("ascii")
        ordinal = struct.unpack_from("<H", image, offset(ordinals) + 2 * index)[0]
        if ordinal >= function_count:
            raise ValueError("PE 导出序号越界")
        address = struct.unpack_from("<I", image, offset(functions) + 4 * ordinal)[0]
        if name in ("HoshimiExtAttach", "HoshimiExtShutdownThread"):
            if export_rva <= address < export_rva + export_size:
                raise ValueError("不接受转发的扩展入口")
            offset(address)
            result[name] = address
    if len(result) != 2:
        raise ValueError("DLL 缺少 Attach/ShutdownThread 入口，请重新构建 Hoshimi-EXT")
    return result


class Target:
    """Bind an explicit executable path, PID and creation time before any remote operation."""

    def __init__(self, api, pid, executable, handle=None):
        """Validate an owned launch handle, or open the explicit PID with only the required rights."""
        self.api, self.pid = api, pid
        self.handle = handle if handle is not None else api.check(api.kernel.OpenProcess(0x10043a, False, pid))
        try:
            buffer = c.create_unicode_buffer(32768)
            size = w.DWORD(len(buffer))
            api.check(api.kernel.QueryFullProcessImageNameW(self.handle, 0, buffer, c.byref(size)))
            self.path = Path(buffer.value).resolve(strict=True)
            if not self.path.samefile(executable):
                raise ValueError(f"PID {pid} 的可执行文件与 --target-exe 不符")
            machine, native_machine = w.WORD(), w.WORD()
            api.check(api.kernel.IsWow64Process2(self.handle, c.byref(machine), c.byref(native_machine)))
            if machine.value != 0 or native_machine.value != 0x8664:
                raise ValueError("目标进程必须是原生 Windows x64")
            creation, exit_time, kernel, user = (w.FILETIME() for _ in range(4))
            api.check(api.kernel.GetProcessTimes(self.handle, c.byref(creation), c.byref(exit_time), c.byref(kernel), c.byref(user)))
            self.creation = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        except BaseException:
            api.kernel.CloseHandle(self.handle)
            raise

    def exit_info(self, timeout_ms=0):
        """Read exit code and actual exit FILETIME only after the held process becomes signaled."""
        cached = getattr(self, "_exit", None)
        if cached is not None:
            return cached
        state = self.api.kernel.WaitForSingleObject(self.handle, timeout_ms)
        if state == 258:
            return None
        if state != 0:
            raise c.WinError(c.get_last_error())
        code = w.DWORD()
        self.api.check(self.api.kernel.GetExitCodeProcess(self.handle, c.byref(code)))
        creation, exit_time, kernel, user = (w.FILETIME() for _ in range(4))
        self.api.check(self.api.kernel.GetProcessTimes(self.handle, c.byref(creation), c.byref(exit_time), c.byref(kernel), c.byref(user)))
        self._exit = {"pid": self.pid, "exit_code": code.value, "exit_code_hex": f"0x{code.value:08X}",
                      "exit_filetime": (exit_time.dwHighDateTime << 32) | exit_time.dwLowDateTime,
                      "observed_filetime": time.time_ns() // 100 + 116444736000000000}
        return self._exit

    def wait_for_lua(self, timeout, cancel=None):
        """Poll the held process within one deadline, honoring cancellation without terminating it."""
        deadline = time.monotonic() + timeout
        while True:
            check_cancel(cancel)
            info = self.exit_info()
            if info is not None:
                raise ClientExitedError(info)
            try:
                if any(row["name"].casefold() == "tolua.dll" for row in self.api.modules(self.pid)):
                    return
            except OSError as error:
                # The loader can be uninitialized or changing during early module snapshots.
                if error.winerror not in (18, 24, 299):
                    raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"等待 tolua.dll 超时（{timeout:g} 秒）；客户端继续运行，尚未加载扩展")
            waited = self.api.kernel.WaitForSingleObject(self.handle, max(1, min(100, int(remaining * 1000))))
            if waited not in (0, 258):
                raise c.WinError(c.get_last_error())

    def remote_call(self, address, data=None):
        """Call a known thread entry; retain remote arguments on timeout while the thread may still use them."""
        if self.api.kernel.WaitForSingleObject(self.handle, 0) != 258:
            raise ProcessLookupError("目标进程已退出")
        remote = None
        thread = None
        joined = True
        try:
            if data is not None:
                remote = self.api.check(self.api.kernel.VirtualAllocEx(self.handle, None, len(data), 0x3000, 4))
                buffer = c.create_string_buffer(data)
                written = c.c_size_t()
                self.api.check(self.api.kernel.WriteProcessMemory(self.handle, remote, buffer, len(data), c.byref(written)))
                if written.value != len(data):
                    raise OSError("远程参数写入不完整")
            thread = self.api.check(self.api.kernel.CreateRemoteThread(self.handle, None, 0, address, remote, 0, None))
            joined = False
            wait = self.api.kernel.WaitForSingleObject(thread, 10000)
            if wait != 0:
                if wait == 258:
                    raise TimeoutError("远程初始化超时；保留仍在使用的参数内存，不终止目标线程，请重启目标进程后重试")
                raise c.WinError(c.get_last_error())
            joined = True
            result = w.DWORD()
            self.api.check(self.api.kernel.GetExitCodeThread(thread, c.byref(result)))
            return result.value
        finally:
            if thread:
                self.api.kernel.CloseHandle(thread)
            if remote and joined:
                self.api.check(self.api.kernel.VirtualFreeEx(self.handle, remote, 0, 0x8000))

    def attach(self, dll, entry, pipe_name):
        """Load an absolute DLL and derive addresses from actual module bases, including forwarded LoadLibraryW."""
        modules = self.api.modules(self.pid)
        if any(row["name"].casefold() == dll.name.casefold() for row in modules):
            raise ValueError("目标已加载同名扩展，请重启目标进程后重试")
        tolua = next((row for row in modules if row["name"].casefold() == "tolua.dll"), None)
        if tolua is None:
            raise ValueError("目标尚未加载 tolua.dll；进入客户端 Lua 初始化阶段后再执行")
        if sha256(Path(tolua["path"])) != TOLUA_SHA256:
            raise ValueError("目标 tolua.dll 不匹配当前 Hook 配置")
        kernel = self.api.kernel.GetModuleHandleW("kernel32.dll")
        loader = self.api.check(self.api.kernel.GetProcAddress(kernel, b"LoadLibraryW"))
        owner = w.HMODULE()
        self.api.check(self.api.kernel.GetModuleHandleExW(6, loader, c.byref(owner)))
        owner_path = c.create_unicode_buffer(32768)
        self.api.check(self.api.kernel.GetModuleFileNameW(owner, owner_path, len(owner_path)))
        owner_module = next((row for row in modules if row["name"].casefold() == Path(owner_path.value).name.casefold()), None)
        if owner_module is None or not Path(owner_module["path"]).samefile(owner_path.value):
            raise ValueError("无法核对目标 LoadLibraryW 所属系统模块")
        loader_rva = loader - owner.value
        if not 0 <= loader_rva < owner_module["image_size"]:
            raise ValueError("系统加载入口不在已核对模块内")
        self.remote_call(owner_module["base"] + loader_rva, (str(dll) + "\0").encode("utf-16-le"))
        loaded = next((row for row in self.api.modules(self.pid) if Path(row["path"]).resolve() == dll), None)
        if loaded is None:
            raise OSError("LoadLibraryW 完成但目标未加载指定 DLL")
        self.extension_base = loaded["base"]
        result = self.remote_call(self.extension_base + entry["HoshimiExtAttach"], (pipe_name + "\0").encode("utf-16-le"))
        if result:
            raise c.WinError(result)
        return modules

    def close(self):
        """Release the held process object without terminating or unloading anything in the target."""
        self.api.kernel.CloseHandle(self.handle)


def launch_target(api, executable, arguments, log_sources):
    """Start one x64 game with a private Unity log and inherited stdout/stderr file handles."""
    import msvcrt

    for argument in arguments:
        name = argument.split("=", 1)[0].casefold()
        if name in ("-logfile", "-nolog"):
            raise ValueError(f"采集会话管理 -logFile，不能同时传入 {name}；日志位置由输出目录决定")
    with executable.open("rb") as source:
        header = source.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("游戏 EXE 必须是 Windows x64 PE 可执行文件")
        source.seek(struct.unpack_from("<I", header, 0x3c)[0])
        pe = source.read(26)
    if len(pe) != 26 or pe[:4] != b"PE\0\0" or struct.unpack_from("<H", pe, 4)[0] != 0x8664 or struct.unpack_from("<H", pe, 22)[0] & 0x2000 or struct.unpack_from("<H", pe, 24)[0] != 0x20b:
        raise ValueError("游戏 EXE 必须是 Windows x64 PE 可执行文件，不能是 DLL")
    if any("\0" in value for value in arguments):
        raise ValueError("客户端启动参数不能包含 NUL")
    command = c.create_unicode_buffer(subprocess.list2cmdline(
        [str(executable), *arguments, "-logFile", log_sources["unity_log"]]))
    with ExitStack() as cleanup:
        try:
            # Reserve a new path; Unity opens it itself and can keep writing after the controller stops.
            with Path(log_sources["unity_log"]).open("xb"):
                pass
            streams = [cleanup.enter_context(open(os.devnull, "rb")),
                       cleanup.enter_context(Path(log_sources["stdout_log"]).open("xb")),
                       cleanup.enter_context(Path(log_sources["stderr_log"]).open("xb"))]
        except OSError as error:
            raise LogError(str(error)) from error
        current = api.kernel.GetCurrentProcess()
        inherited = (w.HANDLE * 3)()
        for index, stream in enumerate(streams):
            duplicate = w.HANDLE()
            api.check(api.kernel.DuplicateHandle(current, msvcrt.get_osfhandle(stream.fileno()),
                      current, c.byref(duplicate), 0, True, 2))
            inherited[index] = duplicate.value
            cleanup.callback(api.kernel.CloseHandle, duplicate.value)
        size = c.c_size_t()
        api.kernel.InitializeProcThreadAttributeList(None, 1, 0, c.byref(size))
        if c.get_last_error() != 122 or size.value == 0:
            raise c.WinError(c.get_last_error())
        attributes = c.create_string_buffer(size.value)
        api.check(api.kernel.InitializeProcThreadAttributeList(attributes, 1, 0, c.byref(size)))
        cleanup.callback(api.kernel.DeleteProcThreadAttributeList, attributes)
        api.check(api.kernel.UpdateProcThreadAttribute(attributes, 0, 0x20002, inherited,
                  c.sizeof(inherited), None, None))
        startup, process = StartupInfoEx(), ProcessInfo()
        startup.basic.size, startup.basic.flags = c.sizeof(startup), 0x100
        startup.basic.input, startup.basic.output, startup.basic.error = inherited
        startup.attributes = c.cast(attributes, c.c_void_p)
        # The handle allowlist avoids inheriting the collector's pipes, process objects or unrelated files.
        api.check(api.kernel.CreateProcessW(str(executable), command, None, None, True,
                                           0x200 | 0x08000000 | 0x80000, None, str(executable.parent),
                                           c.byref(startup.basic), c.byref(process)))
        api.kernel.CloseHandle(process.thread)
        return Target(api, process.pid, executable, process.process)


def sha256(path):
    """Hash file contents for the session's actual executable and module identities."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class Recorder:
    """Serialize control and reader-thread records into one exclusively created JSONL file."""

    def __init__(self, path, identity):
        """Create a fresh session file without replacing prior logs."""
        self.file = path.open("x", encoding="utf-8", newline="\n")
        self.identity, self.lock = identity, threading.Lock()

    def record(self, direction, data):
        """Propagate file failures and timestamp observations in the same FILETIME clock as the DLL."""
        row = {"session_id": self.identity, "observed_filetime": time.time_ns() // 100 + 116444736000000000,
               "direction": direction, "data": data}
        with self.lock:
            try:
                self.file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
                self.file.flush()
            except OSError as error:
                raise LogError(str(error)) from error

    def close(self):
        """Flush received events before reporting success."""
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()


def wait_reader(done, target, timeout, cancel=None):
    """Observe the reader and process until a deadline or cancellation; None waits for the session lifetime."""
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        check_cancel(cancel)
        if done.is_set():
            return True
        info = target.exit_info()
        if info is not None:
            raise ClientExitedError(info)
        remaining = 0.1 if deadline is None else deadline - time.monotonic()
        if remaining <= 0:
            return False
        if done.wait(min(0.1, remaining)):
            return True


def capture_coverage(stats, capabilities, stop_reply, log_sources, running):
    """记录自检、游戏输出、末尾确认和原始文件快照，不把空来源表述为采集成功。"""
    supported = "native.debug_output.self_check" in capabilities
    check = "passed" if all(count == 1 for count in stats.native_probes.values()) else ("incomplete" if supported else "not_supported")
    output = "observed" if stats.native_debug_events else (
        "no_output_observed" if "native.debug_output" in capabilities else "not_supported")
    if stats.sequence is None:
        check, output = "not_started", "not_started"
    files = {}
    for name, value in (log_sources or {}).items():
        row = {"path": value, "may_grow": running}
        try:
            info = Path(value).stat()
            row.update(state="empty" if info.st_size == 0 else "present", size_bytes=info.st_size,
                       modified_filetime=info.st_mtime_ns // 100 + 116444736000000000)
        except FileNotFoundError:
            row.update(state="missing")
        except OSError as error:
            row.update(state="unreadable", error=str(error))
        files[name] = row
    return {"native_self_check": {"state": check, "events": dict(stats.native_probes)},
            "native_target_output": output,
            "event_tail": "drained" if stop_reply is not None else "unconfirmed",
            "raw_files": files,
            "notes": ["自检事件不计入 native_debug_events；未收到游戏调试输出不能推断游戏没有其他原生日志。",
                      "未收到 stop 排空确认时，最后事件及丢弃计数不保证完整。",
                      "原始文件为收尾时快照；游戏仍运行或状态未知时可能继续增长。"]}


def capture(options, cancel=None):
    """Capture until the configured deadline or game exit, with zero duration following the server lifetime."""
    if not 0 <= options.duration <= 3600:
        raise ValueError("采集时长范围为 [0, 3600]，0 表示持续采集")
    check_cancel(cancel)
    api = API()
    dll = options.dll.resolve(strict=True)
    executable = options.target_exe.resolve(strict=True)
    entry = exports(dll)
    target = None
    pipe = None
    recorder = None
    connection = None
    reader = None
    done = threading.Event()
    failure = []
    stats = CaptureStats()
    stop_reply = None
    caught = None
    capture_started = None
    elapsed = None
    stop_reason = "error"
    stage = "prepare"
    log_sources = None
    session_started = time.time_ns() // 100 + 116444736000000000
    capabilities = []
    try:
        identity = uuid.uuid4().hex
        options.out.mkdir(parents=True, exist_ok=True)
        log_path = options.out / (identity + ".jsonl")
        recorder = Recorder(log_path, identity)
        name = "\\\\.\\pipe\\HoshimiEXT-" + identity
        pipe = Pipe(api, name)
        connection = PendingIO(api, pipe.handle)
        if not api.kernel.ConnectNamedPipe(pipe.handle, c.byref(connection.operation)):
            error = c.get_last_error()
            if error == 997:
                connection.pending = True
            elif error != 535:
                raise c.WinError(error)
        if options.launch:
            check_cancel(cancel)
            stage = "launch"
            print(f"会话日志：{log_path}", flush=True)
            log_sources = {name: str(options.out / (identity + suffix)) for name, suffix in (
                ("unity_log", ".unity.log"), ("stdout_log", ".stdout.log"), ("stderr_log", ".stderr.log"))}
            recorder.record("log_sources", log_sources)
            target = launch_target(api, executable, options.client_arg, log_sources)
            recorder.record("launch", {"pid": target.pid, "target_exe": str(target.path),
                            "process_creation_filetime": target.creation,
                            "startup_timeout_seconds": options.startup_timeout})
            print(f"已启动 PID {target.pid}，等待 tolua.dll，最多 {options.startup_timeout:g} 秒；Ctrl+C 取消等待。", flush=True)
            print(f"Unity 日志：{log_sources['unity_log']}\n标准输出：{log_sources['stdout_log']}\n标准错误：{log_sources['stderr_log']}", flush=True)
            stage = "wait_for_lua"
            target.wait_for_lua(options.startup_timeout, cancel)
        else:
            target = Target(api, options.pid, executable)
        check_cancel(cancel)
        stage = "attach"
        modules = target.attach(dll, entry, name)
        if connection.pending:
            connection.finish()
        connection.close()
        connection = None
        peer = w.ULONG()
        api.check(api.kernel.GetNamedPipeClientProcessId(pipe.handle, c.byref(peer)))
        if peer.value != target.pid:
            raise ValueError("命名管道实际客户端 PID 不符")
        selected_modules = [{**row, "sha256": sha256(Path(row["path"]))} for row in modules
                            if row["name"].casefold() in ("tolua.dll", "gameassembly.dll", "unityplayer.dll")]
        recorder.record("session", {"mode": "python_controller", "launch": options.launch,
                        "duration_seconds": options.duration, "pid": target.pid,
                        "process_creation_filetime": target.creation, "target_exe": str(target.path),
                        "target_sha256": sha256(target.path), "dll_sha256": sha256(dll), "modules": selected_modules})
        stage = "handshake"
        hello = pipe.receive()
        payload = hello["payload"]
        if hello["kind"] != 1 or hello["request_id"] != 0 or payload.get("pid") != target.pid or payload.get("abi_version") != 1:
            raise NativeProtocolError("DLL 握手身份或 ABI 不符")
        if not isinstance(payload.get("capabilities"), list) or "lua.error" not in payload["capabilities"] or not isinstance(payload.get("game_adapter"), dict) or payload["game_adapter"].get("module_sha256") != TOLUA_SHA256:
            raise NativeProtocolError("DLL 未启用匹配的 Lua 错误采集能力")
        recorder.record("native", hello)
        capabilities = payload["capabilities"]
        stage = "start"
        recorder.record("controller", {"kind": 2, "request_id": 1})
        pipe.send(2, 1)
        started = pipe.receive()
        recorder.record("native", started)
        state = validate_status(started["payload"])
        if started["kind"] != 5 or started["request_id"] != 1 or state["capturing"] is not True:
            raise NativeProtocolError("DLL 未确认开启采集")
        # Start's snapshot can already include queued events; none have been received yet.
        stats.sequence, stats.dropped = 0, state["dropped_total"]

        def read_events():
            """Keep receiving while the main thread sends stop, so the native queue cannot deadlock on its reply."""
            nonlocal stop_reply
            try:
                while True:
                    frame = pipe.receive(0xffffffff)
                    recorder.record("native", frame)
                    if frame["kind"] == 6 and frame["request_id"] == 0:
                        stats.accept(frame["payload"])
                    elif frame["kind"] == 5 and frame["request_id"] == 2:
                        reply = validate_status(frame["payload"])
                        if reply["capturing"] is not False or reply["queued"] != 0 or reply["last_sequence"] != stats.events or reply["dropped_total"] < stats.dropped:
                            raise NativeProtocolError("DLL 未确认排空并停止")
                        stop_reply, stats.dropped = reply, reply["dropped_total"]
                        return
                    else:
                        raise NativeProtocolError("采集期间收到异常帧或回复关联")
            except BaseException as error:
                failure.append(error)
            finally:
                done.set()

        reader = threading.Thread(target=read_events, name="hoshimi-ext-reader", daemon=True)
        reader.start()
        stage = "capture"
        lifetime = "持续至游戏退出或停止服务" if options.duration == 0 else f"最多 {options.duration:g} 秒；Ctrl+C 停止"
        print(f"已启用 PID {target.pid} 的客户端事件采集，{lifetime}。\n日志：{log_path}", flush=True)
        capture_started = time.monotonic()
        try:
            if wait_reader(done, target, options.duration or None, cancel):
                if failure:
                    raise failure[0]
                stop_reply = None
                raise NativeProtocolError("未发送停止命令即收到停止回复")
            stop_reason = "duration_elapsed"
        except (KeyboardInterrupt, CaptureCancelledError):
            stop_reason = "interrupt"
        elapsed = time.monotonic() - capture_started
        if failure:
            raise failure[0]
        stage = "stop"
        recorder.record("controller", {"kind": 3, "request_id": 2})
        pipe.send(3, 2)
        if not wait_reader(done, target, 10):
            raise TimeoutError("等待 DLL 停止回复超时")
        reader.join()
        if failure:
            raise failure[0]
        recorder.record("controller", {"kind": 4, "request_id": 3})
        pipe.send(4, 3)
        status = pipe.receive()
        recorder.record("native", status)
        state = validate_status(status["payload"])
        if status["kind"] != 5 or status["request_id"] != 3 or state["capturing"] is not False or state["queued"] != 0 or state["last_sequence"] != stats.events or state["dropped_total"] < stats.dropped:
            raise NativeProtocolError("停止后的状态回复不符")
        stats.dropped = state["dropped_total"]
        stage = "shutdown"
        info = target.exit_info()
        if info is not None:
            raise ClientExitedError(info)
        result = target.remote_call(target.extension_base + entry["HoshimiExtShutdownThread"])
        if result:
            raise c.WinError(result)
        print(f"采集已停止，收到 {stats.events} 条事件（其中自检 {sum(stats.native_probes.values())} 条、游戏原生输出 {stats.native_debug_events} 条），丢弃总数 {stats.dropped}。", flush=True)
        return log_path
    except BaseException as error:
        caught = error
        raise
    finally:
        if capture_started is not None and elapsed is None:
            elapsed = time.monotonic() - capture_started
        if reader is not None and reader.is_alive():
            pipe.cancel()
            reader.join()
        raised_error = caught
        if failure and failure_kind(failure[0]) in ("log_error", "protocol_error"):
            caught = failure[0]
        if connection is not None:
            connection.close()
        if pipe is not None:
            pipe.close()
        info = None
        observation_error = None
        try:
            if recorder is not None:
                kind = failure_kind(caught) if caught is not None else None
                end = {"result": "completed" if caught is None else "failed", "stage": stage,
                       "pid": target.pid if target is not None else 0, "received_events": stats.events,
                       "last_sequence": stats.sequence, "dropped_total": stats.dropped, "stop_status": stop_reply,
                       "queue_drained": stop_reply is not None, "stop_reason": stop_reason, "elapsed_seconds": elapsed,
                       "target_running": None, "target_exit": None, "summary_path": str(log_path.with_suffix(".summary.json"))}
                end.update(native_debug_events=stats.native_debug_events, log_sources=log_sources)
                if caught is not None:
                    end.update(failure_kind=kind, error=str(caught))
                if isinstance(caught, (KeyboardInterrupt, CaptureCancelledError)):
                    end.update(result="cancelled", stop_reason="interrupt")
                if target is not None:
                    # A single bounded wait distinguishes process teardown from a live peer closing its pipe.
                    try:
                        info = target.exit_info(200 if kind == "pipe_disconnected" else 0)
                        end.update(target_running=info is None, target_exit=info)
                    except OSError as error:
                        observation_error = error
                        end.update(result="failed", failure_kind="process_error", error=str(error))
                    if info is not None:
                        info["stage"] = stage
                        recorder.record("target_exit", info)
                        if caught is None or kind in ("target_exit", "pipe_disconnected", "controller_error"):
                            end.update(result="client_exited", stop_reason="target_exit", failure_kind="target_exit",
                                       error=str(ClientExitedError(info)))
                    elif observation_error is None and kind == "pipe_disconnected":
                        end.update(result="disconnected", stop_reason="pipe_disconnected")
                end.update(started_filetime=session_started, ended_filetime=time.time_ns() // 100 + 116444736000000000,
                           coverage=capture_coverage(stats, capabilities, stop_reply, log_sources, end["target_running"]))
                report = {"session_id": identity, "log_path": str(log_path), "duration_seconds": options.duration,
                          **end, "error_groups": stats.groups, "ungrouped_lua_errors": stats.ungrouped}
                try:
                    with Path(end["summary_path"]).open("x", encoding="utf-8", newline="\n") as output:
                        json.dump(report, output, ensure_ascii=False, indent=2)
                        output.flush()
                        os.fsync(output.fileno())
                except OSError as error:
                    end.update(result="failed", failure_kind="summary_error", error=str(error), summary_path="")
                    recorder.record("session", end)
                    raise
                recorder.record("session", end)
                print(f"会话摘要：{end['summary_path']}", flush=True)
                if observation_error is not None:
                    raise observation_error from caught
                if end["result"] == "client_exited" and not isinstance(caught, ClientExitedError):
                    raise ClientExitedError(info) from caught
                if raised_error is not caught:
                    raise caught from raised_error
        finally:
            try:
                if recorder is not None:
                    recorder.close()
            finally:
                if target is not None:
                    target.close()


def main():
    """Select direct launch or the existing explicit PID mode, without discovering other game instances."""
    parser = argparse.ArgumentParser(description="本机 Windows x64 客户端日志采集；不启动服务端或读取存档")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--launch", action="store_true", help="启动指定游戏 EXE，等待 Lua 模块后采集")
    mode.add_argument("--pid", type=int, help="已有开发入口：已运行且已加载 tolua.dll 的目标 PID")
    parser.add_argument("--target-exe", required=True, type=Path, help="游戏 EXE 完整路径；--launch 从其所在目录启动")
    parser.add_argument("--dll", required=True, type=Path, help="Hoshimi-EXT 构建出的 HoshimiExt.dll")
    parser.add_argument("--out", required=True, type=Path, help="仓库外会话日志目录")
    parser.add_argument("--duration", type=float, default=60, help="最多采集秒数，范围 [0, 3600]；0 表示持续至游戏退出或中断")
    parser.add_argument("--startup-timeout", type=float, default=120, help="启动后等待 Lua 模块秒数，范围 (0, 3600]，不占采集时长")
    parser.add_argument("--client-arg", action="append", default=[], help="随 --launch 传给游戏的一个参数，可重复；以 - 开头时使用 --client-arg=值")
    options = parser.parse_args()
    if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
        parser.error("需要 64 位 Windows Python")
    if (options.pid is not None and not 0 < options.pid <= 0xffffffff) or not 0 <= options.duration <= 3600:
        parser.error("PID 范围为 [1, 4294967295]，duration 范围为 [0, 3600]")
    if not 0 < options.startup_timeout <= 3600 or (options.client_arg and not options.launch):
        parser.error("startup-timeout 范围为 (0, 3600]，client-arg 仅用于 --launch")
    if not all(path.is_absolute() for path in (options.target_exe, options.dll, options.out)):
        parser.error("EXE、DLL 和输出目录均须为绝对路径")
    try:
        capture(options)
    except KeyboardInterrupt:
        print("采集接入已取消；已启动的客户端继续运行。", file=sys.stderr)
        return 130
    except (OSError, ValueError, struct.error, ConnectionError) as error:
        print(f"客户端采集失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
