# -*- coding: utf-8 -*-
"""NVDA Global Plugin: NVDA Streamer Video Recorder v1.1.0 (NVDA+V Single-Key Command Layer).

Workflow:
- Press `NVDA+V` once to enter the instant single-key command layer (focus stays in your current app!).
- Then press a single key:
    R / Space : Bắt đầu quay / Dừng quay và lưu video MP4
    P         : Tạm dừng / Tiếp tục quay
    T         : Đọc thời gian đã quay, trạng thái Webcam & tách âm NVDA
    W         : Bật / Tắt góc Webcam Streamer
    G         : Đổi vị trí góc Webcam (4 góc màn hình)
    C         : Đổi kiểu khung Webcam (Tròn Bubble / Bo góc 16:9 / Chữ nhật)
    Z         : Đổi kích thước góc Webcam (Nhỏ / Vừa / Lớn)
    K         : Kiểm tra góc mặt & độ sáng Webcam bằng giọng nói
    M         : Bật / Tắt thu giọng nói từ Micro
    A         : Bật / Tắt thu âm thanh máy tính
    N         : Chuyển chế độ chống lọt tiếng NVDA (Chuẩn Tai nghe / Tối đa Loa ngoài / Tắt)
    O         : Mở thư mục chứa video đã quay
    S         : Mở hộp thoại Cài đặt chuyên sâu
    U         : Mở bảng menu danh sách trực quan
    F         : Tải và cài đặt tự động bộ mã hóa FFmpeg
    B         : Chuyển bố cục màn hình trình duyệt (chức năng NVDA+V gốc)
    H / F1    : Nghe danh sách phím tắt đơn (hiển thị cửa sổ văn bản dễ đọc)
    Esc       : Hủy chế độ phím lệnh
"""

import inspect
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import addonHandler
import api
import globalPluginHandler
import globalVars
import gui
from gui import settingsDialogs
from scriptHandler import script
import tones
import ui
import wx

try:
    addonHandler.initTranslation()
except Exception:
    pass

if "_" not in globals():
    def _(s: str) -> str:  # type: ignore
        return s

from .configSpec import (
    CORNER_LABELS,
    CORNER_ORDER,
    SHAPE_LABELS,
    SHAPE_ORDER,
    SIZE_LABELS,
    SIZE_ORDER,
    get_effective_output_dir,
    get_plugin_config,
)
from .ffmpegManager import (
    check_webcam_framing_and_lighting,
    find_ffmpeg_executable,
    list_dshow_devices,
    resolve_preferred_webcam,
    warm_ffmpeg_and_devices_async,
)
from .recorderEngine import (
    STATE_COUNTDOWN,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_RECORDING,
    StreamerRecorderEngine,
)
from .studioGui import (
    StreamerSettingsPanel,
    open_standalone_settings,
    safe_message_box,
    show_studio_quick_hub,
    trigger_ffmpeg_auto_install,
)

IS_WINDOWS = sys.platform == "win32"
LAYER_TIMEOUT_MS = 12000

