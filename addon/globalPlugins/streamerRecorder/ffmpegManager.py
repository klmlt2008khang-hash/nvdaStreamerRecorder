# -*- coding: utf-8 -*-
"""FFmpeg binary discovery, 1-click installer, DirectShow scanner (FFmpeg 4–9+), and Webcam Voice Assistant."""

import glob
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from typing import Callable, Dict, List, Optional, Tuple

from .i18n import _

IS_WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

FFMPEG_DOWNLOAD_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]

_CACHE_LOCK = threading.RLock()
_CACHED_FFMPEG_PATH: Optional[str] = None
_CACHED_HW_ENCODER: Optional[str] = None
_CACHED_DSHOW_VIDEOS: List[Dict[str, str]] = []
_CACHED_DSHOW_AUDIOS: List[Dict[str, str]] = []
_CACHED_DSHOW_MONO: float = 0.0
_WARMING_IN_PROGRESS: bool = False
_DSHOW_CACHE_TTL_SEC: float = 30.0

_VIRTUAL_CAM_KEYWORDS = (
    "obs virtual",
    "virtual camera",
    "virtual cam",
    "manycam",
    "snap camera",
    "xsplit",
    "vmix",
    "nvidia broadcast",
    "prism live",
    "animaze",
    "vtube",
)


def _hidden_popen_kwargs() -> dict:
    if not IS_WINDOWS:
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": CREATE_NO_WINDOW,
        "startupinfo": si,
    }


def get_addon_bin_dir() -> str:
    """Return persistent writable folder for FFmpeg inside NVDA user config."""
    try:
        import globalVars
        cfg_root = getattr(globalVars.appArgs, "configPath", None)
        if cfg_root:
            d = os.path.join(cfg_root, "streamerRecorderCache", "bin")
            os.makedirs(d, exist_ok=True)
            return d
    except Exception:
        pass
    fallback = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "nvdaStreamerRecorder", "bin")
    os.makedirs(fallback, exist_ok=True)
    return fallback


