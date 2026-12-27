# -*- coding: utf-8 -*-
"""Multi-segment Streamer Video + Webcam PiP + NVDA-Excluded Audio Recording Engine."""

from collections import deque
import ctypes
from datetime import datetime
import os
import shutil
import subprocess
import threading
import time
from typing import Callable, Deque, Dict, List, Optional, Tuple

from .configSpec import (
    BORDER_COLORS_RGB,
    get_corner_label,
    get_effective_output_dir,
    get_shape_label,
)
from .i18n import _
from .ffmpegManager import (
    _hidden_popen_kwargs,
    build_encoder_quality_args,
    find_ffmpeg_executable,
    list_dshow_devices,
    resolve_preferred_webcam,
    select_best_h264_encoder,
)
from .overlayAssets import compute_pip_dimensions, generate_streamer_overlay_pngs
from .wasapiLoopback import IS_WINDOWS, WasapiPipeStreamer


STATE_IDLE = "idle"
STATE_COUNTDOWN = "countdown"
STATE_RECORDING = "recording"
STATE_PAUSED = "paused"
STATE_FINALIZING = "finalizing"


class _DEVMODEW(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName", ctypes.c_wchar * 32),
        ("dmSpecVersion", ctypes.c_uint16),
        ("dmDriverVersion", ctypes.c_uint16),
        ("dmSize", ctypes.c_uint16),
        ("dmDriverExtra", ctypes.c_uint16),
        ("dmFields", ctypes.c_uint32),
        ("_union_pad", ctypes.c_ubyte * 16),
        ("dmColor", ctypes.c_int16),
        ("dmDuplex", ctypes.c_int16),
        ("dmYResolution", ctypes.c_int16),
        ("dmTTOption", ctypes.c_int16),
        ("dmCollate", ctypes.c_int16),
        ("dmFormName", ctypes.c_wchar * 32),
        ("dmLogPixels", ctypes.c_uint16),
        ("dmBitsPerPel", ctypes.c_uint32),
        ("dmPelsWidth", ctypes.c_uint32),
        ("dmPelsHeight", ctypes.c_uint32),
        ("dmDisplayFlags", ctypes.c_uint32),
        ("dmDisplayFrequency", ctypes.c_uint32),
    ]


