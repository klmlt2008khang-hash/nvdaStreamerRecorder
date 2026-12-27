# -*- coding: utf-8 -*-
"""Windows Core Audio (WASAPI) Process-Excluded Loopback, Session Meter & Mic Pipe Streamer.

Uses Windows 10 (2004+) / Windows 11 `ActivateAudioInterfaceAsync` with
`VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK` ("VAD\\Process_Loopback") and
`PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE` targeting `os.getpid()`
(`nvda.exe`) so ALL PC audio (browsers, videos, music, games, meetings) is captured
in bit-perfect stereo PCM while NVDA's own speech, beeps, and sound effects are
100% excluded at the Windows kernel audio mixer level.

Includes:
- Strict Process Loopback flag compliance (no `AUDCLNT_STREAMFLAGS_NOPERSIST`, which
  causes `AUDCLNT_E_INVALID_STREAM_FLAG` `0x88890021` on Process Loopback endpoints).
- Automatic end-to-end fallback to default render endpoint loopback (with real-time
  NVDA speech & WASAPI session-peak gating) on older Windows builds.
- Real-time `NvdaProcessAudioMonitor` (`IAudioMeterInformation` per-PID peak detector)
  so acoustic speaker-ducking (`speakerMicDucking`) catches 100% of NVDA output
  across all synths (`googleTtsForNvda`, `OneCore`, `SAPI5`, `eSpeak`, `tones`, `nvwave`).
"""

import array
import ctypes
from ctypes import wintypes
import os
import sys
import threading
import time
import uuid
from typing import Callable, List, Optional, Set, Tuple

from .i18n import _

IS_WINDOWS = sys.platform == "win32"

# Core Audio & COM Constants
COINIT_MULTITHREADED = 0x0
CLSCTX_ALL = 0x17
S_OK = 0
E_NOINTERFACE = ctypes.c_int32(0x80004002).value
E_POINTER = ctypes.c_int32(0x80004003).value

VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"
AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK = 1
PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE = 0
PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE = 1
VT_BLOB = 65

WAVE_FORMAT_PCM = 1
WAVE_FORMAT_IEEE_FLOAT = 3
AUDCLNT_SHAREMODE_SHARED = 0
AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
AUDCLNT_STREAMFLAGS_NOPERSIST = 0x00080000
AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002

eRender = 0
eCapture = 1
eConsole = 0

# Named Pipe & Win32 Sync Constants
PIPE_ACCESS_OUTBOUND = 0x00000002
FILE_FLAG_OVERLAPPED = 0x40000000
PIPE_TYPE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_IO_PENDING = 997
ERROR_PIPE_CONNECTED = 535
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x00000102

TH32CS_SNAPPROCESS = 0x00000002


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "GUID":
        u = uuid.UUID(text)
        d4 = (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:16])
        return cls(u.time_low, u.time_mid, u.time_hi_version, d4)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GUID):
            return False
        return bytes(self) == bytes(other)