def find_ffmpeg_executable(custom_path: str = "", non_blocking_ui: bool = False) -> Optional[str]:
    """Locate a working ffmpeg executable without popping up any console window.

    Caches the verified executable path so NVDA MainThread lookups complete in <0.02ms.
    """
    global _CACHED_FFMPEG_PATH
    with _CACHE_LOCK:
        if custom_path and os.path.isfile(custom_path):
            if _CACHED_FFMPEG_PATH and os.path.normcase(_CACHED_FFMPEG_PATH) == os.path.normcase(custom_path):
                return _CACHED_FFMPEG_PATH
        elif _CACHED_FFMPEG_PATH and os.path.isfile(_CACHED_FFMPEG_PATH):
            return _CACHED_FFMPEG_PATH

    if non_blocking_ui:
        warm_ffmpeg_and_devices_async(custom_path)
        # Fast file-existence check without spawning subprocess on MainThread
        if custom_path and os.path.isfile(custom_path):
            return custom_path
        which_fast = shutil.which("ffmpeg")
        if which_fast and os.path.isfile(which_fast):
            return which_fast
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            wg = os.path.join(local_app, "Microsoft", "WinGet", "Links", "ffmpeg.exe")
            if os.path.isfile(wg):
                return wg
        bundled = os.path.join(get_addon_bin_dir(), "ffmpeg.exe" if IS_WINDOWS else "ffmpeg")
        if os.path.isfile(bundled):
            return bundled
        return None

    candidates: List[str] = []
    if custom_path and os.path.isfile(custom_path):
        candidates.append(custom_path)

    exe_name = "ffmpeg.exe" if IS_WINDOWS else "ffmpeg"

    # 1. Bundled inside add-on folder or NVDA user cache
    here = os.path.dirname(os.path.abspath(__file__))
    addon_root = os.path.abspath(os.path.join(here, "..", ".."))
    candidates.append(os.path.join(addon_root, "bin", exe_name))
    candidates.append(os.path.join(get_addon_bin_dir(), exe_name))

    # 2. System PATH
    which_hit = shutil.which("ffmpeg")
    if which_hit:
        candidates.append(which_hit)

    # 3. Common Windows package managers & creator apps
    if IS_WINDOWS:
        local_app = os.environ.get("LOCALAPPDATA", "")
        user_prof = os.path.expanduser("~")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

        if local_app:
            candidates.append(os.path.join(local_app, "Microsoft", "WinGet", "Links", "ffmpeg.exe"))
            winget_glob = os.path.join(local_app, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "**", "ffmpeg.exe")
            candidates.extend(glob.glob(winget_glob, recursive=True))
        candidates.extend([
            os.path.join(user_prof, "scoop", "apps", "ffmpeg", "current", "bin", "ffmpeg.exe"),
            r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
            r"C:\ffmpeg\bin\ffmpeg.exe",
            os.path.join(prog_files, "ShareX", "Tools", "ffmpeg.exe"),
            os.path.join(prog_files, "ffmpeg", "bin", "ffmpeg.exe"),
            os.path.join(prog_x86, "ffmpeg", "bin", "ffmpeg.exe"),
        ])

    seen = set()
    for path in candidates:
        if not path:
            continue
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen or not os.path.isfile(path):
            continue
        seen.add(norm)
        try:
            res = subprocess.run(
                [path, "-version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4,
                **_hidden_popen_kwargs(),
            )
            if res.returncode == 0:
                with _CACHE_LOCK:
                    _CACHED_FFMPEG_PATH = path
                return path
        except Exception:
            continue
    return None


def download_ffmpeg_async(
    on_progress: Callable[[int, str], None],
    on_complete: Callable[[bool, str], None],
) -> threading.Thread:
    """Download and extract static Windows x64 ffmpeg.exe in background with speech progress."""

    def _worker():
        dest_dir = get_addon_bin_dir()
        dest_exe = os.path.join(dest_dir, "ffmpeg.exe")
        tmp_fd, tmp_zip = tempfile.mkstemp(suffix=".zip", prefix="nvda_ffmpeg_")
        os.close(tmp_fd)
        ctx = ssl.create_default_context()
        last_err = ""

        try:
            downloaded = False
            for url in FFMPEG_DOWNLOAD_URLS:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "NVDAStreamerRecorder/1.1"})
                    with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
                        total = int(resp.headers.get("Content-Length") or 0)
                        read_bytes = 0
                        last_milestone = -1
                        with open(tmp_zip, "wb") as out_fp:
                            while True:
                                chunk = resp.read(131072)
                                if not chunk:
                                    break
                                out_fp.write(chunk)
                                read_bytes += len(chunk)
                                if total > 0:
                                    pct = int((read_bytes * 100) / total)
                                    milestone = (pct // 20) * 20
                                    if milestone > last_milestone and milestone in (20, 40, 60, 80):
                                        last_milestone = milestone
                                        on_progress(pct, _("Downloading FFmpeg encoder: {pct}%").format(pct=pct))
                    downloaded = True
                    break
                except Exception as exc:
                    last_err = str(exc)
                    continue

            if not downloaded:
                on_complete(
                    False,
                    _("Unable to automatically download FFmpeg ({error}). Please check your internet connection.").format(
                        error=last_err
                    ),
                )
                return

            on_progress(90, _("Extracting FFmpeg encoder..."))
            extracted = False
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                for member in zf.infolist():
                    base = os.path.basename(member.filename).lower()
                    if base == "ffmpeg.exe" and not member.is_dir():
                        with zf.open(member, "r") as src, open(dest_exe, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                        extracted = True
                        break

            if not extracted or not os.path.isfile(dest_exe):
                on_complete(False, _("Downloaded archive does not contain a valid ffmpeg.exe."))
                return

            on_complete(True, dest_exe)
        except Exception as exc:
            on_complete(False, _("Error installing FFmpeg: {error}").format(error=exc))
        finally:
            try:
                if os.path.exists(tmp_zip):
                    os.remove(tmp_zip)
            except OSError:
                pass

    t = threading.Thread(target=_worker, name="NvdaFfmpegDownloader", daemon=True)
    t.start()
    return t


def is_physical_webcam_entry(entry: Dict[str, str]) -> bool:
    """Return True if a DirectShow video device represents a physical USB/integrated camera."""
    alt_low = (entry.get("alt") or "").lower()
    name_low = (entry.get("name") or "").lower()
    if any(k in name_low for k in _VIRTUAL_CAM_KEYWORDS):
        return False
    if "@device_pnp_" in alt_low:
        return True
    if "@device_sw_" in alt_low:
        return False
    return True


def parse_dshow_devices_output(stderr_text: str) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Parse FFmpeg 4/5 section-based AND FFmpeg 6/7/8/9+ (`[dshow]` or `[in#0]`) DirectShow device listings.

    Returns `(video_devices, audio_devices)` where physical hardware webcams are prioritized
    before virtual software cameras, and each item is `{'name': friendly_name, 'alt': alt_or_friendly_id}`.
    """
    videos: List[Dict[str, str]] = []
    audios: List[Dict[str, str]] = []

    current_section: Optional[str] = None
    last_entry: Optional[Dict[str, str]] = None

    # Strip optional FFmpeg log context prefix such as `[dshow @ 0000...]` or `[in#0 @ 0000...]`
    prefix_re = re.compile(r"^\s*(?:\[[^\]]+\]\s*)+")
    dev_re = re.compile(r'^"([^"]+)"(?:\s*\((video|audio|none)\))?\s*$', re.IGNORECASE)
    alt_re = re.compile(r'^Alternative name\s+"([^"]+)"\s*$', re.IGNORECASE)

    for raw_line in stderr_text.splitlines():
        if not raw_line.strip():
            continue
        cleaned = prefix_re.sub("", raw_line).strip()
        if not cleaned:
            continue

        lower = cleaned.lower()
        if "directshow video devices" in lower:
            current_section = "video"
            last_entry = None
            continue
        if "directshow audio devices" in lower:
            current_section = "audio"
            last_entry = None
            continue
        if "could not enumerate" in lower or "no video devices" in lower or "no audio devices" in lower:
            last_entry = None
            continue

        m_alt = alt_re.match(cleaned)
        if m_alt:
            if last_entry is not None:
                last_entry["alt"] = m_alt.group(1)
                last_entry = None
            continue

        m_dev = dev_re.match(cleaned)
        if m_dev:
            friendly = m_dev.group(1)
            inline_kind = (m_dev.group(2) or "").lower()
            if inline_kind == "none":
                last_entry = None
                continue
            kind = inline_kind if inline_kind in ("video", "audio") else current_section
            entry = {"name": friendly, "alt": friendly}
            if kind == "video":
                videos.append(entry)
                last_entry = entry
            elif kind == "audio":
                audios.append(entry)
                last_entry = entry
            else:
                last_entry = None

    # Prioritize real physical USB/Integrated hardware webcams over virtual software cameras
    videos.sort(key=lambda e: 0 if is_physical_webcam_entry(e) else 1)
    return videos, audios


def list_dshow_devices(
    ffmpeg_path: str,
    force_refresh: bool = False,
    non_blocking_ui: bool = False,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Query Windows DirectShow webcams and microphones via FFmpeg (supports FFmpeg 4 through 9+).

    When `non_blocking_ui=True`, returns cached devices immediately (<0.01ms) and refreshes in background
    so NVDA's MainThread is never blocked by DirectShow enumeration.
    """
    global _CACHED_DSHOW_VIDEOS, _CACHED_DSHOW_AUDIOS, _CACHED_DSHOW_MONO
    if not ffmpeg_path or not IS_WINDOWS:
        return [], []

    now = time.monotonic()
    with _CACHE_LOCK:
        has_cache = _CACHED_DSHOW_MONO > 0.0
        cache_fresh = has_cache and ((now - _CACHED_DSHOW_MONO) < _DSHOW_CACHE_TTL_SEC)
        if not force_refresh and cache_fresh:
            return list(_CACHED_DSHOW_VIDEOS), list(_CACHED_DSHOW_AUDIOS)
        if non_blocking_ui:
            warm_ffmpeg_and_devices_async(ffmpeg_path)
            return list(_CACHED_DSHOW_VIDEOS), list(_CACHED_DSHOW_AUDIOS)

    try:
        res = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=6,
            **_hidden_popen_kwargs(),
        )
        combined = (
            res.stderr.decode("utf-8", errors="replace")
            + "\n"
            + res.stdout.decode("utf-8", errors="replace")
        )
        vids, auds = parse_dshow_devices_output(combined)
        with _CACHE_LOCK:
            _CACHED_DSHOW_VIDEOS = list(vids)
            _CACHED_DSHOW_AUDIOS = list(auds)
            _CACHED_DSHOW_MONO = time.monotonic()
        return vids, auds
    except Exception:
        with _CACHE_LOCK:
            return list(_CACHED_DSHOW_VIDEOS), list(_CACHED_DSHOW_AUDIOS)


def warm_ffmpeg_and_devices_async(custom_path: str = "") -> None:
    """Pre-warm FFmpeg path, DirectShow camera/mic cache, and GPU H.264 encoder in background."""
    global _WARMING_IN_PROGRESS
    with _CACHE_LOCK:
        if _WARMING_IN_PROGRESS:
            return
        _WARMING_IN_PROGRESS = True

    def _bg():
        global _WARMING_IN_PROGRESS
        try:
            ff = find_ffmpeg_executable(custom_path, non_blocking_ui=False)
            if ff:
                list_dshow_devices(ff, force_refresh=True, non_blocking_ui=False)
                select_best_h264_encoder(ff, allow_hw=True)
        except Exception:
            pass
        finally:
            with _CACHE_LOCK:
                _WARMING_IN_PROGRESS = False

    threading.Thread(target=_bg, name="NvdaStreamerCacheWarmup", daemon=True).start()


def resolve_preferred_webcam(
    videos: List[Dict[str, str]],
    wanted_id_or_name: str = "auto",
) -> Optional[Dict[str, str]]:
    """Select user's requested webcam or best physical hardware webcam when set to `auto`."""
    if not videos:
        return None
    wanted = (wanted_id_or_name or "auto").strip()
    if wanted and wanted != "auto":
        for v in videos:
            if wanted in (v["alt"], v["name"]):
                return v
    # `videos` is already sorted with physical cameras first
    return videos[0]


def select_best_h264_encoder(ffmpeg_path: str, allow_hw: bool = True) -> Tuple[str, List[str]]:
    """Probe and cache a working H.264 encoder, falling back cleanly to libx264."""
    global _CACHED_HW_ENCODER
    if not allow_hw:
        return "libx264", []

    if _CACHED_HW_ENCODER is not None:
        return _CACHED_HW_ENCODER, []

    for enc in ("h264_nvenc", "h264_qsv", "h264_amf"):
        try:
            probe = subprocess.run(
                [
                    ffmpeg_path, "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=black:s=128x128:r=30:d=0.1",
                    "-frames:v", "1", "-pix_fmt", "yuv420p",
                    "-c:v", enc, "-f", "null", "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=3,
                **_hidden_popen_kwargs(),
            )
            if probe.returncode == 0:
                _CACHED_HW_ENCODER = enc
                return enc, []
        except Exception:
            continue

    _CACHED_HW_ENCODER = "libx264"
    return "libx264", []


def build_encoder_quality_args(encoder: str, quality_key: str) -> List[str]:
    """Return optimal low-latency H.264 flags for the chosen encoder and quality tier."""
    crf_map = {"balanced": "25", "high": "20", "ultra": "16"}
    crf = crf_map.get(quality_key, "20")

    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", crf, "-pix_fmt", "yuv420p"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-global_quality", crf, "-pix_fmt", "yuv420p"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-rc", "cqp", "-qp_i", crf, "-qp_p", crf, "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", crf, "-pix_fmt", "yuv420p"]


def analyze_webcam_frames_rgb(
    frame1_rgb: bytes,
    frame2_rgb: Optional[bytes],
    width: int = 96,
    height: int = 72,
    cam_name: str = "Webcam",
) -> str:
    """Pure-Python lighting & framing analyzer designed for blind NVDA streamers."""
    expected_len = width * height * 3
    if len(frame1_rgb) < expected_len:
        return _("Unable to read image frames from webcam.")

    total_lum = 0.0
    n_px = width * height
    has_f2 = frame2_rgb is not None and len(frame2_rgb) >= expected_len

    sum_wx = 0.0
    sum_wy = 0.0
    sum_w = 0.0

    for y in range(height):
        row_off = y * width * 3
        for x in range(width):
            idx = row_off + x * 3
            r1, g1, b1 = frame1_rgb[idx], frame1_rgb[idx + 1], frame1_rgb[idx + 2]
            lum = 0.299 * r1 + 0.587 * g1 + 0.114 * b1
            total_lum += lum

            motion = 0.0
            if has_f2:
                r2, g2, b2 = frame2_rgb[idx], frame2_rgb[idx + 1], frame2_rgb[idx + 2]
                motion = (abs(r1 - r2) + abs(g1 - g2) + abs(b1 - b2)) / 3.0

            edge = 0.0
            if 0 < x < width - 1 and 0 < y < height - 1:
                idx_r = idx + 3
                idx_d = idx + width * 3
                lum_r = 0.299 * frame1_rgb[idx_r] + 0.587 * frame1_rgb[idx_r + 1] + 0.114 * frame1_rgb[idx_r + 2]
                lum_d = 0.299 * frame1_rgb[idx_d] + 0.587 * frame1_rgb[idx_d + 1] + 0.114 * frame1_rgb[idx_d + 2]
                edge = abs(lum - lum_r) + abs(lum - lum_d)

            weight = motion * 3.0 + (edge if edge > 18.0 else 0.0)
            if weight > 6.0:
                sum_wx += x * weight
                sum_wy += y * weight
                sum_w += weight

    avg_lum = total_lum / float(max(1, n_px))
    pct_bright = int(round((avg_lum / 255.0) * 100))

    if avg_lum < 10.0:
        return _(
            "Warning ({cam_name}): Frame is completely dark (brightness below 4%). "
            "Check whether your webcam privacy shutter is closed or turn on room lighting."
        ).format(cam_name=cam_name)

    if avg_lum < 42.0:
        light_msg = _("Lighting is dim ({pct}%). Adding front lighting will improve clarity.").format(pct=pct_bright)
    elif avg_lum > 222.0:
        light_msg = _("Lighting is overexposed ({pct}%). Avoid sitting directly in front of bright sunlight.").format(pct=pct_bright)
    else:
        light_msg = _("Lighting is well balanced ({pct}%).").format(pct=pct_bright)

    if sum_w < 150.0:
        pos_msg = _("Image is steady. Tilt your head slightly and run the check again to confirm face centering.")
    else:
        cx_norm = (sum_wx / sum_w) / float(width)
        cy_norm = (sum_wy / sum_w) / float(height)
        horiz_ok = 0.34 <= cx_norm <= 0.66
        horiz = _("horizontally centered") if horiz_ok else _("slightly off-center horizontally; shift slightly toward the center")

        vert_ok = True
        vert = _("good vertical height")
        if cy_norm < 0.25:
            vert_ok = False
            vert = _("head is close to the top edge; tilt the screen slightly down")
        elif cy_norm > 0.72:
            vert_ok = False
            vert = _("framing is low near the bottom edge; tilt the camera slightly up")

        if horiz_ok and vert_ok:
            pos_msg = _("You are well-centered inside the Streamer webcam frame!")
        else:
            pos_msg = _("Framing: {horiz}, {vert}.").format(horiz=horiz, vert=vert)

    return _("{cam_name} is active and working! {light_msg} {pos_msg}").format(
        cam_name=cam_name,
        light_msg=light_msg,
        pos_msg=pos_msg,
    )


def check_webcam_framing_and_lighting(ffmpeg_path: str, webcam_alt_or_name: str) -> str:
    """Capture 6 warmup frames at 10fps (~0.6s auto-exposure settle) and report spoken guidance."""
    if not ffmpeg_path:
        return _("FFmpeg is not installed yet. Install it first from the NVDA+V menu.")

    videos, _unused_audios = list_dshow_devices(ffmpeg_path)
    cam = resolve_preferred_webcam(videos, webcam_alt_or_name)
    if cam is None:
        return _(
            "No physical webcam was found via Windows DirectShow. "
            "Check your keyboard camera switch or Windows Settings > Privacy > Camera permissions."
        )

    w, h = 96, 72
    frame_bytes = w * h * 3
    # Try alternative device ID first, then friendly device name as fallback
    candidates = [cam["alt"]]
    if cam["name"] != cam["alt"]:
        candidates.append(cam["name"])

    for dev_id in candidates:
        try:
            cmd = [
                ffmpeg_path, "-hide_banner", "-loglevel", "error",
                "-f", "dshow", "-rtbufsize", "32M", "-i", f"video={dev_id}",
                "-vf", f"fps=10,scale={w}:{h}",
                "-frames:v", "6",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
            ]
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                **_hidden_popen_kwargs(),
            )
            raw = res.stdout
            n_frames = len(raw) // frame_bytes
            if res.returncode == 0 and n_frames >= 1:
                # Use the last frame(s) so USB UVC auto-exposure has fully warmed up!
                f_last = raw[(n_frames - 1) * frame_bytes : n_frames * frame_bytes]
                f_prev = raw[(n_frames - 2) * frame_bytes : (n_frames - 1) * frame_bytes] if n_frames >= 2 else None
                return analyze_webcam_frames_rgb(f_last, f_prev, w, h, cam_name=cam["name"])
        except subprocess.TimeoutExpired:
            return _(
                "Webcam ({cam_name}) took too long to respond. Check the cable or close apps currently using the camera."
            ).format(cam_name=cam["name"])
        except Exception:
            continue

    return _(
        "Detected {cam_name}, but could not open the video stream. "
        "Another app (such as Zoom, Teams, Camera, or a browser) may be using it exclusively."
    ).format(cam_name=cam["name"])