LAYER_HELP_TEXT = (
    "NVDA STREAMER VIDEO RECORDER v1.1.0 — Sáng lập bởi Nguyễn Văn Khang\n"
    "Email trợ giúp chính thức: k90421173@gmail.com\n\n"
    "DANH SÁCH PHÍM LỆNH ĐƠN SAU KHI ẤN NVDA+V:\n"
    "- R hoặc Phím cách (Space): Bắt đầu quay mới / Dừng quay và lưu tệp MP4.\n"
    "- P: Tạm dừng hoặc Tiếp tục phiên quay hiện tại.\n"
    "- T: Đọc thời lượng đã quay, tên Webcam vật lý và chế độ âm thanh.\n"
    "- W: Bật hoặc Tắt góc Webcam Streamer.\n"
    "- G: Đổi vị trí góc đặt Webcam (Dưới-Phải, Dưới-Trái, Trên-Trái, Trên-Phải).\n"
    "- C: Đổi kiểu khung Webcam (Hình tròn Bubble, Chữ nhật bo góc 16:9, Chữ nhật phẳng).\n"
    "- Z: Đổi kích thước góc Webcam (Nhỏ 18%, Vừa 24%, Lớn 32%).\n"
    "- K: Kiểm tra góc mặt và độ sáng Webcam vật lý bằng giọng nói.\n"
    "- M: Bật hoặc Tắt thu giọng nói từ Micro (Tắt Micro nếu chỉ muốn thu âm thanh gốc máy tính).\n"
    "- A: Bật hoặc Tắt thu âm thanh máy tính (Video, Nhạc, Trình duyệt, Game).\n"
    "- N: Đổi chế độ chống lọt tiếng NVDA (Chuẩn Tai nghe / Tối đa cho Loa ngoài / Tắt).\n"
    "- O: Mở thư mục lưu video đã quay.\n"
    "- S: Mở hộp thoại Cài đặt chuyên sâu.\n"
    "- U (hoặc ấn NVDA+V hai lần): Mở bảng điều khiển dạng danh sách mũi tên Lên/Xuống.\n"
    "- F: Tải và cài đặt tự động bộ mã hóa FFmpeg.\n"
    "- B: Bật/tắt bố cục màn hình trình duyệt (chức năng NVDA+V gốc khi lướt web).\n"
    "- H hoặc F1: Mở bảng trợ giúp phím tắt này.\n"
    "- Esc: Thoát lớp phím lệnh.\n\n"
    "MẸO THU ÂM THANH MÁY TÍNH SẠCH 100% KHÔNG TIẾNG NVDA:\n"
    "1. Khi bật chống lọt tiếng NVDA (mặc định), Add-on tách tiếng NVDA ngay ở nhân Windows WASAPI,\n"
    "   giữ nguyên 100% âm thanh video/nhạc trên máy tính mà không hề có giọng đọc NVDA.\n"
    "2. Nếu bạn dùng Loa ngoài laptop (không đeo tai nghe): Hãy bật chế độ 'Loa ngoài' (phím N)\n"
    "   để Micro tự ngắt khi NVDA phát tiếng ra loa, hoặc ấn phím M tắt Micro nếu bạn không thuyết minh.\n\n"
    "TRỢ GIÚP & BẢN QUYỀN: Nguyễn Văn Khang — Email: k90421173@gmail.com"
)


def _compat_script(**kwargs):
    """Support `speakOnDemand` on NVDA 2024.1–2026.3+ while staying compatible with NVDA 2023.x."""
    try:
        sig = inspect.signature(script)
        if "speakOnDemand" not in sig.parameters:
            kwargs.pop("speakOnDemand", None)
    except Exception:
        kwargs.pop("speakOnDemand", None)
    return script(**kwargs)


def _extract_unmodified_key(gesture) -> Optional[str]:
    """Extract normalized key name from an InputGesture if no Ctrl/Alt/Win/NVDA modifiers are held."""
    idents = getattr(gesture, "identifiers", None) or []
    for raw_id in idents:
        if ":" not in raw_id:
            continue
        prefix, key_part = raw_id.split(":", 1)
        if not prefix.lower().startswith("kb"):
            continue
        k_norm = key_part.strip().lower()
        if k_norm in ("nvda+v", "nvda+shift+v", "nvda+alt+v", "nvda+control+v"):
            return k_norm
        if "+" not in k_norm:
            return k_norm
    return None