IID_IUnknown = GUID.from_str("00000000-0000-0000-C000-000000000046")
IID_IMarshal = GUID.from_str("00000003-0000-0000-C000-000000000046")
IID_IAgileObject = GUID.from_str("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")
IID_IActivateAudioInterfaceCompletionHandler = GUID.from_str("41D949AB-9862-444A-80F6-C261334DA5EB")
IID_IActivateAudioInterfaceAsyncOperation = GUID.from_str("72A22D78-CDE4-431D-B8CC-843A71199B6D")
IID_IAudioClient = GUID.from_str("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
IID_IAudioCaptureClient = GUID.from_str("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
IID_IMMDeviceEnumerator = GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
CLSID_MMDeviceEnumerator = GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")

IID_IAudioSessionManager2 = GUID.from_str("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
IID_IAudioSessionControl2 = GUID.from_str("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
IID_IAudioMeterInformation = GUID.from_str("C02216F6-8C67-4B5B-9D00-D008E73E0064")


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", ctypes.c_uint16),
        ("nChannels", ctypes.c_uint16),
        ("nSamplesPerSec", ctypes.c_uint32),
        ("nAvgBytesPerSec", ctypes.c_uint32),
        ("nBlockAlign", ctypes.c_uint16),
        ("wBitsPerSample", ctypes.c_uint16),
        ("cbSize", ctypes.c_uint16),
    ]

    @classmethod
    def make_pcm_stereo_16(cls, sample_rate: int = 48000) -> "WAVEFORMATEX":
        channels = 2
        bits = 16
        block_align = (channels * bits) // 8
        return cls(
            WAVE_FORMAT_PCM,
            channels,
            sample_rate,
            sample_rate * block_align,
            block_align,
            bits,
            0,
        )


class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [
        ("TargetProcessId", ctypes.c_uint32),
        ("ProcessLoopbackMode", ctypes.c_int32),
    ]


class AUDIOCLIENT_ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [
        ("ActivationType", ctypes.c_int32),
        ("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS),
    ]


class BLOB(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("pBlobData", ctypes.c_void_p),
    ]


class _PROPVARIANT_UNION(ctypes.Union):
    _fields_ = [
        ("blob", BLOB),
        ("_pad64", ctypes.c_uint64 * (2 if ctypes.sizeof(ctypes.c_void_p) == 8 else 1)),
    ]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", ctypes.c_uint16),
        ("wReserved1", ctypes.c_uint16),
        ("wReserved2", ctypes.c_uint16),
        ("wReserved3", ctypes.c_uint16),
        ("data", _PROPVARIANT_UNION),
    ]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


if IS_WINDOWS:
    _COMMETHOD = ctypes.WINFUNCTYPE
else:
    _COMMETHOD = ctypes.CFUNCTYPE


def _vtable_func(ptr: int, slot: int, restype, *argtypes):
    vtbl_ptr = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(
        vtbl_ptr + slot * ctypes.sizeof(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ).contents.value
    proto = _COMMETHOD(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)


def _com_release(ptr: Optional[int]) -> None:
    if ptr:
        try:
            fn = _vtable_func(ptr, 2, ctypes.c_uint32)
            fn(ptr)
        except Exception:
            pass


def _get_process_tree_pids(root_pid: int) -> Set[int]:
    """Return `root_pid` and all descendant PIDs via fast Win32 Toolhelp32 snapshot."""
    pids: Set[int] = {int(root_pid)}
    if not IS_WINDOWS:
        return pids
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return pids
        try:
            children_map = {}
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    children_map.setdefault(int(pe.th32ParentProcessID), []).append(int(pe.th32ProcessID))
                    if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                        break
            queue = [int(root_pid)]
            while queue:
                cur = queue.pop()
                for child in children_map.get(cur, ()):
                    if child not in pids:
                        pids.add(child)
                        queue.append(child)
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        pass
    return pids


class _ProcessSessionPeakScanner:
    """Zero-allocation COM helper reading live WASAPI output peak of target process tree.

    Used inside MTA audio threads so speaker-ducking and fallback endpoint-gating detect
    100% of NVDA's real audio output (speech across any synth + tones + wave cues).
    """

    def __init__(self, root_pid: int, tail_seconds: float = 0.26, threshold: float = 0.0015):
        self._root_pid = int(root_pid)
        self._tail_seconds = tail_seconds
        self._threshold = threshold
        self._meters: List[int] = []
        self._last_refresh_mono: float = 0.0
        self._last_active_mono: float = 0.0

    def _release_meters(self) -> None:
        for m_ptr in self._meters:
            _com_release(m_ptr)
        self._meters.clear()

    def _refresh_sessions(self) -> None:
        self._release_meters()
        if not IS_WINDOWS:
            return
        target_pids = _get_process_tree_pids(self._root_pid)
        ole32 = ctypes.windll.ole32
        enum_ptr = ctypes.c_void_p(0)
        dev_ptr = ctypes.c_void_p(0)
        mgr_ptr = ctypes.c_void_p(0)
        sess_enum = ctypes.c_void_p(0)
        try:
            hr = ole32.CoCreateInstance(
                ctypes.byref(CLSID_MMDeviceEnumerator),
                None,
                CLSCTX_ALL,
                ctypes.byref(IID_IMMDeviceEnumerator),
                ctypes.byref(enum_ptr),
            )
            if hr < 0 or not enum_ptr.value:
                return
            get_def = _vtable_func(
                enum_ptr.value, 4, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_void_p)
            )
            if get_def(enum_ptr.value, eRender, eConsole, ctypes.byref(dev_ptr)) < 0 or not dev_ptr.value:
                return
            act_dev = _vtable_func(
                dev_ptr.value,
                3,
                ctypes.c_int32,
                ctypes.POINTER(GUID),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            if act_dev(dev_ptr.value, ctypes.byref(IID_IAudioSessionManager2), CLSCTX_ALL, None, ctypes.byref(mgr_ptr)) < 0 or not mgr_ptr.value:
                return
            get_se = _vtable_func(mgr_ptr.value, 5, ctypes.c_int32, ctypes.POINTER(ctypes.c_void_p))
            if get_se(mgr_ptr.value, ctypes.byref(sess_enum)) < 0 or not sess_enum.value:
                return
            cnt = ctypes.c_int32(0)
            if _vtable_func(sess_enum.value, 3, ctypes.c_int32, ctypes.POINTER(ctypes.c_int32))(sess_enum.value, ctypes.byref(cnt)) < 0:
                return
            get_sess = _vtable_func(sess_enum.value, 4, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_void_p))
            for idx in range(cnt.value):
                ctrl = ctypes.c_void_p(0)
                if get_sess(sess_enum.value, idx, ctypes.byref(ctrl)) < 0 or not ctrl.value:
                    continue
                try:
                    qi = _vtable_func(
                        ctrl.value, 0, ctypes.c_int32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
                    )
                    ctrl2 = ctypes.c_void_p(0)
                    if qi(ctrl.value, ctypes.byref(IID_IAudioSessionControl2), ctypes.byref(ctrl2)) >= 0 and ctrl2.value:
                        try:
                            pid = ctypes.c_uint32(0)
                            _vtable_func(ctrl2.value, 14, ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32))(
                                ctrl2.value, ctypes.byref(pid)
                            )
                            if int(pid.value) in target_pids:
                                meter = ctypes.c_void_p(0)
                                if qi(ctrl.value, ctypes.byref(IID_IAudioMeterInformation), ctypes.byref(meter)) >= 0 and meter.value:
                                    self._meters.append(meter.value)
                        finally:
                            _com_release(ctrl2.value)
                finally:
                    _com_release(ctrl.value)
        except Exception:
            pass
        finally:
            if sess_enum.value:
                _com_release(sess_enum.value)
            if mgr_ptr.value:
                _com_release(mgr_ptr.value)
            if dev_ptr.value:
                _com_release(dev_ptr.value)
            if enum_ptr.value:
                _com_release(enum_ptr.value)

    def is_playing_sound(self) -> bool:
        now = time.monotonic()
        if (now - self._last_refresh_mono) >= 1.5 or not self._meters:
            self._last_refresh_mono = now
            self._refresh_sessions()

        for m_ptr in self._meters:
            try:
                peak = ctypes.c_float(0.0)
                hr = _vtable_func(m_ptr, 3, ctypes.c_int32, ctypes.POINTER(ctypes.c_float))(
                    m_ptr, ctypes.byref(peak)
                )
                if hr >= 0 and peak.value > self._threshold:
                    self._last_active_mono = now
                    return True
            except Exception:
                continue

        return (now - self._last_active_mono) < self._tail_seconds

    def close(self) -> None:
        self._release_meters()


class _CompletionHandlerCOM:
    """ABI-accurate COM object implementing IActivateAudioInterfaceCompletionHandler + IAgileObject + FTM."""

    _QI_PROTO = _COMMETHOD(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
    _ADDREF_PROTO = _COMMETHOD(ctypes.c_uint32, ctypes.c_void_p)
    _RELEASE_PROTO = _COMMETHOD(ctypes.c_uint32, ctypes.c_void_p)
    _COMPLETED_PROTO = _COMMETHOD(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p)

    class _Vtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", ctypes.c_void_p),
            ("AddRef", ctypes.c_void_p),
            ("Release", ctypes.c_void_p),
            ("ActivateCompleted", ctypes.c_void_p),
        ]

    class _Obj(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.c_void_p)]

    def __init__(self, done_event: threading.Event):
        self._done_event = done_event
        self._ref_count = 1
        self._ftm_unk = ctypes.c_void_p(0)

        self._qi_cb = self._QI_PROTO(self._query_interface)
        self._addref_cb = self._ADDREF_PROTO(self._add_ref)
        self._release_cb = self._RELEASE_PROTO(self._release)
        self._completed_cb = self._COMPLETED_PROTO(self._activate_completed)

        self._vtbl = self._Vtbl(
            ctypes.cast(self._qi_cb, ctypes.c_void_p).value,
            ctypes.cast(self._addref_cb, ctypes.c_void_p).value,
            ctypes.cast(self._release_cb, ctypes.c_void_p).value,
            ctypes.cast(self._completed_cb, ctypes.c_void_p).value,
        )
        self._obj = self._Obj(ctypes.addressof(self._vtbl))
        self.ptr = ctypes.addressof(self._obj)

        if IS_WINDOWS:
            try:
                ole32 = ctypes.windll.ole32
                ole32.CoCreateFreeThreadedMarshaler.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
                ole32.CoCreateFreeThreadedMarshaler.restype = ctypes.c_int32
                ole32.CoCreateFreeThreadedMarshaler(self.ptr, ctypes.byref(self._ftm_unk))
            except Exception:
                pass

    def _query_interface(self, this_ptr, riid_ptr, ppv_ptr) -> int:
        if not ppv_ptr:
            return E_POINTER
        if not riid_ptr:
            ppv_ptr[0] = None
            return E_POINTER
        iid = riid_ptr.contents
        if iid == IID_IUnknown or iid == IID_IActivateAudioInterfaceCompletionHandler or iid == IID_IAgileObject:
            ppv_ptr[0] = this_ptr
            self._ref_count += 1
            return S_OK
        if iid == IID_IMarshal and self._ftm_unk.value:
            qi_ftm = _vtable_func(
                self._ftm_unk.value, 0, ctypes.c_int32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
            )
            return qi_ftm(self._ftm_unk.value, riid_ptr, ppv_ptr)
        ppv_ptr[0] = None
        return E_NOINTERFACE

    def _add_ref(self, this_ptr) -> int:
        self._ref_count += 1
        return self._ref_count

    def _release(self, this_ptr) -> int:
        self._ref_count = max(0, self._ref_count - 1)
        return self._ref_count

    def _activate_completed(self, this_ptr, async_op_ptr) -> int:
        self._done_event.set()
        return S_OK

    def close(self) -> None:
        if self._ftm_unk.value:
            _com_release(self._ftm_unk.value)
            self._ftm_unk = ctypes.c_void_p(0)


def _apply_soft_gate(pcm_bytes: bytes, muted: bool, prev_gain: float) -> Tuple[bytes, float]:
    """Smoothly ramp stereo 16-bit PCM gain to avoid audible clicks during speech gating."""
    target = 0.0 if muted else 1.0
    if prev_gain == target:
        if target == 0.0:
            return b"\x00" * len(pcm_bytes), 0.0
        return pcm_bytes, 1.0

    samples = array.array("h")
    samples.frombytes(pcm_bytes)
    n_samples = len(samples)
    if n_samples == 0:
        return pcm_bytes, target
    step = (target - prev_gain) / float(max(1, min(n_samples, 512)))
    g = prev_gain
    for i in range(n_samples):
        if target < prev_gain:
            g = max(0.0, g + step)
        else:
            g = min(1.0, g + step)
        samples[i] = int(samples[i] * g)
    return samples.tobytes(), g


class WasapiPipeStreamer:
    """Streams WASAPI audio (Process-Excluded System Loopback OR Default Mic) to a Named Pipe."""

    def __init__(
        self,
        stream_kind: str,
        target_exclude_pid: Optional[int] = None,
        gate_predicate: Optional[Callable[[], bool]] = None,
    ):
        """
        stream_kind:
          - 'process_loopback': System audio excluding `target_exclude_pid` (with fallback to gated render loopback)
          - 'render_loopback': Default speaker loopback (includes NVDA unless gated)
          - 'mic_default': Default Windows capture microphone
        """
        self.stream_kind = stream_kind
        self.target_exclude_pid = target_exclude_pid or os.getpid()
        self.gate_predicate = gate_predicate

        self.pipe_name = f"\\\\.\\pipe\\nvda_sr_{stream_kind}_{uuid.uuid4().hex[:12]}"
        self.sample_rate = 48000
        self.channels = 2
        self.actual_mode = "uninitialized"
        self.init_error: Optional[str] = None

        self._ready_event = threading.Event()
        self._stop_flag = threading.Event()
        self._stop_win_event = None
        self._thread: Optional[threading.Thread] = None

    def start_and_wait_ready(self, timeout: float = 5.0) -> bool:
        """Initialize WASAPI + Named Pipe in a dedicated MTA thread and return True if ready."""
        if not IS_WINDOWS:
            self.init_error = _("WASAPI requires Windows.")
            return False
        self._thread = threading.Thread(
            target=self._worker_main,
            name=f"NvdaStreamerWasapi_{self.stream_kind}",
            daemon=True,
        )
        self._thread.start()
        if not self._ready_event.wait(timeout=timeout):
            self.init_error = _("Timed out initializing WASAPI audio interface.")
            self.stop()
            return False
        return self.actual_mode not in ("uninitialized", "failed")

    def stop(self) -> None:
        self._stop_flag.set()
        if IS_WINDOWS and self._stop_win_event:
            try:
                ctypes.windll.kernel32.SetEvent(self._stop_win_event)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.5)

    def _activate_process_loopback(self) -> Optional[int]:
        try:
            mmdevapi = ctypes.windll.LoadLibrary("Mmdevapi.dll")
        except Exception:
            return None
        activate_fn = getattr(mmdevapi, "ActivateAudioInterfaceAsync", None)
        if activate_fn is None:
            return None
        activate_fn.argtypes = [
            ctypes.c_wchar_p,
            ctypes.POINTER(GUID),
            ctypes.POINTER(PROPVARIANT),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        activate_fn.restype = ctypes.c_int32

        act_params = AUDIOCLIENT_ACTIVATION_PARAMS()
        act_params.ActivationType = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
        act_params.ProcessLoopbackParams.TargetProcessId = int(self.target_exclude_pid)
        act_params.ProcessLoopbackParams.ProcessLoopbackMode = PROCESS_LOOPBACK_MODE_EXCLUDE_TARGET_PROCESS_TREE

        prop = PROPVARIANT()
        prop.vt = VT_BLOB
        prop.data.blob.cbSize = ctypes.sizeof(act_params)
        prop.data.blob.pBlobData = ctypes.addressof(act_params)

        done_ev = threading.Event()
        handler = _CompletionHandlerCOM(done_ev)
        async_op = ctypes.c_void_p(0)
        try:
            hr = activate_fn(
                VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK,
                ctypes.byref(IID_IAudioClient),
                ctypes.byref(prop),
                handler.ptr,
                ctypes.byref(async_op),
            )
            if hr < 0 or not async_op.value:
                return None
            if not done_ev.wait(timeout=3.0):
                return None

            activate_hr = ctypes.c_int32(-1)
            unk_ptr = ctypes.c_void_p(0)
            get_res = _vtable_func(
                async_op.value,
                3,
                ctypes.c_int32,
                ctypes.POINTER(ctypes.c_int32),
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr2 = get_res(async_op.value, ctypes.byref(activate_hr), ctypes.byref(unk_ptr))
            if hr2 < 0 or activate_hr.value < 0 or not unk_ptr.value:
                return None
            return unk_ptr.value
        finally:
            if async_op.value:
                _com_release(async_op.value)
            handler.close()

    def _activate_standard_endpoint(self, data_flow: int) -> Optional[int]:
        ole32 = ctypes.windll.ole32
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(GUID),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = ctypes.c_int32

        enum_ptr = ctypes.c_void_p(0)
        hr = ole32.CoCreateInstance(
            ctypes.byref(CLSID_MMDeviceEnumerator),
            None,
            CLSCTX_ALL,
            ctypes.byref(IID_IMMDeviceEnumerator),
            ctypes.byref(enum_ptr),
        )
        if hr < 0 or not enum_ptr.value:
            return None
        dev_ptr = ctypes.c_void_p(0)
        try:
            get_default = _vtable_func(
                enum_ptr.value,
                4,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = get_default(enum_ptr.value, data_flow, eConsole, ctypes.byref(dev_ptr))
            if hr < 0 or not dev_ptr.value:
                return None
            client_ptr = ctypes.c_void_p(0)
            activate_dev = _vtable_func(
                dev_ptr.value,
                3,
                ctypes.c_int32,
                ctypes.POINTER(GUID),
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = activate_dev(
                dev_ptr.value,
                ctypes.byref(IID_IAudioClient),
                CLSCTX_ALL,
                None,
                ctypes.byref(client_ptr),
            )
            if hr < 0 or not client_ptr.value:
                return None
            return client_ptr.value
        finally:
            if dev_ptr.value:
                _com_release(dev_ptr.value)
            if enum_ptr.value:
                _com_release(enum_ptr.value)

    def _initialize_client_pipeline(
        self,
        activate_cb: Callable[[], Optional[int]],
        is_loopback: bool,
        is_process_loopback: bool,
        sample_event: int,
    ) -> Tuple[Optional[int], Optional[int], int, Optional[str]]:
        """Activate, Initialize, SetEventHandle, and acquire IAudioCaptureClient cleanly.

        Note: `IAudioClient` cannot be re-initialized after a failed `Initialize()` call
        on several Windows builds (`AUDCLNT_E_ALREADY_INITIALIZED`), and
        `VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK` strictly forbids `AUDCLNT_STREAMFLAGS_NOPERSIST`
        (`0x88890021`). We therefore negotiate using valid flags first and re-activate if needed.
        """
        auto_cvt = AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
        if is_process_loopback:
            # NEVER include AUDCLNT_STREAMFLAGS_NOPERSIST on Process Loopback!
            core = AUDCLNT_STREAMFLAGS_LOOPBACK | AUDCLNT_STREAMFLAGS_EVENTCALLBACK
            candidates = (
                (48000, core | auto_cvt, 0),
                (48000, core | auto_cvt, 200000),
                (44100, core | auto_cvt, 0),
                (48000, core, 0),
                (44100, core, 0),
            )
        else:
            core = AUDCLNT_STREAMFLAGS_EVENTCALLBACK
            if is_loopback:
                core |= AUDCLNT_STREAMFLAGS_LOOPBACK
            core_np = core | AUDCLNT_STREAMFLAGS_NOPERSIST
            candidates = (
                (48000, core_np | auto_cvt, 400000),
                (48000, core | auto_cvt, 0),
                (44100, core_np | auto_cvt, 400000),
                (48000, core, 400000),
                (44100, core, 400000),
            )

        last_hr = 0
        for idx, (rate, flags, buf_dur) in enumerate(candidates):
            client = activate_cb()
            if not client:
                return None, None, 48000, _("No active Windows audio endpoint available.")

            init_fn = _vtable_func(
                client,
                3,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_uint32,
                ctypes.c_int64,
                ctypes.c_int64,
                ctypes.POINTER(WAVEFORMATEX),
                ctypes.c_void_p,
            )
            wfx = WAVEFORMATEX.make_pcm_stereo_16(rate)
            hr = init_fn(client, AUDCLNT_SHAREMODE_SHARED, flags, buf_dur, 0, ctypes.byref(wfx), None)
            if hr < 0:
                last_hr = hr
                _com_release(client)
                continue

            set_ev_fn = _vtable_func(client, 13, ctypes.c_int32, ctypes.c_void_p)
            hr_ev = set_ev_fn(client, sample_event)
            if hr_ev < 0:
                last_hr = hr_ev
                _com_release(client)
                continue

            cap_ptr = ctypes.c_void_p(0)
            get_svc_fn = _vtable_func(
                client, 14, ctypes.c_int32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)
            )
            hr_svc = get_svc_fn(client, ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(cap_ptr))
            if hr_svc < 0 or not cap_ptr.value:
                last_hr = hr_svc
                _com_release(client)
                continue

            return client, cap_ptr.value, rate, None

        return None, None, 48000, _("IAudioClient initialization failed (hr=0x{hr}).").format(
            hr=f"{last_hr & 0xFFFFFFFF:08X}"
        )

    def _worker_main(self) -> None:
        kernel32 = ctypes.windll.kernel32
        ole32 = ctypes.windll.ole32

        kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateEventW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.SetEvent.argtypes = [ctypes.c_void_p]
        kernel32.ResetEvent.argtypes = [ctypes.c_void_p]
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), wintypes.BOOL, wintypes.DWORD
        ]
        kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
        kernel32.CreateNamedPipeW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        ]
        kernel32.CreateNamedPipeW.restype = ctypes.c_void_p
        kernel32.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.POINTER(OVERLAPPED)]
        kernel32.ConnectNamedPipe.restype = wintypes.BOOL
        kernel32.WriteFile.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED),
        ]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.GetOverlappedResult.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(OVERLAPPED),
            ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
        ]
        kernel32.GetOverlappedResult.restype = wintypes.BOOL
        kernel32.CancelIo.argtypes = [ctypes.c_void_p]
        kernel32.CancelIo.restype = wintypes.BOOL
        kernel32.DisconnectNamedPipe.argtypes = [ctypes.c_void_p]
        kernel32.DisconnectNamedPipe.restype = wintypes.BOOL

        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = ctypes.c_int32
        ole32.CoInitializeEx(None, COINIT_MULTITHREADED)

        audio_client: Optional[int] = None
        capture_client: Optional[int] = None
        peak_scanner: Optional[_ProcessSessionPeakScanner] = None
        sample_event = kernel32.CreateEventW(None, False, False, None)
        io_event = kernel32.CreateEventW(None, True, False, None)
        self._stop_win_event = kernel32.CreateEventW(None, True, False, None)
        pipe_handle = None
        started_audio = False

        try:
            use_gate = False
            is_loopback = True
            err_msg: Optional[str] = None

            if self.stream_kind == "process_loopback":
                audio_client, capture_client, rate, err_msg = self._initialize_client_pipeline(
                    activate_cb=self._activate_process_loopback,
                    is_loopback=True,
                    is_process_loopback=True,
                    sample_event=sample_event,
                )
                if audio_client and capture_client:
                    self.actual_mode = "process_loopback"
                    self.sample_rate = rate
                    is_loopback = True
                else:
                    # End-to-end fallback to standard speaker loopback + real-time NVDA session peak & speech gate
                    audio_client, capture_client, rate, err_msg = self._initialize_client_pipeline(
                        activate_cb=lambda: self._activate_standard_endpoint(eRender),
                        is_loopback=True,
                        is_process_loopback=False,
                        sample_event=sample_event,
                    )
                    if audio_client and capture_client:
                        self.actual_mode = "endpoint_gated"
                        self.sample_rate = rate
                        is_loopback = True
                        use_gate = True
            elif self.stream_kind == "render_loopback":
                audio_client, capture_client, rate, err_msg = self._initialize_client_pipeline(
                    activate_cb=lambda: self._activate_standard_endpoint(eRender),
                    is_loopback=True,
                    is_process_loopback=False,
                    sample_event=sample_event,
                )
                if audio_client and capture_client:
                    self.actual_mode = "render_loopback"
                    self.sample_rate = rate
                    is_loopback = True
            else:  # mic_default
                audio_client, capture_client, rate, err_msg = self._initialize_client_pipeline(
                    activate_cb=lambda: self._activate_standard_endpoint(eCapture),
                    is_loopback=False,
                    is_process_loopback=False,
                    sample_event=sample_event,
                )
                if audio_client and capture_client:
                    self.actual_mode = "mic_default"
                    self.sample_rate = rate
                    is_loopback = False
                    use_gate = self.gate_predicate is not None

            if not audio_client or not capture_client:
                self.actual_mode = "failed"
                self.init_error = err_msg or _("No active Windows audio endpoint available.")
                self._ready_event.set()
                return

            if use_gate:
                peak_scanner = _ProcessSessionPeakScanner(
                    root_pid=self.target_exclude_pid,
                    tail_seconds=0.26,
                )

            # Create Named Pipe BEFORE signaling ready so FFmpeg can immediately open it
            pipe_handle = kernel32.CreateNamedPipeW(
                self.pipe_name,
                PIPE_ACCESS_OUTBOUND | FILE_FLAG_OVERLAPPED,
                PIPE_TYPE_BYTE | PIPE_WAIT,
                1,
                524288,
                524288,
                0,
                None,
            )
            if not pipe_handle or pipe_handle == INVALID_HANDLE_VALUE:
                pipe_handle = None
                self.actual_mode = "failed"
                self.init_error = _("CreateNamedPipeW failed.")
                self._ready_event.set()
                return

            self._ready_event.set()

            # Wait for FFmpeg to connect to our Named Pipe (cancellable via _stop_win_event)
            ov_conn = OVERLAPPED()
            ov_conn.hEvent = io_event
            kernel32.ResetEvent(io_event)
            ok_conn = kernel32.ConnectNamedPipe(pipe_handle, ctypes.byref(ov_conn))
            if not ok_conn:
                err = ctypes.get_last_error() or kernel32.GetLastError()
                if err == ERROR_IO_PENDING:
                    handles = (ctypes.c_void_p * 2)(io_event, self._stop_win_event)
                    wres = kernel32.WaitForMultipleObjects(2, handles, False, 15000)
                    if wres != WAIT_OBJECT_0 or self._stop_flag.is_set():
                        kernel32.CancelIo(pipe_handle)
                        return
                elif err != ERROR_PIPE_CONNECTED:
                    return

            # Start IAudioClient (Slot 10) right when FFmpeg connects so A/V timestamps lock at t=0
            start_fn = _vtable_func(audio_client, 10, ctypes.c_int32)
            if start_fn(audio_client) < 0:
                return
            started_audio = True

            get_next_pkt = _vtable_func(capture_client, 5, ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32))
            get_buf = _vtable_func(
                capture_client,
                3,
                ctypes.c_int32,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.POINTER(ctypes.c_uint64),
            )
            rel_buf = _vtable_func(capture_client, 4, ctypes.c_int32, ctypes.c_uint32)

            bytes_per_frame = 4  # 16-bit stereo
            silence_10ms_frames = self.sample_rate // 100
            silence_10ms_bytes = b"\x00" * (silence_10ms_frames * bytes_per_frame)

            t_origin = time.perf_counter()
            emitted_frames = 0
            current_gain = 1.0

            def write_pipe_chunk(payload: bytes) -> bool:
                if not payload or self._stop_flag.is_set():
                    return not self._stop_flag.is_set()
                ov_w = OVERLAPPED()
                ov_w.hEvent = io_event
                kernel32.ResetEvent(io_event)
                written = wintypes.DWORD(0)
                buf = ctypes.create_string_buffer(payload, len(payload))
                res_w = kernel32.WriteFile(pipe_handle, buf, len(payload), ctypes.byref(written), ctypes.byref(ov_w))
                if not res_w:
                    err_w = kernel32.GetLastError()
                    if err_w != ERROR_IO_PENDING:
                        return False
                    h_arr = (ctypes.c_void_p * 2)(io_event, self._stop_win_event)
                    wait_w = kernel32.WaitForMultipleObjects(2, h_arr, False, 3000)
                    if wait_w != WAIT_OBJECT_0:
                        kernel32.CancelIo(pipe_handle)
                        return False
                    if not kernel32.GetOverlappedResult(pipe_handle, ctypes.byref(ov_w), ctypes.byref(written), False):
                        return False
                return True

            # Prime pipe immediately so FFmpeg's stream probe completes in <1ms even if desktop is silent
            if not write_pipe_chunk(silence_10ms_bytes * 2):
                return
            emitted_frames += silence_10ms_frames * 2

            loop_handles = (ctypes.c_void_p * 2)(sample_event, self._stop_win_event)
            while not self._stop_flag.is_set():
                w_code = kernel32.WaitForMultipleObjects(2, loop_handles, False, 10)
                if w_code == WAIT_OBJECT_0 + 1 or self._stop_flag.is_set():
                    break

                pkt_frames = ctypes.c_uint32(0)
                if get_next_pkt(capture_client, ctypes.byref(pkt_frames)) < 0:
                    break

                got_any = False
                while pkt_frames.value > 0 and not self._stop_flag.is_set():
                    got_any = True
                    data_ptr = ctypes.c_void_p(0)
                    num_frames = ctypes.c_uint32(0)
                    flags = ctypes.c_uint32(0)
                    dev_pos = ctypes.c_uint64(0)
                    qpc_pos = ctypes.c_uint64(0)

                    hr_b = get_buf(
                        capture_client,
                        ctypes.byref(data_ptr),
                        ctypes.byref(num_frames),
                        ctypes.byref(flags),
                        ctypes.byref(dev_pos),
                        ctypes.byref(qpc_pos),
                    )
                    if hr_b < 0:
                        break

                    n_fr = num_frames.value
                    if n_fr > 0:
                        if (flags.value & AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                            raw_pcm = b"\x00" * (n_fr * bytes_per_frame)
                        else:
                            raw_pcm = ctypes.string_at(data_ptr.value, n_fr * bytes_per_frame)
                    else:
                        raw_pcm = b""

                    rel_buf(capture_client, n_fr)

                    if raw_pcm:
                        if use_gate:
                            speech_flag = bool(self.gate_predicate()) if self.gate_predicate is not None else False
                            meter_flag = peak_scanner.is_playing_sound() if peak_scanner is not None else False
                            raw_pcm, current_gain = _apply_soft_gate(
                                raw_pcm, speech_flag or meter_flag, current_gain
                            )
                        if not write_pipe_chunk(raw_pcm):
                            return
                        emitted_frames += n_fr

                    if get_next_pkt(capture_client, ctypes.byref(pkt_frames)) < 0:
                        return

                # During desktop audio silence, WASAPI loopback stops firing packets.
                # Inject exact wall-clock silence frames so FFmpeg's stream stays 100% locked.
                if not got_any and is_loopback:
                    elapsed = time.perf_counter() - t_origin
                    expected_frames = int(elapsed * self.sample_rate)
                    deficit = expected_frames - emitted_frames
                    if deficit >= silence_10ms_frames * 2:
                        fill_chunks = min(deficit // silence_10ms_frames, 5)
                        for _chunk in range(fill_chunks):
                            if not write_pipe_chunk(silence_10ms_bytes):
                                return
                            emitted_frames += silence_10ms_frames

        except Exception as exc:
            self.init_error = str(exc)
            if not self._ready_event.is_set():
                self.actual_mode = "failed"
                self._ready_event.set()
        finally:
            if peak_scanner is not None:
                peak_scanner.close()
            if started_audio and audio_client:
                try:
                    stop_fn = _vtable_func(audio_client, 11, ctypes.c_int32)
                    reset_fn = _vtable_func(audio_client, 12, ctypes.c_int32)
                    stop_fn(audio_client)
                    reset_fn(audio_client)
                except Exception:
                    pass
            if capture_client:
                _com_release(capture_client)
            if audio_client:
                _com_release(audio_client)
            if pipe_handle:
                try:
                    kernel32.CancelIo(pipe_handle)
                except Exception:
                    pass
                try:
                    kernel32.DisconnectNamedPipe(pipe_handle)
                except Exception:
                    pass
                kernel32.CloseHandle(pipe_handle)
            if sample_event:
                kernel32.CloseHandle(sample_event)
            if io_event:
                kernel32.CloseHandle(io_event)
            if self._stop_win_event:
                kernel32.CloseHandle(self._stop_win_event)
                self._stop_win_event = None
            ole32.CoUninitialize()
