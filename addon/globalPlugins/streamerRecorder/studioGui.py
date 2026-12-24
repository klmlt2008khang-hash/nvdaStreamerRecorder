# -*- coding: utf-8 -*-
"""Accessible wxPython Studio Control Hub (NVDA+V) & NVDA SettingsPanel.

Uses Win32 `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`)
so the control window is completely invisible in the recorded video even when the
user opens `NVDA+V` mid-stream!
"""

import ctypes
import os
import subprocess
import sys
import threading
from typing import Callable, List, Optional, Tuple

import wx
import gui
from gui import settingsDialogs
import ui

from .configSpec import (
    BORDER_COLORS_RGB,
    CORNER_LABELS,
    CORNER_ORDER,
    QUALITY_LABELS,
    SHAPE_LABELS,
    SHAPE_ORDER,
    SIZE_LABELS,
    SIZE_ORDER,
    get_effective_output_dir,
    get_plugin_config,
)
from .ffmpegManager import (
    check_webcam_framing_and_lighting,
    download_ffmpeg_async,
    find_ffmpeg_executable,
    is_physical_webcam_entry,
    list_dshow_devices,
    resolve_preferred_webcam,
)
from .recorderEngine import (
    STATE_COUNTDOWN,
    STATE_FINALIZING,
    STATE_IDLE,
    STATE_PAUSED,
    STATE_RECORDING,
    StreamerRecorderEngine,
    format_duration_hms,
)

IS_WINDOWS = sys.platform == "win32"
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

_active_quick_dialog: Optional["StudioQuickDialog"] = None
_active_settings_dialog: Optional["StandaloneSettingsDialog"] = None
_ffmpeg_downloading = False


def apply_window_capture_exclusion(win: wx.Window, exclude: bool = True) -> None:
    """Hide window from Windows Desktop Window Manager screen capture (Win10 2004+ / Win11)."""
    if not IS_WINDOWS or win is None:
        return
    try:
        hwnd = win.GetHandle()
        if hwnd:
            flag = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
            ctypes.windll.user32.SetWindowDisplayAffinity(ctypes.c_void_p(hwnd), ctypes.c_uint32(flag))
    except Exception:
        pass


def safe_message_box(message: str, caption: str, style: int = wx.OK | wx.ICON_INFORMATION) -> int:
    try:
        return gui.messageBox(message, caption, style)
    except Exception:
        return wx.MessageBox(message, caption, style, gui.mainFrame)


def trigger_ffmpeg_auto_install(parent_win: Optional[wx.Window], on_ready_cb: Optional[Callable[[], None]] = None) -> None:
    global _ffmpeg_downloading
    if _ffmpeg_downloading:
        ui.message("Đang tải bộ mã hóa FFmpeg ở chế độ nền, vui lòng đợi giây lát.")
        return

    _ffmpeg_downloading = True
    ui.message("Bắt đầu tải tự động bộ mã hóa FFmpeg chính thức. Tiến trình sẽ được đọc theo phần trăm.")

    def _on_prog(pct: int, text: str):
        wx.CallAfter(ui.message, text)

    def _on_done(ok: bool, info: str):
        global _ffmpeg_downloading
        _ffmpeg_downloading = False

        def _finish_ui():
            if ok:
                try:
                    get_plugin_config()["ffmpegCustomPath"] = info
                except Exception:
                    pass
                ui.message("Đã cài đặt bộ mã hóa FFmpeg thành công! Bạn có thể bấm quay video ngay bây giờ.")
                if on_ready_cb is not None:
                    on_ready_cb()
            else:
                safe_message_box(info, "Lỗi cài đặt FFmpeg", wx.OK | wx.ICON_ERROR)

        wx.CallAfter(_finish_ui)

    download_ffmpeg_async(_on_prog, _on_done)