class _SpeechActivityTracker:
    """Tracks real-time NVDA speech & sound output across all synths (including googleTtsForNvda).

    Hooks `speech.pre_speech`, `speech.extensions.pre_speech`, `synthDriverHandler.pre_synthSpeak`,
    `synthDriverHandler.synthDoneSpeaking`, `speech.speechCanceled`, and `nvwave.decide_playWaveFile`,
    combined with a safety watchdog so acoustic speaker-ducking can never stick or miss utterances.
    """

    def __init__(self) -> None:
        self._speaking = False
        self._speak_started_mono = 0.0
        self._last_done_mono = 0.0
        self._hooks: List[Tuple[Any, Callable]] = []
        self._lock = threading.Lock()

    def _try_register(self, ext_point: Any, handler: Callable) -> None:
        if ext_point is None or not hasattr(ext_point, "register"):
            return
        for existing_ep, _ in self._hooks:
            if existing_ep is ext_point:
                return
        try:
            ext_point.register(handler)
            self._hooks.append((ext_point, handler))
        except Exception:
            pass

    def register(self) -> None:
        try:
            import synthDriverHandler
            self._try_register(getattr(synthDriverHandler, "pre_synthSpeak", None), self._on_pre_speak)
            self._try_register(getattr(synthDriverHandler, "synthDoneSpeaking", None), self._on_done_speaking)
        except Exception:
            pass

        try:
            import speech
            self._try_register(getattr(speech, "pre_speech", None), self._on_pre_speak)
            self._try_register(getattr(speech, "speechCanceled", None), self._on_speech_canceled)
        except Exception:
            pass

        try:
            from speech import extensions as speech_ext
            self._try_register(getattr(speech_ext, "pre_speech", None), self._on_pre_speak)
            self._try_register(getattr(speech_ext, "speechCanceled", None), self._on_speech_canceled)
        except Exception:
            pass

    def unregister(self) -> None:
        while self._hooks:
            ext_point, handler = self._hooks.pop()
            try:
                ext_point.unregister(handler)
            except Exception:
                pass

    def _on_pre_speak(self, *args, **kwargs) -> None:
        now = time.monotonic()
        with self._lock:
            self._speaking = True
            self._speak_started_mono = now

    def _on_done_speaking(self, *args, **kwargs) -> None:
        now = time.monotonic()
        with self._lock:
            self._speaking = False
            self._last_done_mono = now

    def _on_speech_canceled(self, *args, **kwargs) -> None:
        now = time.monotonic()
        with self._lock:
            self._speaking = False
            self._last_done_mono = now

    def _on_decide_wave(self, *args, **kwargs) -> bool:
        with self._lock:
            self._last_done_mono = time.monotonic()
        return True

    def is_audible(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if self._speaking:
                # Safety guard in case a custom synth driver ever omits synthDoneSpeaking
                if (now - self._speak_started_mono) > 10.0:
                    try:
                        import speech
                        if hasattr(speech, "isSpeaking") and not speech.isSpeaking():
                            self._speaking = False
                            self._last_done_mono = now
                            return False
                    except Exception:
                        pass
                    if (now - self._speak_started_mono) > 18.0:
                        self._speaking = False
                        return False
                return True
            return (now - self._last_done_mono) < 0.26


def _is_secure_mode() -> bool:
    try:
        return bool(getattr(globalVars.appArgs, "secure", False))
    except Exception:
        return False


if _is_secure_mode():

    class GlobalPlugin(globalPluginHandler.GlobalPlugin):
        """Disabled cleanly on Windows Logon / UAC Secure Desktop per NVDA security guidelines."""
        pass

else:

    class GlobalPlugin(globalPluginHandler.GlobalPlugin):
        scriptCategory = _("NVDA Streamer Recorder")

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

            self._conf_store = get_plugin_config()

            self._speech_tracker = _SpeechActivityTracker()
            self._speech_tracker.register()

            self._engine = StreamerRecorderEngine(
                get_conf_fn=self._get_conf,
                is_nvda_speaking_fn=self._speech_tracker.is_audible,
                notify_user_fn=self._notify_user,
                play_cue_fn=self._play_cue,
            )

            # Command-layer state (NVDA+V -> single key)
            self._layer_active: bool = False
            self._layer_timer: Optional[threading.Timer] = None
            self._saved_browse_cb: Optional[Callable[[], None]] = None

            self._layer_dispatch_map: Dict[str, Callable[[], None]] = {
                "r": self._cmd_start_or_stop,
                "space": self._cmd_start_or_stop,
                "p": self._cmd_pause_or_resume,
                "t": self._cmd_report_status,
                "w": self._cmd_toggle_webcam,
                "g": self._cmd_cycle_corner,
                "c": self._cmd_cycle_shape,
                "z": self._cmd_cycle_size,
                "k": self._cmd_check_webcam,
                "m": self._cmd_toggle_mic,
                "a": self._cmd_toggle_sys_audio,
                "n": self._cmd_cycle_nvda_isolation,
                "o": self._cmd_open_folder,
                "s": self._cmd_open_settings,
                "u": self._cmd_open_menu_ui,
                "f": self._cmd_install_ffmpeg,
                "b": self._cmd_browse_layout,
                "h": self._cmd_show_help,
                "f1": self._cmd_show_help,
                "escape": self._cmd_cancel_layer,
            }

            self._tools_menu_item: Optional[wx.MenuItem] = None
            self._register_gui()
            warm_ffmpeg_and_devices_async(self._conf_store.get("ffmpegCustomPath", ""))

        def _get_conf(self):
            return self._conf_store

        def _register_gui(self) -> None:
            try:
                if StreamerSettingsPanel not in settingsDialogs.NVDASettingsDialog.categoryClasses:
                    settingsDialogs.NVDASettingsDialog.categoryClasses.append(StreamerSettingsPanel)
            except Exception:
                pass

            try:
                tools_menu = gui.mainFrame.sysTrayIcon.toolsMenu
                self._tools_menu_item = tools_menu.Append(
                    wx.ID_ANY,
                    _("Quay Video Streamer (&NVDA+V)..."),
                    _("Mở bảng điều khiển quay video màn hình và Webcam Streamer"),
                )
                gui.mainFrame.sysTrayIcon.Bind(
                    wx.EVT_MENU,
                    lambda evt: wx.CallAfter(show_studio_quick_hub, self._engine, self._get_conf, None),
                    self._tools_menu_item,
                )
            except Exception:
                self._tools_menu_item = None

        # --- Layer Management ---
        def _enter_layer(self, gesture) -> None:
            self._cancel_layer_timer()
            self._saved_browse_cb = self._get_browse_mode_layout_callback(gesture)
            self._layer_active = True

            t = threading.Timer(LAYER_TIMEOUT_MS / 1000.0, self._on_layer_timeout)
            t.daemon = True
            self._layer_timer = t
            t.start()

            tones.beep(740, 45)
            st = self._engine.state
            if st in (STATE_RECORDING, STATE_PAUSED):
                ui.message(_("Phím quay: R dừng, P tạm dừng, T thời gian, Esc hủy"))
            else:
                ui.message(_("Phím quay: R bắt đầu, W cam, K kiểm tra cam, M micro, N tách NVDA, U bảng menu, H trợ giúp"))

        def _exit_layer(self) -> None:
            self._layer_active = False
            self._cancel_layer_timer()

        def _cancel_layer_timer(self) -> None:
            t = self._layer_timer
            self._layer_timer = None
            if t is not None:
                try:
                    t.cancel()
                except Exception:
                    pass

        def _on_layer_timeout(self) -> None:
            if self._layer_active:
                self._layer_active = False
                wx.CallAfter(tones.beep, 300, 50)

        def getScript(self, gesture):
            if not self._layer_active or getattr(gesture, "isModifier", False):
                return super().getScript(gesture)
            return self.script_executeLayerKey

        @_compat_script(speakOnDemand=True)
        def script_executeLayerKey(self, gesture):
            key_name = _extract_unmodified_key(gesture)
            self._exit_layer()
            try:
                if key_name == "nvda+v":
                    wx.CallAfter(show_studio_quick_hub, self._engine, self._get_conf, self._saved_browse_cb)
                    return

                action_fn = self._layer_dispatch_map.get(key_name or "")
                if action_fn is not None:
                    action_fn()
                    return

                tones.beep(220, 70)
                ui.message(_("Phím không hợp lệ. Ấn NVDA+V rồi ấn H để xem danh sách phím đơn."))
            except Exception as exc:
                try:
                    import logHandler
                    logHandler.log.exception("NVDA Streamer Recorder layer command failed")
                except Exception:
                    pass
                tones.beep(200, 120)
                ui.message(f"Lỗi thực thi phím lệnh: {exc}")

        # --- Single-Key Actions ---
        def _cmd_start_or_stop(self) -> None:
            st = self._engine.state
            if st in (STATE_RECORDING, STATE_PAUSED, STATE_COUNTDOWN):
                self._engine.stop_recording()
                return

            conf = self._get_conf()
            ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if not ff:
                def _ask_install():
                    ans = safe_message_box(
                        "Máy tính chưa có bộ mã hóa quay video FFmpeg.\n\n"
                        "Bạn có muốn Add-on tự động tải và cài đặt ngay bây giờ không (chỉ cần tải 1 lần duy nhất)?",
                        "Cài đặt bộ quay FFmpeg",
                        wx.YES_NO | wx.ICON_QUESTION,
                    )
                    if ans == wx.YES:
                        trigger_ffmpeg_auto_install(gui.mainFrame)
                wx.CallAfter(_ask_install)
                return

            self._engine.start_recording()

        def _cmd_pause_or_resume(self) -> None:
            self._engine.toggle_pause()

        def _cmd_report_status(self) -> None:
            ui.message(self._engine.get_status_report())

        def _cmd_toggle_webcam(self) -> None:
            conf = self._get_conf()
            new_val = not bool(conf.get("webcamEnabled", True))
            conf["webcamEnabled"] = new_val
            if new_val:
                ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
                cam_label = ""
                if ff:
                    vids, _ = list_dshow_devices(ff, non_blocking_ui=True)
                    cam = resolve_preferred_webcam(vids, conf.get("webcamDevice", "auto"))
                    if cam:
                        cam_label = f" ({cam['name']})"
                ui.message(f"Đã bật góc Webcam Streamer{cam_label}.")
            else:
                ui.message("Đã tắt góc Webcam Streamer.")

        def _cmd_cycle_corner(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamCorner", "bottom_right")
            idx = (CORNER_ORDER.index(cur) + 1) % len(CORNER_ORDER) if cur in CORNER_ORDER else 0
            nxt = CORNER_ORDER[idx]
            conf["webcamCorner"] = nxt
            ui.message(f"Vị trí Webcam: {CORNER_LABELS[nxt]}.")

        def _cmd_cycle_shape(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamShape", "circle")
            idx = (SHAPE_ORDER.index(cur) + 1) % len(SHAPE_ORDER) if cur in SHAPE_ORDER else 0
            nxt = SHAPE_ORDER[idx]
            conf["webcamShape"] = nxt
            ui.message(f"Kiểu khung Webcam: {SHAPE_LABELS[nxt]}.")

        def _cmd_cycle_size(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamSize", "medium")
            idx = (SIZE_ORDER.index(cur) + 1) % len(SIZE_ORDER) if cur in SIZE_ORDER else 0
            nxt = SIZE_ORDER[idx]
            conf["webcamSize"] = nxt
            ui.message(f"Kích thước Webcam: {SIZE_LABELS[nxt]}.")

        def _cmd_check_webcam(self) -> None:
            if self._engine.state != STATE_IDLE:
                ui.message("Chỉ kiểm tra thử góc mặt khi chưa bắt đầu quay.")
                return
            conf = self._get_conf()
            ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if not ff:
                ui.message("Chưa có bộ mã hóa FFmpeg. Ấn NVDA+V rồi ấn F để cài tự động.")
                return
            ui.message("Đang chụp thử và kiểm tra góc mặt, độ sáng Webcam vật lý, vui lòng giữ nguyên 1 giây...")

            def _bg():
                report = check_webcam_framing_and_lighting(ff, conf.get("webcamDevice", "auto"))
                wx.CallAfter(ui.message, report)

            threading.Thread(target=_bg, daemon=True).start()

        def _cmd_toggle_mic(self) -> None:
            conf = self._get_conf()
            new_val = not bool(conf.get("recordMic", True))
            conf["recordMic"] = new_val
            ui.message(
                "Đã bật thu giọng nói Micro."
                if new_val
                else "Đã tắt thu Micro (Chỉ thu âm thanh gốc từ máy tính)."
            )

        def _cmd_toggle_sys_audio(self) -> None:
            conf = self._get_conf()
            new_val = not bool(conf.get("recordSystemAudio", True))
            conf["recordSystemAudio"] = new_val
            ui.message("Đã bật thu âm thanh máy tính." if new_val else "Đã tắt thu âm thanh máy tính.")

        def _cmd_cycle_nvda_isolation(self) -> None:
            conf = self._get_conf()
            excl = bool(conf.get("excludeNvdaAudio", True))
            duck = bool(conf.get("speakerMicDucking", False))
            if excl and not duck:
                conf["excludeNvdaAudio"] = True
                conf["speakerMicDucking"] = True
                ui.message("Chế độ tối đa Loa ngoài: Tách sạch NVDA khỏi máy tính và tự ngắt Micro khi NVDA đọc ra loa.")
            elif excl and duck:
                conf["excludeNvdaAudio"] = False
                conf["speakerMicDucking"] = False
                ui.message("Đã tắt lọc tiếng NVDA: Video sẽ thu cả giọng đọc NVDA.")
            else:
                conf["excludeNvdaAudio"] = True
                conf["speakerMicDucking"] = False
                ui.message("Chế độ chuẩn Tai nghe: Tách sạch 100% tiếng NVDA khỏi âm thanh máy tính.")

        def _cmd_open_folder(self) -> None:
            out_dir = get_effective_output_dir(self._get_conf())
            try:
                if IS_WINDOWS:
                    os.startfile(out_dir)
                else:
                    subprocess.Popen(["xdg-open", out_dir])
                ui.message(f"Đã mở thư mục lưu video: {os.path.basename(out_dir)}")
            except Exception as exc:
                ui.message(f"Không mở được thư mục: {exc}")

        def _cmd_open_settings(self) -> None:
            wx.CallAfter(open_standalone_settings, self._get_conf)

        def _cmd_open_menu_ui(self) -> None:
            wx.CallAfter(show_studio_quick_hub, self._engine, self._get_conf, self._saved_browse_cb)

        def _cmd_install_ffmpeg(self) -> None:
            existing = find_ffmpeg_executable(self._get_conf().get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if existing:
                ui.message("Bộ mã hóa FFmpeg đã có sẵn và sẵn sàng quay video!")
                return
            wx.CallAfter(trigger_ffmpeg_auto_install, gui.mainFrame)

        def _cmd_browse_layout(self) -> None:
            if self._saved_browse_cb is not None:
                cb = self._saved_browse_cb
                wx.CallAfter(cb)
            else:
                ui.message("Hiện không ở trong chế độ duyệt web của NVDA.")

        def _cmd_show_help(self) -> None:
            try:
                ui.browseableMessage(LAYER_HELP_TEXT, _("Danh sách phím đơn NVDA+V - Quay Video Streamer v1.1.0"))
            except Exception:
                ui.message(LAYER_HELP_TEXT)

        def _cmd_cancel_layer(self) -> None:
            tones.beep(360, 45)
            ui.message(_("Đã hủy lệnh."))

        # --- Notifications & Audio Cues ---
        def _notify_user(self, text: str, is_error: bool = False) -> None:
            if is_error:
                wx.CallAfter(tones.beep, 220, 140)
            wx.CallAfter(ui.message, text)

        def _play_cue(self, kind: str) -> None:
            def _beep():
                if kind == "tick":
                    tones.beep(520, 45)
                elif kind == "start":
                    tones.beep(660, 70)
                    wx.CallLater(85, tones.beep, 880, 90)
                elif kind == "pause":
                    tones.beep(600, 65)
                    wx.CallLater(80, tones.beep, 440, 75)
                elif kind == "resume":
                    tones.beep(440, 65)
                    wx.CallLater(80, tones.beep, 700, 75)
                elif kind == "stop":
                    tones.beep(880, 70)
                    wx.CallLater(85, tones.beep, 520, 110)

            wx.CallAfter(_beep)

        def _get_browse_mode_layout_callback(self, gesture):
            try:
                focus = api.getFocusObject()
                ti = getattr(focus, "treeInterceptor", None)
                if ti is not None and not getattr(ti, "passThrough", True):
                    fn = getattr(ti, "script_toggleScreenLayout", None)
                    if callable(fn):
                        return lambda: fn(gesture)
            except Exception:
                pass
            return None

        # --- Primary Global Gestures ---
        @_compat_script(
            description=_("Kích hoạt lớp phím đơn Quay Video Streamer (Ấn NVDA+V rồi ấn R, P, T, W, G, C, Z, K, M, A, N, O, S, U, H)"),
            gesture="kb:NVDA+v",
            speakOnDemand=True,
        )
        def script_openStreamerHub(self, gesture):
            self._enter_layer(gesture)

        @_compat_script(
            description=_("Bắt đầu hoặc Dừng quay video Streamer ngay lập tức"),
            gesture="kb:NVDA+shift+v",
        )
        def script_toggleRecordingImmediate(self, gesture):
            self._cmd_start_or_stop()

        @_compat_script(
            description=_("Tạm dừng hoặc Tiếp tục phiên quay video hiện tại"),
            gesture="kb:NVDA+alt+v",
        )
        def script_togglePauseImmediate(self, gesture):
            self._engine.toggle_pause()

        @_compat_script(
            description=_("Đọc thời lượng đang quay, trạng thái Webcam vật lý và chế độ tách tiếng NVDA"),
            gesture="kb:NVDA+control+v",
            speakOnDemand=True,
        )
        def script_reportStatus(self, gesture):
            ui.message(self._engine.get_status_report())

        def terminate(self, *args, **kwargs):
            self._exit_layer()
            try:
                self._engine.shutdown()
            except Exception:
                pass
            try:
                self._speech_tracker.unregister()
            except Exception:
                pass
            try:
                if StreamerSettingsPanel in settingsDialogs.NVDASettingsDialog.categoryClasses:
                    settingsDialogs.NVDASettingsDialog.categoryClasses.remove(StreamerSettingsPanel)
            except Exception:
                pass
            try:
                if self._tools_menu_item is not None:
                    gui.mainFrame.sysTrayIcon.toolsMenu.Remove(self._tools_menu_item)
                    self._tools_menu_item = None
            except Exception:
                pass
            super().terminate(*args, **kwargs)