def get_physical_desktop_resolution() -> Tuple[int, int]:
    """Return true physical pixel resolution of the primary monitor (DPI-scaling proof)."""
    if IS_WINDOWS:
        try:
            devmode = _DEVMODEW()
            devmode.dmSize = ctypes.sizeof(_DEVMODEW)
            u32 = ctypes.windll.user32
            u32.EnumDisplaySettingsW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
            u32.EnumDisplaySettingsW.restype = ctypes.c_int32
            if u32.EnumDisplaySettingsW(None, 0xFFFFFFFF, ctypes.byref(devmode)):
                w = int(devmode.dmPelsWidth)
                h = int(devmode.dmPelsHeight)
                if w >= 320 and h >= 240:
                    return (w // 2) * 2, (h // 2) * 2
        except Exception:
            pass
        try:
            w = int(ctypes.windll.user32.GetSystemMetrics(0))
            h = int(ctypes.windll.user32.GetSystemMetrics(1))
            if w >= 320 and h >= 240:
                return (w // 2) * 2, (h // 2) * 2
        except Exception:
            pass
    return 1920, 1080


def format_duration_hms(seconds: float) -> str:
    sec = max(0, int(seconds))
    hrs = sec // 3600
    mins = (sec % 3600) // 60
    rem = sec % 60
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{rem:02d}"
    return f"{mins:02d}:{rem:02d}"


class StreamerRecorderEngine:
    """Thread-safe recording coordinator supporting Start, Pause, Resume, Stop, and Auto-Recovery."""

    def __init__(
        self,
        get_conf_fn: Callable[[], dict],
        is_nvda_speaking_fn: Callable[[], bool],
        notify_user_fn: Callable[[str, bool], None],
        play_cue_fn: Callable[[str], None],
    ):
        self._get_conf = get_conf_fn
        self._is_nvda_speaking = is_nvda_speaking_fn
        self._notify = notify_user_fn
        self._play_cue = play_cue_fn

        self._lock = threading.RLock()
        self.state = STATE_IDLE
        self._cancel_countdown = threading.Event()

        self._session_dir: Optional[str] = None
        self._segments: List[str] = []
        self._final_output_path: Optional[str] = None

        self._ffmpeg_proc: Optional[subprocess.Popen] = None
        self._stderr_lines: Deque[str] = deque(maxlen=80)
        self._ffmpeg_ready_ev = threading.Event()
        self._sys_streamer: Optional[WasapiPipeStreamer] = None
        self._mic_streamer: Optional[WasapiPipeStreamer] = None

        self._accumulated_seconds: float = 0.0
        self._segment_start_mono: Optional[float] = None

        self.active_isolation_summary: str = _("Not active")
        self.active_webcam_summary: str = _("Off")
        self.last_saved_video: Optional[str] = None

    def _get_cache_root(self) -> str:
        try:
            import globalVars
            cfg_root = getattr(globalVars.appArgs, "configPath", None)
            if cfg_root:
                p = os.path.join(cfg_root, "streamerRecorderCache")
                os.makedirs(p, exist_ok=True)
                return p
        except Exception:
            pass
        p = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "nvdaStreamerRecorder")
        os.makedirs(p, exist_ok=True)
        return p

    def get_elapsed_seconds(self) -> float:
        with self._lock:
            total = self._accumulated_seconds
            if self.state == STATE_RECORDING and self._segment_start_mono is not None:
                total += max(0.0, time.monotonic() - self._segment_start_mono)
            return total

    def get_status_report(self) -> str:
        with self._lock:
            st = self.state
            elapsed = format_duration_hms(self.get_elapsed_seconds())
            if st == STATE_IDLE:
                conf = self._get_conf()
                ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
                cam_note = _("Off")
                if conf.get("webcamEnabled", True) and ff:
                    videos, _unused_audios = list_dshow_devices(ff, non_blocking_ui=True)
                    cam = resolve_preferred_webcam(videos, conf.get("webcamDevice", "auto"))
                    cam_note = _("Ready ({cam_name})").format(cam_name=cam["name"]) if cam else _("Scanning or no webcam detected")
                return _(
                    "Ready to record. Webcam: {cam_note}. "
                    "Press NVDA+V then R, or press NVDA+Shift+V to start."
                ).format(cam_note=cam_note)
            if st == STATE_COUNTDOWN:
                return _("Status: Countdown in progress.")
            if st == STATE_PAUSED:
                return _(
                    "Status: Paused at {elapsed}. "
                    "Webcam: {webcam}. Audio: {audio}."
                ).format(
                    elapsed=elapsed,
                    webcam=self.active_webcam_summary,
                    audio=self.active_isolation_summary,
                )
            if st == STATE_FINALIZING:
                return _("Status: Finalizing and saving MP4 video file...")
            return _(
                "Recording video: {elapsed}. "
                "Webcam: {webcam}. Audio: {audio}."
            ).format(
                elapsed=elapsed,
                webcam=self.active_webcam_summary,
                audio=self.active_isolation_summary,
            )

    def start_recording(self) -> None:
        with self._lock:
            if self.state != STATE_IDLE:
                self._notify(_("A recording session is already in progress."), False)
                return
            conf = self._get_conf()
            ffmpeg_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if not ffmpeg_path:
                self._notify(
                    _("FFmpeg encoder was not found. Press NVDA+V then F to install FFmpeg automatically."),
                    True,
                )
                return

            self.state = STATE_COUNTDOWN
            self._cancel_countdown.clear()

        countdown = int(conf.get("countdownSeconds", 3))
        threading.Thread(
            target=self._countdown_and_launch,
            args=(ffmpeg_path, conf, countdown),
            name="NvdaStreamerStartThread",
            daemon=True,
        ).start()

    def _countdown_and_launch(self, ffmpeg_path: str, conf: dict, countdown: int) -> None:
        try:
            if countdown > 0:
                self._notify(_("Recording starts in {seconds} seconds...").format(seconds=countdown), False)
                for _tick in range(countdown, 0, -1):
                    if self._cancel_countdown.is_set():
                        with self._lock:
                            self.state = STATE_IDLE
                        self._notify(_("Recording countdown cancelled."), False)
                        return
                    if conf.get("soundCues", True):
                        self._play_cue("tick")
                    time.sleep(1.0)

            if self._cancel_countdown.is_set():
                with self._lock:
                    self.state = STATE_IDLE
                return

            out_dir = get_effective_output_dir(conf)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            final_mp4 = os.path.join(out_dir, f"Streamer_{stamp}.mp4")
            seg_dir = os.path.join(self._get_cache_root(), "segments", f"session_{stamp}")
            os.makedirs(seg_dir, exist_ok=True)

            with self._lock:
                self._session_dir = seg_dir
                self._segments = []
                self._final_output_path = final_mp4
                self._accumulated_seconds = 0.0
                self._segment_start_mono = None

            ok, err_msg = self._start_new_segment(ffmpeg_path, conf, allow_webcam_retry=True)
            if not ok:
                with self._lock:
                    self.state = STATE_IDLE
                self._cleanup_session_dir()
                self._notify(_("Unable to start recording: {error}").format(error=err_msg), True)
                return

            if conf.get("soundCues", True):
                self._play_cue("start")
            self._notify(
                _("Recording started! Webcam: {webcam}. Audio: {audio}.").format(
                    webcam=self.active_webcam_summary,
                    audio=self.active_isolation_summary,
                ),
                False,
            )
        except Exception as exc:
            with self._lock:
                self.state = STATE_IDLE
            self._notify(_("Failed to initialize recording session: {error}").format(error=exc), True)

    def _resolve_webcam_entry(self, ffmpeg_path: str, conf: dict) -> Optional[Dict[str, str]]:
        if not conf.get("webcamEnabled", True):
            return None
        videos, _unused_audios = list_dshow_devices(ffmpeg_path)
        return resolve_preferred_webcam(videos, conf.get("webcamDevice", "auto"))

    def _start_new_segment(
        self,
        ffmpeg_path: str,
        conf: dict,
        allow_webcam_retry: bool = True,
        use_webcam_friendly_name: bool = False,
        force_disable_webcam: bool = False,
        force_software_encoder: bool = False,
    ) -> Tuple[bool, str]:
        seg_idx = len(self._segments) + 1
        seg_path = os.path.join(self._session_dir, f"seg_{seg_idx:04d}.ts")

        fps = max(15, min(60, int(conf.get("fps", 30))))
        scr_w, scr_h = get_physical_desktop_resolution()

        # 1. Resolve Webcam PiP (prioritizing physical USB/Integrated hardware webcam)
        cam_entry = None if force_disable_webcam else self._resolve_webcam_entry(ffmpeg_path, conf)
        cam_info: Optional[Tuple[str, str]] = None
        mask_png = None
        border_png = None
        pip_w, pip_h = 0, 0
        if cam_entry is not None:
            chosen_id = cam_entry["name"] if use_webcam_friendly_name else cam_entry["alt"]
            cam_info = (chosen_id, cam_entry["name"])
            shape = conf.get("webcamShape", "circle")
            size_key = conf.get("webcamSize", "medium")
            b_color_key = conf.get("webcamBorderColor", "cyan")
            b_rgb = BORDER_COLORS_RGB.get(b_color_key, BORDER_COLORS_RGB["cyan"])[0]
            pip_w, pip_h = compute_pip_dimensions(scr_w, scr_h, size_key, shape)
            overlays_dir = os.path.join(self._get_cache_root(), "overlays")
            mask_png, border_png = generate_streamer_overlay_pngs(
                overlays_dir, pip_w, pip_h, shape, b_color_key, b_rgb
            )
            corner_lbl = get_corner_label(conf.get("webcamCorner", "bottom_right"))
            shape_lbl = get_shape_label(shape)
            self.active_webcam_summary = _("On ({cam_name}, {shape}, {corner})").format(
                cam_name=cam_info[1],
                shape=shape_lbl,
                corner=corner_lbl,
            )
        else:
            if conf.get("webcamEnabled", True) and not force_disable_webcam:
                self.active_webcam_summary = _("No physical webcam found (Full screen only)")
            else:
                self.active_webcam_summary = _("Webcam overlay off")

        # 2. Initialize WASAPI Audio Pipes (System Audio excluding NVDA + Microphone)
        sys_streamer: Optional[WasapiPipeStreamer] = None
        mic_streamer: Optional[WasapiPipeStreamer] = None
        dshow_mic_id: Optional[str] = None

        isolation_notes: List[str] = []
        if conf.get("recordSystemAudio", True) and IS_WINDOWS:
            if conf.get("excludeNvdaAudio", True):
                sys_streamer = WasapiPipeStreamer(
                    stream_kind="process_loopback",
                    target_exclude_pid=os.getpid(),
                    gate_predicate=self._is_nvda_speaking,
                )
            else:
                sys_streamer = WasapiPipeStreamer(stream_kind="render_loopback")

            if sys_streamer.start_and_wait_ready():
                if sys_streamer.actual_mode == "process_loopback":
                    isolation_notes.append(_("Clean system audio (100% NVDA speech excluded)"))
                elif sys_streamer.actual_mode == "endpoint_gated":
                    isolation_notes.append(_("System audio (NVDA speech auto-gated)"))
                else:
                    isolation_notes.append(_("Full system audio"))
            else:
                err_detail = sys_streamer.init_error or _("No active speaker output device")
                sys_streamer.stop()
                sys_streamer = None
                isolation_notes.append(_("System audio unavailable ({error})").format(error=err_detail))

        if conf.get("recordMic", True) and IS_WINDOWS:
            mic_pref = (conf.get("micDevice") or "wasapi_default").strip()
            duck_gate = self._is_nvda_speaking if conf.get("speakerMicDucking", False) else None
            if mic_pref == "wasapi_default" or conf.get("speakerMicDucking", False):
                mic_streamer = WasapiPipeStreamer(
                    stream_kind="mic_default",
                    target_exclude_pid=os.getpid(),
                    gate_predicate=duck_gate,
                )
                if mic_streamer.start_and_wait_ready():
                    if duck_gate is not None:
                        isolation_notes.append(_("Microphone (Speakers anti-echo ducking)"))
                    else:
                        isolation_notes.append(_("Microphone on"))
                else:
                    mic_streamer.stop()
                    mic_streamer = None
            else:
                _unused_videos, audios = list_dshow_devices(ffmpeg_path)
                for a in audios:
                    if mic_pref in (a["alt"], a["name"]):
                        dshow_mic_id = a["alt"]
                        isolation_notes.append(_("Microphone {name}").format(name=a["name"]))
                        break

        self.active_isolation_summary = ", ".join(isolation_notes) if isolation_notes else _("Audio muted")

        # 3. Assemble FFmpeg inputs & filter_complex (100% compatible with FFmpeg 5/6/7/8/9+)
        # Note: `-loglevel info -nostats` prints startup stream headers ("Output #0" / "Press [q]")
        # without per-frame status spam so we can deterministically verify full hardware readiness!
        cmd: List[str] = [ffmpeg_path, "-y", "-hide_banner", "-loglevel", "info", "-nostats"]
        input_idx = 0

        cam_idx = None
        mask_idx = None
        border_idx = None

        # Open Webcam FIRST so USB UVC sensor spinup (0.8s–2.0s) finishes BEFORE desktop & WASAPI pipes start!
        if cam_info is not None and mask_png and border_png:
            cmd.extend([
                "-f", "dshow",
                "-rtbufsize", "128M",
                "-i", f"video={cam_info[0]}",
            ])
            cam_idx = input_idx
            input_idx += 1

        # Input: Desktop Screen (gdigrab)
        cmd.extend([
            "-f", "gdigrab",
            "-framerate", str(fps),
            "-draw_mouse", "1",
            "-i", "desktop",
        ])
        scr_idx = input_idx
        input_idx += 1

        if cam_idx is not None and mask_png and border_png:
            cmd.extend(["-i", mask_png])
            mask_idx = input_idx
            input_idx += 1

            cmd.extend(["-i", border_png])
            border_idx = input_idx
            input_idx += 1

        sys_audio_idx = None
        if sys_streamer is not None:
            cmd.extend([
                "-probesize", "32",
                "-analyzeduration", "0",
                "-f", "s16le",
                "-ar", str(sys_streamer.sample_rate),
                "-ac", "2",
                "-i", sys_streamer.pipe_name,
            ])
            sys_audio_idx = input_idx
            input_idx += 1

        mic_audio_idx = None
        if mic_streamer is not None:
            cmd.extend([
                "-probesize", "32",
                "-analyzeduration", "0",
                "-f", "s16le",
                "-ar", str(mic_streamer.sample_rate),
                "-ac", "2",
                "-i", mic_streamer.pipe_name,
            ])
            mic_audio_idx = input_idx
            input_idx += 1
        elif dshow_mic_id is not None:
            cmd.extend([
                "-f", "dshow",
                "-rtbufsize", "64M",
                "-i", f"audio={dshow_mic_id}",
            ])
            mic_audio_idx = input_idx
            input_idx += 1

        # Build filter_complex with zero-origin PTS normalization across gdigrab, dshow, and PNGs
        filters: List[str] = []
        if cam_idx is not None and mask_idx is not None and border_idx is not None:
            mirror_flt = ",hflip" if conf.get("webcamMirror", True) else ""
            corner = conf.get("webcamCorner", "bottom_right")
            margin = 28
            pos_map = {
                "bottom_right": f"W-w-{margin}:H-h-{margin}",
                "bottom_left": f"{margin}:H-h-{margin}",
                "top_right": f"W-w-{margin}:{margin}",
                "top_left": f"{margin}:{margin}",
            }
            ov_xy = pos_map.get(corner, f"W-w-{margin}:H-h-{margin}")
            filters.append(
                f"[{cam_idx}:v]setpts=PTS-STARTPTS,fps={fps},"
                f"scale={pip_w}:{pip_h}:force_original_aspect_ratio=increase,"
                f"crop={pip_w}:{pip_h}{mirror_flt},format=rgba[cam_raw]"
            )
            filters.append(f"[{mask_idx}:v]format=rgba,alphaextract[mask_a]")
            filters.append("[cam_raw][mask_a]alphamerge[cam_masked]")
            filters.append(f"[cam_masked][{border_idx}:v]overlay=0:0:format=auto[cam_styled]")
            filters.append(f"[{scr_idx}:v]setpts=PTS-STARTPTS,scale=trunc(iw/2)*2:trunc(ih/2)*2[scr]")
            filters.append(f"[scr][cam_styled]overlay={ov_xy}:format=auto,format=yuv420p[vout]")
        else:
            filters.append(f"[{scr_idx}:v]setpts=PTS-STARTPTS,scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]")

        has_audio_out = False
        sys_vol = max(0.0, float(conf.get("systemVolumePercent", 100)) / 100.0)
        mic_vol = max(0.0, float(conf.get("micVolumePercent", 115)) / 100.0)
        mic_hp = "highpass=f=80," if conf.get("micNoiseFilter", True) else ""

        if sys_audio_idx is not None and mic_audio_idx is not None:
            filters.append(
                f"[{sys_audio_idx}:a]aresample=48000:async=1000:first_pts=0,volume={sys_vol:.2f}[sysa]"
            )
            filters.append(
                f"[{mic_audio_idx}:a]{mic_hp}aresample=48000:async=1000:first_pts=0,volume={mic_vol:.2f}[mica]"
            )
            filters.append(
                "[sysa][mica]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                "alimiter=limit=0.95:level=false[aout]"
            )
            has_audio_out = True
        elif sys_audio_idx is not None:
            filters.append(
                f"[{sys_audio_idx}:a]aresample=48000:async=1000:first_pts=0,volume={sys_vol:.2f},"
                "alimiter=limit=0.95:level=false[aout]"
            )
            has_audio_out = True
        elif mic_audio_idx is not None:
            filters.append(
                f"[{mic_audio_idx}:a]{mic_hp}aresample=48000:async=1000:first_pts=0,volume={mic_vol:.2f},"
                "alimiter=limit=0.95:level=false[aout]"
            )
            has_audio_out = True

        cmd.extend(["-filter_complex", ";".join(filters)])
        cmd.extend(["-map", "[vout]"])
        if has_audio_out:
            cmd.extend(["-map", "[aout]"])

        use_hw = bool(conf.get("hardwareEncoder", True)) and not force_software_encoder
        encoder, _unused_flags = select_best_h264_encoder(ffmpeg_path, allow_hw=use_hw)
        cmd.extend(build_encoder_quality_args(encoder, conf.get("videoQuality", "high")))
        cmd.extend(["-g", str(fps * 2)])

        if has_audio_out:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"])

        cmd.extend(["-f", "mpegts", seg_path])

        self._stderr_lines.clear()
        self._ffmpeg_ready_ev.clear()
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                **_hidden_popen_kwargs(),
            )
        except Exception as exc:
            if sys_streamer:
                sys_streamer.stop()
            if mic_streamer:
                mic_streamer.stop()
            return False, str(exc)

        threading.Thread(
            target=self._drain_stderr,
            args=(proc.stderr,),
            name="NvdaFfmpegStderrDrain",
            daemon=True,
        ).start()

        # Wait up to 5.5s for FFmpeg to finish opening Webcam + Screen + WASAPI pipes + Encoder
        deadline = time.monotonic() + (5.5 if cam_info is not None else 2.5)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if self._ffmpeg_ready_ev.wait(timeout=0.1):
                # Give encoder 0.15s after Output #0 header to confirm first packets encode without error
                time.sleep(0.15)
                break

        if proc.poll() is not None:
            if sys_streamer:
                sys_streamer.stop()
            if mic_streamer:
                mic_streamer.stop()
            time.sleep(0.05)
            err_tail = " | ".join(list(self._stderr_lines)[-5:])
            err_low = err_tail.lower()

            if cam_info is not None and allow_webcam_retry and (
                "dshow" in err_low or "video=" in err_low or "device" in err_low or "i/o error" in err_low
            ):
                # Retry once with friendly device name before disabling webcam
                if (
                    not use_webcam_friendly_name
                    and cam_entry is not None
                    and cam_entry["name"] != cam_entry["alt"]
                ):
                    return self._start_new_segment(
                        ffmpeg_path,
                        conf,
                        allow_webcam_retry=True,
                        use_webcam_friendly_name=True,
                        force_disable_webcam=False,
                        force_software_encoder=force_software_encoder,
                    )
                self._notify(
                    _("Webcam ({cam_name}) is busy in another app or unresponsive; switching to screen-only recording.").format(
                        cam_name=cam_info[1]
                    ),
                    False,
                )
                return self._start_new_segment(
                    ffmpeg_path,
                    conf,
                    allow_webcam_retry=False,
                    force_disable_webcam=True,
                    force_software_encoder=force_software_encoder,
                )

            if encoder != "libx264" and not force_software_encoder:
                return self._start_new_segment(
                    ffmpeg_path,
                    conf,
                    allow_webcam_retry=allow_webcam_retry,
                    use_webcam_friendly_name=use_webcam_friendly_name,
                    force_disable_webcam=force_disable_webcam,
                    force_software_encoder=True,
                )
            return False, (err_tail or f"FFmpeg exited with code {proc.returncode}")

        with self._lock:
            self._ffmpeg_proc = proc
            self._sys_streamer = sys_streamer
            self._mic_streamer = mic_streamer
            self._segments.append(seg_path)
            self._segment_start_mono = time.monotonic()
            self.state = STATE_RECORDING

        threading.Thread(
            target=self._watch_unexpected_exit,
            args=(proc,),
            name="NvdaFfmpegWatchdog",
            daemon=True,
        ).start()

        return True, ""

    def _drain_stderr(self, pipe) -> None:
        if pipe is None:
            return
        try:
            for raw in iter(pipe.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_lines.append(line)
                    if "Press [q] to stop" in line or "Output #0," in line:
                        self._ffmpeg_ready_ev.set()
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    def _watch_unexpected_exit(self, proc: subprocess.Popen) -> None:
        proc.wait()
        with self._lock:
            if self._ffmpeg_proc is not proc or self.state != STATE_RECORDING:
                return
            if self._segment_start_mono is not None:
                self._accumulated_seconds += max(0.0, time.monotonic() - self._segment_start_mono)
                self._segment_start_mono = None
            self.state = STATE_FINALIZING

        if self._sys_streamer:
            self._sys_streamer.stop()
        if self._mic_streamer:
            self._mic_streamer.stop()
        self._notify(_("Encoder stopped unexpectedly; recovering and saving recorded video..."), True)
        self._finalize_segments_to_mp4()

    def _stop_active_segment_processes(self) -> None:
        with self._lock:
            proc = self._ffmpeg_proc
            sys_s = self._sys_streamer
            mic_s = self._mic_streamer
            self._ffmpeg_proc = None
            self._sys_streamer = None
            self._mic_streamer = None
            if self._segment_start_mono is not None:
                self._accumulated_seconds += max(0.0, time.monotonic() - self._segment_start_mono)
                self._segment_start_mono = None

        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(b"q\n")
                    proc.stdin.flush()
            except Exception:
                pass

        # Stop WASAPI streams shortly after sending 'q' so FFmpeg flushes cleanly
        time.sleep(0.14)
        if sys_s is not None:
            sys_s.stop()
        if mic_s is not None:
            mic_s.stop()

        if proc is not None:
            try:
                proc.wait(timeout=6.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

    def toggle_pause(self) -> None:
        with self._lock:
            st = self.state
            conf = self._get_conf()

        if st == STATE_RECORDING:
            with self._lock:
                self.state = STATE_PAUSED
            threading.Thread(target=self._do_pause, args=(conf,), daemon=True).start()
        elif st == STATE_PAUSED:
            ffmpeg_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if not ffmpeg_path:
                self._notify(_("FFmpeg was not found to resume recording."), True)
                return
            threading.Thread(target=self._do_resume, args=(ffmpeg_path, conf), daemon=True).start()
        else:
            self._notify(_("Pause or resume is only available during an active recording."), False)

    def _do_pause(self, conf: dict) -> None:
        self._stop_active_segment_processes()
        if conf.get("soundCues", True):
            self._play_cue("pause")
        elapsed = format_duration_hms(self.get_elapsed_seconds())
        self._notify(
            _("Recording paused at {elapsed}. Press NVDA+Alt+V or open NVDA+V to resume.").format(elapsed=elapsed),
            False,
        )

    def _do_resume(self, ffmpeg_path: str, conf: dict) -> None:
        ok, err = self._start_new_segment(ffmpeg_path, conf, allow_webcam_retry=True)
        if ok:
            if conf.get("soundCues", True):
                self._play_cue("resume")
            self._notify(_("Recording resumed!"), False)
        else:
            with self._lock:
                self.state = STATE_PAUSED
            self._notify(_("Unable to resume recording: {error}").format(error=err), True)

    def stop_recording(self, wait_sync: bool = False) -> None:
        with self._lock:
            if self.state == STATE_COUNTDOWN:
                self._cancel_countdown.set()
                return
            if self.state not in (STATE_RECORDING, STATE_PAUSED):
                self._notify(_("No recording session is currently active."), False)
                return
            self.state = STATE_FINALIZING

        if wait_sync:
            self._stop_and_finalize_worker()
        else:
            threading.Thread(
                target=self._stop_and_finalize_worker,
                name="NvdaStreamerStopThread",
                daemon=True,
            ).start()

    def _stop_and_finalize_worker(self) -> None:
        conf = self._get_conf()
        self._stop_active_segment_processes()
        if conf.get("soundCues", True):
            self._play_cue("stop")
        self._notify(_("Finalizing and saving MP4 video file..."), False)
        self._finalize_segments_to_mp4()

    def _finalize_segments_to_mp4(self) -> None:
        conf = self._get_conf()
        ffmpeg_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""))
        with self._lock:
            valid_segs = [s for s in self._segments if os.path.isfile(s) and os.path.getsize(s) > 512]
            final_mp4 = self._final_output_path
            session_dir = self._session_dir

        if not valid_segs or not final_mp4 or not ffmpeg_path:
            with self._lock:
                self.state = STATE_IDLE
            self._cleanup_session_dir()
            self._notify(_("No valid video data was captured to save."), True)
            return

        try:
            os.makedirs(os.path.dirname(final_mp4), exist_ok=True)
            if len(valid_segs) == 1:
                mux_cmd = [
                    ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", valid_segs[0],
                    "-c", "copy", "-bsf:a", "aac_adtstoasc",
                    "-movflags", "+faststart",
                    final_mp4,
                ]
            else:
                concat_txt = os.path.join(session_dir, "concat_segments.txt")
                with open(concat_txt, "w", encoding="utf-8") as fp:
                    for s_path in valid_segs:
                        safe_p = os.path.abspath(s_path).replace("\\", "/").replace("'", "'\\''")
                        fp.write(f"file '{safe_p}'\n")
                mux_cmd = [
                    ffmpeg_path, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "concat", "-safe", "0", "-i", concat_txt,
                    "-c", "copy", "-bsf:a", "aac_adtstoasc",
                    "-movflags", "+faststart",
                    final_mp4,
                ]

            res = subprocess.run(
                mux_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                **_hidden_popen_kwargs(),
            )
            if res.returncode != 0:
                mux_cmd_no_bsf = [arg for arg in mux_cmd if arg not in ("-bsf:a", "aac_adtstoasc")]
                res = subprocess.run(
                    mux_cmd_no_bsf,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                    **_hidden_popen_kwargs(),
                )

            if res.returncode == 0 and os.path.isfile(final_mp4) and os.path.getsize(final_mp4) > 1024:
                self.last_saved_video = final_mp4
                self._cleanup_session_dir()
                fname = os.path.basename(final_mp4)
                self._notify(_("Video saved successfully: {filename}").format(filename=fname), False)
            else:
                fallback_ts = final_mp4[:-4] + ".ts"
                shutil.copy2(valid_segs[0], fallback_ts)
                self.last_saved_video = fallback_ts
                self._notify(
                    _("Saved fallback recording to: {filename}").format(
                        filename=os.path.basename(fallback_ts)
                    ),
                    False,
                )
        except Exception as exc:
            self._notify(_("Error packaging MP4 file: {error}").format(error=exc), True)
        finally:
            with self._lock:
                self.state = STATE_IDLE

    def _cleanup_session_dir(self) -> None:
        with self._lock:
            s_dir = self._session_dir
            self._session_dir = None
        if s_dir and os.path.isdir(s_dir):
            shutil.rmtree(s_dir, ignore_errors=True)

    def shutdown(self) -> None:
        """Gracefully finalize any in-progress recording when NVDA exits or reloads plugins."""
        with self._lock:
            if self.state == STATE_COUNTDOWN:
                self._cancel_countdown.set()
                return
            if self.state in (STATE_RECORDING, STATE_PAUSED):
                self.stop_recording(wait_sync=True)