class _SettingsFormMixin:
    """Shared accessible controls builder for both NVDA SettingsPanel and Standalone Dialog."""

    def _build_form_controls(self, parent: wx.Window, main_sizer: wx.Sizer, conf: dict) -> None:
        self._form_conf_ref = conf
        ffmpeg_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        videos, audios = list_dshow_devices(ffmpeg_path, non_blocking_ui=True) if ffmpeg_path else ([], [])

        # --- Group 1: Audio & NVDA Speech Isolation ---
        audio_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Âm thanh & Tách sạch tiếng đọc NVDA")
        a_parent = audio_box.GetStaticBox()

        self.chk_exclude_nvda = wx.CheckBox(
            a_parent,
            label="Tách sạch 100% tiếng đọc NVDA khỏi âm thanh máy tính (Nhân Windows WASAPI Process Loopback)",
        )
        self.chk_exclude_nvda.SetValue(bool(conf.get("excludeNvdaAudio", True)))
        audio_box.Add(self.chk_exclude_nvda, 0, wx.ALL, 4)

        self.chk_speaker_duck = wx.CheckBox(
            a_parent,
            label="Dùng Loa ngoài không đeo tai nghe (Tự ngắt Micro khi NVDA phát tiếng ra loa ngoài)",
        )
        self.chk_speaker_duck.SetValue(bool(conf.get("speakerMicDucking", False)))
        audio_box.Add(self.chk_speaker_duck, 0, wx.ALL, 4)

        self.chk_sys_audio = wx.CheckBox(
            a_parent,
            label="Thu âm thanh máy tính (Video, Nhạc, YouTube, Trình duyệt, Game, Họp trực tuyến)",
        )
        self.chk_sys_audio.SetValue(bool(conf.get("recordSystemAudio", True)))
        audio_box.Add(self.chk_sys_audio, 0, wx.ALL, 4)

        self.chk_mic_audio = wx.CheckBox(
            a_parent,
            label="Thu giọng nói thuyết minh từ Micro (Bỏ tích nếu chỉ muốn xuất âm thanh gốc của máy tính)",
        )
        self.chk_mic_audio.SetValue(bool(conf.get("recordMic", True)))
        audio_box.Add(self.chk_mic_audio, 0, wx.ALL, 4)

        # Mic selector
        self._mic_values: List[str] = []
        mic_labels = self._build_mic_choices(audios)

        mic_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_mic = wx.StaticText(a_parent, label="Thiết bị &Micro:")
        self.choice_mic = wx.Choice(a_parent, choices=mic_labels)
        cur_mic = conf.get("micDevice", "wasapi_default")
        sel_mic_idx = self._mic_values.index(cur_mic) if cur_mic in self._mic_values else 0
        self.choice_mic.SetSelection(sel_mic_idx)
        mic_row.Add(lbl_mic, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        mic_row.Add(self.choice_mic, 1, wx.EXPAND)
        audio_box.Add(mic_row, 0, wx.EXPAND | wx.ALL, 4)

        vol_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_sv = wx.StaticText(a_parent, label="Âm lượng máy tính (%):")
        self.spin_sys_vol = wx.SpinCtrl(a_parent, min=0, max=200, initial=int(conf.get("systemVolumePercent", 100)))
        lbl_mv = wx.StaticText(a_parent, label="Khuếch đại Micro (%):")
        self.spin_mic_vol = wx.SpinCtrl(a_parent, min=0, max=300, initial=int(conf.get("micVolumePercent", 115)))
        vol_row.Add(lbl_sv, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        vol_row.Add(self.spin_sys_vol, 0, wx.RIGHT, 14)
        vol_row.Add(lbl_mv, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        vol_row.Add(self.spin_mic_vol, 0)
        audio_box.Add(vol_row, 0, wx.ALL, 4)

        self.chk_mic_filter = wx.CheckBox(a_parent, label="Lọc ù nền tần số thấp & chống vỡ tiếng Micro (Limiter)")
        self.chk_mic_filter.SetValue(bool(conf.get("micNoiseFilter", True)))
        audio_box.Add(self.chk_mic_filter, 0, wx.ALL, 4)

        main_sizer.Add(audio_box, 0, wx.EXPAND | wx.ALL, 6)

        # --- Group 2: Streamer Webcam Overlay ---
        cam_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Góc Webcam Streamer (Quay chính mình)")
        c_parent = cam_box.GetStaticBox()

        self.chk_webcam = wx.CheckBox(c_parent, label="Hiển thị góc Webcam Streamer trên màn hình quay")
        self.chk_webcam.SetValue(bool(conf.get("webcamEnabled", True)))
        cam_box.Add(self.chk_webcam, 0, wx.ALL, 4)

        self._cam_values: List[str] = []
        cam_labels = self._build_cam_choices(videos)

        cam_dev_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_cam = wx.StaticText(c_parent, label="Chọn &Webcam:")
        self.choice_cam = wx.Choice(c_parent, choices=cam_labels)
        cur_cam = conf.get("webcamDevice", "auto")
        sel_cam_idx = self._cam_values.index(cur_cam) if cur_cam in self._cam_values else 0
        self.choice_cam.SetSelection(sel_cam_idx)
        btn_rescan = wx.Button(c_parent, label="Quét lại Cam/Mic")
        btn_rescan.Bind(wx.EVT_BUTTON, self._on_rescan_devices_btn)
        cam_dev_row.Add(lbl_cam, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        cam_dev_row.Add(self.choice_cam, 1, wx.EXPAND | wx.RIGHT, 6)
        cam_dev_row.Add(btn_rescan, 0)
        cam_box.Add(cam_dev_row, 0, wx.EXPAND | wx.ALL, 4)

        # Corner, Shape, Size, Border Color
        self._corner_keys = list(CORNER_ORDER)
        corner_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_corner = wx.StaticText(c_parent, label="&Vị trí góc Cam:")
        self.choice_corner = wx.Choice(c_parent, choices=[CORNER_LABELS[k] for k in self._corner_keys])
        cur_corner = conf.get("webcamCorner", "bottom_right")
        self.choice_corner.SetSelection(self._corner_keys.index(cur_corner) if cur_corner in self._corner_keys else 0)
        corner_row.Add(lbl_corner, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        corner_row.Add(self.choice_corner, 1, wx.EXPAND)
        cam_box.Add(corner_row, 0, wx.EXPAND | wx.ALL, 4)

        self._shape_keys = list(SHAPE_ORDER)
        shape_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_shape = wx.StaticText(c_parent, label="&Kiểu khung Cam:")
        self.choice_shape = wx.Choice(c_parent, choices=[SHAPE_LABELS[k] for k in self._shape_keys])
        cur_shape = conf.get("webcamShape", "circle")
        self.choice_shape.SetSelection(self._shape_keys.index(cur_shape) if cur_shape in self._shape_keys else 0)
        shape_row.Add(lbl_shape, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        shape_row.Add(self.choice_shape, 1, wx.EXPAND)
        cam_box.Add(shape_row, 0, wx.EXPAND | wx.ALL, 4)

        self._size_keys = list(SIZE_ORDER)
        self._border_keys = list(BORDER_COLORS_RGB.keys())
        sz_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_sz = wx.StaticText(c_parent, label="Kích thước:")
        self.choice_size = wx.Choice(c_parent, choices=[SIZE_LABELS[k] for k in self._size_keys])
        cur_sz = conf.get("webcamSize", "medium")
        self.choice_size.SetSelection(self._size_keys.index(cur_sz) if cur_sz in self._size_keys else 1)

        lbl_bd = wx.StaticText(c_parent, label="Màu viền:")
        self.choice_border = wx.Choice(c_parent, choices=[BORDER_COLORS_RGB[k][1] for k in self._border_keys])
        cur_bd = conf.get("webcamBorderColor", "cyan")
        self.choice_border.SetSelection(self._border_keys.index(cur_bd) if cur_bd in self._border_keys else 0)

        sz_row.Add(lbl_sz, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sz_row.Add(self.choice_size, 1, wx.RIGHT, 12)
        sz_row.Add(lbl_bd, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sz_row.Add(self.choice_border, 1)
        cam_box.Add(sz_row, 0, wx.EXPAND | wx.ALL, 4)

        self.chk_mirror = wx.CheckBox(c_parent, label="Lật gương Webcam tự nhiên (Mirror)")
        self.chk_mirror.SetValue(bool(conf.get("webcamMirror", True)))
        cam_box.Add(self.chk_mirror, 0, wx.ALL, 4)

        btn_test_cam = wx.Button(c_parent, label="Kiểm tra góc mặt & độ sáng Webcam bằng giọng nói")
        btn_test_cam.Bind(wx.EVT_BUTTON, self._on_test_webcam_btn)
        cam_box.Add(btn_test_cam, 0, wx.ALL, 4)

        main_sizer.Add(cam_box, 0, wx.EXPAND | wx.ALL, 6)

        # --- Group 3: Video Quality, Output & FFmpeg ---
        vid_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label="Chất lượng Video & Thư mục Lưu")
        v_parent = vid_box.GetStaticBox()

        self._qual_keys = ["balanced", "high", "ultra"]
        self._fps_vals = [24, 30, 60]
        q_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_q = wx.StaticText(v_parent, label="Chất lượng:")
        self.choice_qual = wx.Choice(v_parent, choices=[QUALITY_LABELS[k] for k in self._qual_keys])
        cur_q = conf.get("videoQuality", "high")
        self.choice_qual.SetSelection(self._qual_keys.index(cur_q) if cur_q in self._qual_keys else 1)

        lbl_fps = wx.StaticText(v_parent, label="Tốc độ khung hình (FPS):")
        self.choice_fps = wx.Choice(v_parent, choices=[f"{f} FPS" for f in self._fps_vals])
        cur_fps = int(conf.get("fps", 30))
        self.choice_fps.SetSelection(self._fps_vals.index(cur_fps) if cur_fps in self._fps_vals else 1)

        q_row.Add(lbl_q, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        q_row.Add(self.choice_qual, 1, wx.RIGHT, 12)
        q_row.Add(lbl_fps, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        q_row.Add(self.choice_fps, 0)
        vid_box.Add(q_row, 0, wx.EXPAND | wx.ALL, 4)

        self.chk_hw = wx.CheckBox(v_parent, label="Tự động dùng bộ mã hóa phần cứng GPU (NVIDIA / Intel / AMD) nếu có")
        self.chk_hw.SetValue(bool(conf.get("hardwareEncoder", True)))
        vid_box.Add(self.chk_hw, 0, wx.ALL, 4)

        self.chk_hide_panel = wx.CheckBox(
            v_parent,
            label="Ẩn hoàn toàn bảng điều khiển NVDA+V khỏi khung hình video khi đang quay",
        )
        self.chk_hide_panel.SetValue(bool(conf.get("hidePanelFromCapture", True)))
        vid_box.Add(self.chk_hide_panel, 0, wx.ALL, 4)

        cd_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_cd = wx.StaticText(v_parent, label="Đếm ngược trước khi quay (giây):")
        self.spin_countdown = wx.SpinCtrl(v_parent, min=0, max=10, initial=int(conf.get("countdownSeconds", 3)))
        self.chk_cues = wx.CheckBox(v_parent, label="Phát âm báo bíp ngắn (không lọt vào video)")
        self.chk_cues.SetValue(bool(conf.get("soundCues", True)))
        cd_row.Add(lbl_cd, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        cd_row.Add(self.spin_countdown, 0, wx.RIGHT, 14)
        cd_row.Add(self.chk_cues, 0, wx.ALIGN_CENTER_VERTICAL)
        vid_box.Add(cd_row, 0, wx.ALL, 4)

        dir_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_dir = wx.StaticText(v_parent, label="Thư mục lưu:")
        self.txt_outdir = wx.TextCtrl(v_parent, value=get_effective_output_dir(conf))
        btn_browse = wx.Button(v_parent, label="Chọn thư mục...")
        btn_browse.Bind(wx.EVT_BUTTON, self._on_browse_outdir)
        dir_row.Add(lbl_dir, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        dir_row.Add(self.txt_outdir, 1, wx.RIGHT, 6)
        dir_row.Add(btn_browse, 0)
        vid_box.Add(dir_row, 0, wx.EXPAND | wx.ALL, 4)

        ff_status = f"Đã sẵn sàng ({ffmpeg_path})" if ffmpeg_path else "Chưa cài đặt — Bấm nút bên cạnh để tải tự động"
        ff_row = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_ffmpeg = wx.StaticText(v_parent, label=f"Bộ mã hóa FFmpeg: {ff_status}")
        btn_dl_ff = wx.Button(v_parent, label="Tải / Kiểm tra FFmpeg tự động")
        btn_dl_ff.Bind(wx.EVT_BUTTON, self._on_install_ffmpeg_btn)
        ff_row.Add(self.lbl_ffmpeg, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        ff_row.Add(btn_dl_ff, 0)
        vid_box.Add(ff_row, 0, wx.EXPAND | wx.ALL, 4)

        main_sizer.Add(vid_box, 0, wx.EXPAND | wx.ALL, 6)

    def _build_mic_choices(self, audios: List[dict]) -> List[str]:
        self._mic_values = ["wasapi_default"]
        labels = ["Micro mặc định của Windows (WASAPI Tự động - Khuyên dùng)"]
        for a in audios:
            self._mic_values.append(a["alt"])
            labels.append(f"DirectShow: {a['name']}")
        return labels

    def _build_cam_choices(self, videos: List[dict]) -> List[str]:
        self._cam_values = ["auto"]
        if videos:
            best = videos[0]["name"]
            labels = [f"Tự động ưu tiên Webcam vật lý ({best})"]
        else:
            labels = ["Tự động chọn Webcam vật lý (Hiện chưa phát hiện Camera)"]
        for v in videos:
            self._cam_values.append(v["alt"])
            tag = "Webcam vật lý" if is_physical_webcam_entry(v) else "Camera ảo"
            labels.append(f"{v['name']} ({tag})")
        return labels

    def _on_rescan_devices_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        ui.message("Đang quét thiết bị Webcam và Micro...")

        def _bg():
            ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=False)
            if not ff:
                wx.CallAfter(ui.message, "Chưa tìm thấy FFmpeg để quét thiết bị. Hãy cài đặt FFmpeg trước.")
                return
            videos, audios = list_dshow_devices(ff, force_refresh=True, non_blocking_ui=False)

            def _apply_ui():
                try:
                    cam_labels = self._build_cam_choices(videos)
                    self.choice_cam.Set(cam_labels)
                    self.choice_cam.SetSelection(0)

                    mic_labels = self._build_mic_choices(audios)
                    self.choice_mic.Set(mic_labels)
                    self.choice_mic.SetSelection(0)
                except Exception:
                    return
                if videos:
                    names = ", ".join(v["name"] for v in videos)
                    ui.message(f"Đã quét thấy {len(videos)} Webcam: {names}.")
                else:
                    ui.message("Chưa tìm thấy Webcam vật lý nào đang bật trên Windows.")

            wx.CallAfter(_apply_ui)

        threading.Thread(target=_bg, name="NvdaStreamerRescanDevices", daemon=True).start()

    def _on_browse_outdir(self, evt) -> None:
        dlg = wx.DirDialog(self, "Chọn thư mục lưu video đã quay", self.txt_outdir.GetValue())
        if dlg.ShowModal() == wx.ID_OK:
            self.txt_outdir.SetValue(dlg.GetPath())
        dlg.Destroy()

    def _on_install_ffmpeg_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        existing = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if existing:
            self.lbl_ffmpeg.SetLabel(f"Bộ mã hóa FFmpeg: Đã sẵn sàng ({existing})")
            ui.message("Bộ mã hóa FFmpeg đã có sẵn và hoạt động tốt!")
            return
        trigger_ffmpeg_auto_install(
            self,
            on_ready_cb=lambda: self.lbl_ffmpeg.SetLabel("Bộ mã hóa FFmpeg: Đã cài đặt thành công!"),
        )

    def _on_test_webcam_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if not ff:
            ui.message("Chưa có bộ mã hóa FFmpeg. Hãy bấm nút Tải tự động FFmpeg trước.")
            return
        cam_sel = self._cam_values[max(0, self.choice_cam.GetSelection())]
        ui.message("Đang chụp thử và phân tích khung hình Webcam vật lý, vui lòng giữ nguyên tư thế trong 1 giây...")

        def _bg():
            msg = check_webcam_framing_and_lighting(ff, cam_sel)
            wx.CallAfter(ui.message, msg)

        threading.Thread(target=_bg, daemon=True).start()

    def _save_controls_to_conf(self, conf: dict) -> None:
        conf["excludeNvdaAudio"] = bool(self.chk_exclude_nvda.GetValue())
        conf["speakerMicDucking"] = bool(self.chk_speaker_duck.GetValue())
        conf["recordSystemAudio"] = bool(self.chk_sys_audio.GetValue())
        conf["recordMic"] = bool(self.chk_mic_audio.GetValue())
        conf["micDevice"] = self._mic_values[max(0, self.choice_mic.GetSelection())]
        conf["systemVolumePercent"] = int(self.spin_sys_vol.GetValue())
        conf["micVolumePercent"] = int(self.spin_mic_vol.GetValue())
        conf["micNoiseFilter"] = bool(self.chk_mic_filter.GetValue())

        conf["webcamEnabled"] = bool(self.chk_webcam.GetValue())
        conf["webcamDevice"] = self._cam_values[max(0, self.choice_cam.GetSelection())]
        conf["webcamCorner"] = self._corner_keys[max(0, self.choice_corner.GetSelection())]
        conf["webcamShape"] = self._shape_keys[max(0, self.choice_shape.GetSelection())]
        conf["webcamSize"] = self._size_keys[max(0, self.choice_size.GetSelection())]
        conf["webcamBorderColor"] = self._border_keys[max(0, self.choice_border.GetSelection())]
        conf["webcamMirror"] = bool(self.chk_mirror.GetValue())

        conf["videoQuality"] = self._qual_keys[max(0, self.choice_qual.GetSelection())]
        conf["fps"] = int(self._fps_vals[max(0, self.choice_fps.GetSelection())])
        conf["hardwareEncoder"] = bool(self.chk_hw.GetValue())
        conf["hidePanelFromCapture"] = bool(self.chk_hide_panel.GetValue())
        conf["countdownSeconds"] = int(self.spin_countdown.GetValue())
        conf["soundCues"] = bool(self.chk_cues.GetValue())

        out_val = self.txt_outdir.GetValue().strip()
        if out_val:
            conf["outputDir"] = out_val


class StreamerSettingsPanel(settingsDialogs.SettingsPanel, _SettingsFormMixin):
    """Native NVDA Settings category panel (NVDA+N -> Preferences -> Settings -> Quay Video Streamer)."""

    title = "Quay Video Streamer"

    def makeSettings(self, settingsSizer: wx.BoxSizer) -> None:
        self._build_form_controls(self, settingsSizer, get_plugin_config())

    def onSave(self) -> None:
        self._save_controls_to_conf(get_plugin_config())


class StandaloneSettingsDialog(wx.Dialog, _SettingsFormMixin):
    """Capture-excluded standalone settings dialog opened from NVDA+V -> [S]."""

    def __init__(self, parent: wx.Window, get_conf_fn: Callable[[], dict], on_saved_cb: Optional[Callable[[], None]] = None):
        super().__init__(
            parent,
            title="Cài đặt chuyên sâu - NVDA Streamer Recorder v1.1.0 (Sáng lập: Nguyễn Văn Khang)",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._get_conf = get_conf_fn
        self._on_saved_cb = on_saved_cb
        conf = self._get_conf()

        vbox = wx.BoxSizer(wx.VERTICAL)
        self._build_form_controls(self, vbox, conf)

        btn_sizer = self.CreateButtonSizer(wx.OK | wx.CANCEL)
        if btn_sizer:
            vbox.Add(btn_sizer, 0, wx.EXPAND | wx.ALL, 8)

        self.SetSizerAndFit(vbox)
        self.CentreOnScreen()

        apply_window_capture_exclusion(self, bool(conf.get("hidePanelFromCapture", True)))

        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        self.Bind(wx.EVT_BUTTON, self._on_cancel, id=wx.ID_CANCEL)
        self.Bind(wx.EVT_CLOSE, self._on_close)

    def _on_ok(self, evt) -> None:
        global _active_settings_dialog
        conf = self._get_conf()
        self._save_controls_to_conf(conf)
        ui.message("Đã lưu cài đặt Quay Video Streamer.")
        if self._on_saved_cb:
            self._on_saved_cb()
        _active_settings_dialog = None
        self.Destroy()

    def _on_cancel(self, evt) -> None:
        global _active_settings_dialog
        _active_settings_dialog = None
        self.Destroy()

    def _on_close(self, evt) -> None:
        global _active_settings_dialog
        _active_settings_dialog = None
        self.Destroy()


class StudioQuickDialog(wx.Dialog):
    """Fast, keyboard-driven Streamer Control Hub opened with NVDA+V (invisible to screen capture!)."""

    def __init__(
        self,
        parent: wx.Window,
        engine: StreamerRecorderEngine,
        get_conf_fn: Callable[[], dict],
        browse_passthrough_cb: Optional[Callable[[], None]] = None,
    ):
        super().__init__(
            parent,
            title="NVDA Streamer Studio v1.1.0 (NVDA+V)",
            style=wx.DEFAULT_DIALOG_STYLE,
        )
        self._engine = engine
        self._get_conf = get_conf_fn
        self._browse_cb = browse_passthrough_cb
        self._actions: List[Tuple[str, str, Callable[[], bool]]] = []

        conf = self._get_conf()
        vbox = wx.BoxSizer(wx.VERTICAL)

        self.lbl_banner = wx.StaticText(self, label="")
        vbox.Add(self.lbl_banner, 0, wx.EXPAND | wx.ALL, 8)

        lbl_list = wx.StaticText(
            self,
            label="Chọn chức năng (Mũi tên Lên/Xuống rồi Enter, hoặc gõ phím tắt trong ngoặc vuông):",
        )
        vbox.Add(lbl_list, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)

        self.action_list = wx.ListBox(self, size=(660, 320))
        vbox.Add(self.action_list, 1, wx.EXPAND | wx.ALL, 8)

        btn_close = wx.Button(self, wx.ID_CANCEL, label="Đóng (Esc)")
        btn_close.Bind(wx.EVT_BUTTON, lambda e: self._close_hub())
        vbox.Add(btn_close, 0, wx.ALIGN_RIGHT | wx.ALL, 8)

        self.SetSizerAndFit(vbox)
        self.CentreOnScreen()

        apply_window_capture_exclusion(self, bool(conf.get("hidePanelFromCapture", True)))

        self._rebuild_items(preserve_idx=0)

        self.action_list.Bind(wx.EVT_LISTBOX_DCLICK, lambda e: self._execute_selected())
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        self.Bind(wx.EVT_CLOSE, lambda e: self._close_hub())

        self._ui_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer_tick, self._ui_timer)
        self._ui_timer.Start(1000)

    def _on_timer_tick(self, evt) -> None:
        st = self._engine.state
        if st in (STATE_RECORDING, STATE_PAUSED):
            elapsed = format_duration_hms(self._engine.get_elapsed_seconds())
            prefix = "ĐANG QUAY" if st == STATE_RECORDING else "TẠM DỪNG"
            self.SetTitle(f"NVDA Streamer Studio - {prefix} ({elapsed})")
            self.lbl_banner.SetLabel(f"Trạng thái: {prefix} — Thời lượng: {elapsed}")

    def _rebuild_items(self, preserve_idx: int = 0) -> None:
        conf = self._get_conf()
        st = self._engine.state
        elapsed = format_duration_hms(self._engine.get_elapsed_seconds())
        ff_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)

        detected_cam = None
        if ff_path and st == STATE_IDLE:
            videos, _ = list_dshow_devices(ff_path, non_blocking_ui=True)
            detected_cam = resolve_preferred_webcam(videos, conf.get("webcamDevice", "auto"))

        if st == STATE_RECORDING:
            status_txt = f"ĐANG QUAY ({elapsed}) — {self._engine.active_isolation_summary}"
        elif st == STATE_PAUSED:
            status_txt = f"ĐANG TẠM DỪNG ({elapsed})"
        elif st == STATE_FINALIZING:
            status_txt = "Đang lưu tệp video MP4..."
        else:
            status_txt = "Sẵn sàng quay video mới"

        self.SetTitle(f"NVDA Streamer Studio - {status_txt}")
        self.lbl_banner.SetLabel(f"Trạng thái: {status_txt}")

        items: List[Tuple[str, str, Callable[[], bool]]] = []

        if not ff_path:
            items.append((
                "F",
                "[F] Cài đặt tự động bộ mã hóa FFmpeg (Chưa có - Bấm Enter để tải ngay 1 lần)",
                self._act_install_ffmpeg,
            ))

        if st in (STATE_RECORDING, STATE_PAUSED, STATE_COUNTDOWN):
            items.append((
                "R",
                f"[R] Dừng quay và Lưu video MP4 ({elapsed})",
                self._act_start_or_stop,
            ))
            pause_lbl = "[P] Tạm dừng quay video" if st == STATE_RECORDING else "[P] Tiếp tục quay video"
            items.append(("P", pause_lbl, self._act_pause_resume))
        else:
            items.append((
                "R",
                "[R] Bắt đầu quay video mới ngay (Màn hình + Webcam + Âm thanh máy tính sạch)",
                self._act_start_or_stop,
            ))

        cam_on = bool(conf.get("webcamEnabled", True))
        corner_txt = CORNER_LABELS.get(conf.get("webcamCorner", "bottom_right"), "Góc dưới bên phải")
        shape_txt = SHAPE_LABELS.get(conf.get("webcamShape", "circle"), "Hình tròn")
        size_txt = SIZE_LABELS.get(conf.get("webcamSize", "medium"), "Vừa")
        if cam_on:
            if st in (STATE_RECORDING, STATE_PAUSED):
                cam_hw_txt = self._engine.active_webcam_summary
            elif detected_cam is not None:
                cam_hw_txt = f"Đang BẬT — {detected_cam['name']} ({shape_txt}, {corner_txt})"
            else:
                cam_hw_txt = f"Đang BẬT — Chưa thấy Webcam vật lý ({shape_txt}, {corner_txt})"
        else:
            cam_hw_txt = "Đang TẮT"

        items.append(("W", f"[W] Góc Webcam Streamer: {cam_hw_txt}", self._act_toggle_webcam))
        items.append(("G", f"[G] Đổi góc đặt Webcam (Hiện tại: {corner_txt})", self._act_cycle_corner))
        items.append(("C", f"[C] Đổi kiểu khung Webcam (Hiện tại: {shape_txt})", self._act_cycle_shape))
        items.append(("Z", f"[Z] Đổi kích thước góc Webcam (Hiện tại: {size_txt})", self._act_cycle_size))

        if st == STATE_IDLE:
            items.append((
                "K",
                "[K] Kiểm tra góc mặt & ánh sáng Webcam vật lý bằng giọng nói",
                self._act_check_webcam,
            ))

        sys_on = bool(conf.get("recordSystemAudio", True))
        sys_txt = f"Đang BẬT ({conf.get('systemVolumePercent', 100)}%)" if sys_on else "Đang TẮT"
        items.append(("A", f"[A] Thu âm thanh máy tính (Video, Nhạc, Game): {sys_txt}", self._act_toggle_sys_audio))

        mic_on = bool(conf.get("recordMic", True))
        mic_txt = (
            f"Đang BẬT ({conf.get('micVolumePercent', 115)}%)"
            if mic_on
            else "Đang TẮT (Chỉ thu âm thanh gốc máy tính)"
        )
        items.append(("M", f"[M] Thu giọng nói Micro: {mic_txt}", self._act_toggle_mic))

        excl_on = bool(conf.get("excludeNvdaAudio", True))
        duck_on = bool(conf.get("speakerMicDucking", False))
        if excl_on and duck_on:
            nvda_iso_txt = "BẬT Tối đa Loa ngoài (Tách nhân Windows + Tự ngắt Micro khi NVDA đọc)"
        elif excl_on:
            nvda_iso_txt = "BẬT Chuẩn Tai nghe (Tách sạch 100% tiếng NVDA khỏi âm thanh máy tính)"
        else:
            nvda_iso_txt = "Đang TẮT (Sẽ thu cả tiếng NVDA vào video)"
        items.append(("N", f"[N] Chế độ chống lọt tiếng NVDA: {nvda_iso_txt}", self._act_cycle_nvda_isolation))

        items.append(("O", "[O] Mở thư mục chứa các video đã quay", self._act_open_folder))
        items.append(("S", "[S] Cài đặt chuyên sâu (Chất lượng, FPS, Chọn Cam/Mic, FFmpeg...)", self._act_open_settings))

        if self._browse_cb is not None:
            items.append((
                "B",
                "[B] Chuyển bố cục màn hình trình duyệt (Chức năng NVDA+V mặc định)",
                self._act_browse_passthrough,
            ))

        self._actions = items
        self.action_list.Set([it[1] for it in items])
        if items:
            sel = max(0, min(preserve_idx, len(items) - 1))
            self.action_list.SetSelection(sel)

    def _on_char_hook(self, evt: wx.KeyEvent) -> None:
        code = evt.GetKeyCode()
        if code == wx.WXK_ESCAPE:
            self._close_hub()
            return
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER, wx.WXK_SPACE):
            if self.FindFocus() == self.action_list:
                self._execute_selected()
                return

        if not evt.ControlDown() and not evt.AltDown():
            uni = evt.GetUnicodeKey()
            if uni != wx.WXK_NONE and 32 <= uni <= 126:
                ch = chr(uni).upper()
                for idx, (hk, _, fn) in enumerate(self._actions):
                    if hk == ch:
                        self.action_list.SetSelection(idx)
                        should_close = fn()
                        if should_close:
                            self._close_hub()
                        else:
                            self._rebuild_items(preserve_idx=idx)
                            self.action_list.SetFocus()
                        return
        evt.Skip()

    def _execute_selected(self) -> None:
        idx = self.action_list.GetSelection()
        if idx == wx.NOT_FOUND or idx >= len(self._actions):
            return
        should_close = self._actions[idx][2]()
        if should_close:
            self._close_hub()
        else:
            self._rebuild_items(preserve_idx=idx)
            self.action_list.SetFocus()

    # --- Action handlers (return True to close hub, False to keep open) ---
    def _act_install_ffmpeg(self) -> bool:
        trigger_ffmpeg_auto_install(self, on_ready_cb=lambda: None)
        return True

    def _act_start_or_stop(self) -> bool:
        st = self._engine.state
        if st in (STATE_RECORDING, STATE_PAUSED, STATE_COUNTDOWN):
            self._engine.stop_recording()
            return True

        conf = self._get_conf()
        ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if not ff:
            ans = safe_message_box(
                "Máy tính chưa có bộ mã hóa quay video FFmpeg.\n\n"
                "Bạn có muốn Add-on tự động tải và cài đặt ngay bây giờ không (chỉ cần tải 1 lần duy nhất)?",
                "Cài đặt bộ quay FFmpeg",
                wx.YES_NO | wx.ICON_QUESTION,
            )
            if ans == wx.YES:
                trigger_ffmpeg_auto_install(self)
            return True

        self._engine.start_recording()
        return True

    def _act_pause_resume(self) -> bool:
        self._engine.toggle_pause()
        return True

    def _act_toggle_webcam(self) -> bool:
        conf = self._get_conf()
        new_val = not bool(conf.get("webcamEnabled", True))
        conf["webcamEnabled"] = new_val
        ui.message("Đã bật góc Webcam Streamer." if new_val else "Đã tắt góc Webcam Streamer.")
        return False

    def _act_cycle_corner(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamCorner", "bottom_right")
        idx = (CORNER_ORDER.index(cur) + 1) % len(CORNER_ORDER) if cur in CORNER_ORDER else 0
        nxt = CORNER_ORDER[idx]
        conf["webcamCorner"] = nxt
        ui.message(f"Đã chuyển vị trí Webcam sang {CORNER_LABELS[nxt]}.")
        return False

    def _act_cycle_shape(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamShape", "circle")
        idx = (SHAPE_ORDER.index(cur) + 1) % len(SHAPE_ORDER) if cur in SHAPE_ORDER else 0
        nxt = SHAPE_ORDER[idx]
        conf["webcamShape"] = nxt
        ui.message(f"Đã đổi khung Webcam sang {SHAPE_LABELS[nxt]}.")
        return False

    def _act_cycle_size(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamSize", "medium")
        idx = (SIZE_ORDER.index(cur) + 1) % len(SIZE_ORDER) if cur in SIZE_ORDER else 0
        nxt = SIZE_ORDER[idx]
        conf["webcamSize"] = nxt
        ui.message(f"Đã đổi kích thước Webcam sang {SIZE_LABELS[nxt]}.")
        return False

    def _act_check_webcam(self) -> bool:
        conf = self._get_conf()
        ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if not ff:
            ui.message("Vui lòng nhấn F để cài đặt bộ mã hóa FFmpeg trước khi kiểm tra Webcam.")
            return False
        ui.message("Đang kiểm tra góc mặt và ánh sáng Webcam vật lý, vui lòng giữ nguyên trong 1 giây...")

        def _bg():
            report = check_webcam_framing_and_lighting(ff, conf.get("webcamDevice", "auto"))
            wx.CallAfter(ui.message, report)

        threading.Thread(target=_bg, daemon=True).start()
        return False

    def _act_toggle_sys_audio(self) -> bool:
        conf = self._get_conf()
        new_val = not bool(conf.get("recordSystemAudio", True))
        conf["recordSystemAudio"] = new_val
        ui.message("Đã bật thu âm thanh máy tính." if new_val else "Đã tắt thu âm thanh máy tính.")
        return False

    def _act_toggle_mic(self) -> bool:
        conf = self._get_conf()
        new_val = not bool(conf.get("recordMic", True))
        conf["recordMic"] = new_val
        ui.message(
            "Đã bật thu giọng nói Micro."
            if new_val
            else "Đã tắt thu Micro (Chỉ thu âm thanh gốc máy tính)."
        )
        return False

    def _act_cycle_nvda_isolation(self) -> bool:
        conf = self._get_conf()
        excl = bool(conf.get("excludeNvdaAudio", True))
        duck = bool(conf.get("speakerMicDucking", False))
        if excl and not duck:
            conf["excludeNvdaAudio"] = True
            conf["speakerMicDucking"] = True
            ui.message("Chế độ tối đa Loa ngoài: Tách sạch NVDA trên máy và tự ngắt Micro khi NVDA đọc ra loa.")
        elif excl and duck:
            conf["excludeNvdaAudio"] = False
            conf["speakerMicDucking"] = False
            ui.message("Đã tắt lọc tiếng NVDA: Video sẽ thu cả giọng đọc màn hình NVDA.")
        else:
            conf["excludeNvdaAudio"] = True
            conf["speakerMicDucking"] = False
            ui.message("Chế độ chuẩn Tai nghe: Tách sạch 100% tiếng NVDA khỏi âm thanh máy tính.")
        return False

    def _act_open_folder(self) -> bool:
        out_dir = get_effective_output_dir(self._get_conf())
        try:
            if IS_WINDOWS:
                os.startfile(out_dir)
            else:
                subprocess.Popen(["xdg-open", out_dir])
            ui.message(f"Đã mở thư mục video: {os.path.basename(out_dir)}")
        except Exception as exc:
            ui.message(f"Không mở được thư mục: {exc}")
        return True

    def _act_open_settings(self) -> bool:
        wx.CallAfter(open_standalone_settings, self._get_conf)
        return True

    def _act_browse_passthrough(self) -> bool:
        if self._browse_cb is not None:
            wx.CallAfter(self._browse_cb)
        return True

    def _close_hub(self) -> None:
        global _active_quick_dialog
        if self._ui_timer.IsRunning():
            self._ui_timer.Stop()
        _active_quick_dialog = None
        self.Destroy()


def show_studio_quick_hub(
    engine: StreamerRecorderEngine,
    get_conf_fn: Callable[[], dict],
    browse_passthrough_cb: Optional[Callable[[], None]] = None,
) -> None:
    global _active_quick_dialog
    if _active_quick_dialog is not None:
        try:
            _active_quick_dialog._rebuild_items()
            _active_quick_dialog.Raise()
            _active_quick_dialog.SetFocus()
            _active_quick_dialog.action_list.SetFocus()
            return
        except Exception:
            _active_quick_dialog = None

    dlg = StudioQuickDialog(gui.mainFrame, engine, get_conf_fn, browse_passthrough_cb)
    _active_quick_dialog = dlg
    dlg.Show()
    dlg.Raise()
    dlg.action_list.SetFocus()


def open_standalone_settings(get_conf_fn: Callable[[], dict]) -> None:
    global _active_settings_dialog
    if _active_settings_dialog is not None:
        try:
            _active_settings_dialog.Raise()
            _active_settings_dialog.SetFocus()
            return
        except Exception:
            _active_settings_dialog = None

    dlg = StandaloneSettingsDialog(gui.mainFrame, get_conf_fn)
    _active_settings_dialog = dlg
    dlg.Show()
    dlg.Raise()
