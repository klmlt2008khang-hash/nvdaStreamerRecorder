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
    CORNER_ORDER,
    SHAPE_ORDER,
    SIZE_ORDER,
    get_addon_version,
    get_border_color_label,
    get_corner_label,
    get_effective_output_dir,
    get_plugin_config,
    get_quality_label,
    get_shape_label,
    get_size_label,
)
from .ffmpegManager import (
    check_webcam_framing_and_lighting,
    download_ffmpeg_async,
    find_ffmpeg_executable,
    is_physical_webcam_entry,
    list_dshow_devices,
    resolve_preferred_webcam,
)
from .i18n import _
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
        ui.message(_("FFmpeg encoder is already downloading in the background, please wait."))
        return

    _ffmpeg_downloading = True
    ui.message(_("Starting automatic download of the official FFmpeg encoder. Progress will be announced by percentage."))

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
                ui.message(_("FFmpeg encoder installed successfully! You can start recording right away."))
                if on_ready_cb is not None:
                    on_ready_cb()
            else:
                safe_message_box(info, _("FFmpeg Installation Error"), wx.OK | wx.ICON_ERROR)

        wx.CallAfter(_finish_ui)

    download_ffmpeg_async(_on_prog, _on_done)


class _SettingsFormMixin:
    """Shared accessible controls builder for both NVDA SettingsPanel and Standalone Dialog."""

    def _build_form_controls(self, parent: wx.Window, main_sizer: wx.Sizer, conf: dict) -> None:
        self._form_conf_ref = conf
        ffmpeg_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        videos, audios = list_dshow_devices(ffmpeg_path, non_blocking_ui=True) if ffmpeg_path else ([], [])

        # --- Group 1: Audio & NVDA Speech Isolation ---
        audio_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label=_("Audio & NVDA Speech Isolation"))
        a_parent = audio_box.GetStaticBox()

        self.chk_exclude_nvda = wx.CheckBox(
            a_parent,
            label=_("Exclude 100% of NVDA speech from system audio (Windows WASAPI Process Loopback)"),
        )
        self.chk_exclude_nvda.SetValue(bool(conf.get("excludeNvdaAudio", True)))
        audio_box.Add(self.chk_exclude_nvda, 0, wx.ALL, 4)

        self.chk_speaker_duck = wx.CheckBox(
            a_parent,
            label=_("Speakers mode without headphones (Auto-mute microphone while NVDA speaks)"),
        )
        self.chk_speaker_duck.SetValue(bool(conf.get("speakerMicDucking", False)))
        audio_box.Add(self.chk_speaker_duck, 0, wx.ALL, 4)

        self.chk_sys_audio = wx.CheckBox(
            a_parent,
            label=_("Record system audio (Video, Music, YouTube, Browser, Games, Online Meetings)"),
        )
        self.chk_sys_audio.SetValue(bool(conf.get("recordSystemAudio", True)))
        audio_box.Add(self.chk_sys_audio, 0, wx.ALL, 4)

        self.chk_mic_audio = wx.CheckBox(
            a_parent,
            label=_("Record microphone voiceover (Uncheck to record pure system audio only)"),
        )
        self.chk_mic_audio.SetValue(bool(conf.get("recordMic", True)))
        audio_box.Add(self.chk_mic_audio, 0, wx.ALL, 4)

        # Mic selector
        self._mic_values: List[str] = []
        mic_labels = self._build_mic_choices(audios)

        mic_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_mic = wx.StaticText(a_parent, label=_("&Microphone device:"))
        self.choice_mic = wx.Choice(a_parent, choices=mic_labels)
        cur_mic = conf.get("micDevice", "wasapi_default")
        sel_mic_idx = self._mic_values.index(cur_mic) if cur_mic in self._mic_values else 0
        self.choice_mic.SetSelection(sel_mic_idx)
        mic_row.Add(lbl_mic, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        mic_row.Add(self.choice_mic, 1, wx.EXPAND)
        audio_box.Add(mic_row, 0, wx.EXPAND | wx.ALL, 4)

        vol_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_sv = wx.StaticText(a_parent, label=_("System audio volume (%):"))
        self.spin_sys_vol = wx.SpinCtrl(a_parent, min=0, max=200, initial=int(conf.get("systemVolumePercent", 100)))
        lbl_mv = wx.StaticText(a_parent, label=_("Microphone gain (%):"))
        self.spin_mic_vol = wx.SpinCtrl(a_parent, min=0, max=300, initial=int(conf.get("micVolumePercent", 115)))
        vol_row.Add(lbl_sv, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        vol_row.Add(self.spin_sys_vol, 0, wx.RIGHT, 14)
        vol_row.Add(lbl_mv, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        vol_row.Add(self.spin_mic_vol, 0)
        audio_box.Add(vol_row, 0, wx.ALL, 4)

        self.chk_mic_filter = wx.CheckBox(
            a_parent,
            label=_("Low-frequency rumble filter & peak limiter for microphone"),
        )
        self.chk_mic_filter.SetValue(bool(conf.get("micNoiseFilter", True)))
        audio_box.Add(self.chk_mic_filter, 0, wx.ALL, 4)

        main_sizer.Add(audio_box, 0, wx.EXPAND | wx.ALL, 6)

        # --- Group 2: Streamer Webcam Overlay ---
        cam_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label=_("Streamer Webcam Overlay (Picture-in-Picture)"))
        c_parent = cam_box.GetStaticBox()

        self.chk_webcam = wx.CheckBox(c_parent, label=_("Show Streamer Webcam overlay on recorded video"))
        self.chk_webcam.SetValue(bool(conf.get("webcamEnabled", True)))
        cam_box.Add(self.chk_webcam, 0, wx.ALL, 4)

        self._cam_values: List[str] = []
        cam_labels = self._build_cam_choices(videos)

        cam_dev_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_cam = wx.StaticText(c_parent, label=_("Select &webcam:"))
        self.choice_cam = wx.Choice(c_parent, choices=cam_labels)
        cur_cam = conf.get("webcamDevice", "auto")
        sel_cam_idx = self._cam_values.index(cur_cam) if cur_cam in self._cam_values else 0
        self.choice_cam.SetSelection(sel_cam_idx)
        btn_rescan = wx.Button(c_parent, label=_("Rescan Cameras && Microphones"))
        btn_rescan.Bind(wx.EVT_BUTTON, self._on_rescan_devices_btn)
        cam_dev_row.Add(lbl_cam, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        cam_dev_row.Add(self.choice_cam, 1, wx.EXPAND | wx.RIGHT, 6)
        cam_dev_row.Add(btn_rescan, 0)
        cam_box.Add(cam_dev_row, 0, wx.EXPAND | wx.ALL, 4)

        # Corner, Shape, Size, Border Color
        self._corner_keys = list(CORNER_ORDER)
        corner_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_corner = wx.StaticText(c_parent, label=_("Webcam &position:"))
        self.choice_corner = wx.Choice(c_parent, choices=[get_corner_label(k) for k in self._corner_keys])
        cur_corner = conf.get("webcamCorner", "bottom_right")
        self.choice_corner.SetSelection(self._corner_keys.index(cur_corner) if cur_corner in self._corner_keys else 0)
        corner_row.Add(lbl_corner, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        corner_row.Add(self.choice_corner, 1, wx.EXPAND)
        cam_box.Add(corner_row, 0, wx.EXPAND | wx.ALL, 4)

        self._shape_keys = list(SHAPE_ORDER)
        shape_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_shape = wx.StaticText(c_parent, label=_("Webcam &frame shape:"))
        self.choice_shape = wx.Choice(c_parent, choices=[get_shape_label(k) for k in self._shape_keys])
        cur_shape = conf.get("webcamShape", "circle")
        self.choice_shape.SetSelection(self._shape_keys.index(cur_shape) if cur_shape in self._shape_keys else 0)
        shape_row.Add(lbl_shape, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        shape_row.Add(self.choice_shape, 1, wx.EXPAND)
        cam_box.Add(shape_row, 0, wx.EXPAND | wx.ALL, 4)

        self._size_keys = list(SIZE_ORDER)
        self._border_keys = list(BORDER_COLORS_RGB.keys())
        sz_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_sz = wx.StaticText(c_parent, label=_("Overlay size:"))
        self.choice_size = wx.Choice(c_parent, choices=[get_size_label(k) for k in self._size_keys])
        cur_sz = conf.get("webcamSize", "medium")
        self.choice_size.SetSelection(self._size_keys.index(cur_sz) if cur_sz in self._size_keys else 1)

        lbl_bd = wx.StaticText(c_parent, label=_("Border color:"))
        self.choice_border = wx.Choice(c_parent, choices=[get_border_color_label(k) for k in self._border_keys])
        cur_bd = conf.get("webcamBorderColor", "cyan")
        self.choice_border.SetSelection(self._border_keys.index(cur_bd) if cur_bd in self._border_keys else 0)

        sz_row.Add(lbl_sz, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sz_row.Add(self.choice_size, 1, wx.RIGHT, 12)
        sz_row.Add(lbl_bd, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        sz_row.Add(self.choice_border, 1)
        cam_box.Add(sz_row, 0, wx.EXPAND | wx.ALL, 4)

        self.chk_mirror = wx.CheckBox(c_parent, label=_("Mirror webcam horizontally (natural view)"))
        self.chk_mirror.SetValue(bool(conf.get("webcamMirror", True)))
        cam_box.Add(self.chk_mirror, 0, wx.ALL, 4)

        btn_test_cam = wx.Button(c_parent, label=_("Check Webcam Framing && Lighting by Speech"))
        btn_test_cam.Bind(wx.EVT_BUTTON, self._on_test_webcam_btn)
        cam_box.Add(btn_test_cam, 0, wx.ALL, 4)

        main_sizer.Add(cam_box, 0, wx.EXPAND | wx.ALL, 6)

        # --- Group 3: Video Quality, Output & FFmpeg ---
        vid_box = wx.StaticBoxSizer(wx.VERTICAL, parent, label=_("Video Quality, Output Folder & FFmpeg"))
        v_parent = vid_box.GetStaticBox()

        self._qual_keys = ["balanced", "high", "ultra"]
        self._fps_vals = [24, 30, 60]
        q_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_q = wx.StaticText(v_parent, label=_("Video quality:"))
        self.choice_qual = wx.Choice(v_parent, choices=[get_quality_label(k) for k in self._qual_keys])
        cur_q = conf.get("videoQuality", "high")
        self.choice_qual.SetSelection(self._qual_keys.index(cur_q) if cur_q in self._qual_keys else 1)

        lbl_fps = wx.StaticText(v_parent, label=_("Frame rate (FPS):"))
        self.choice_fps = wx.Choice(v_parent, choices=[_("{fps} FPS").format(fps=f) for f in self._fps_vals])
        cur_fps = int(conf.get("fps", 30))
        self.choice_fps.SetSelection(self._fps_vals.index(cur_fps) if cur_fps in self._fps_vals else 1)

        q_row.Add(lbl_q, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        q_row.Add(self.choice_qual, 1, wx.RIGHT, 12)
        q_row.Add(lbl_fps, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        q_row.Add(self.choice_fps, 0)
        vid_box.Add(q_row, 0, wx.EXPAND | wx.ALL, 4)

        self.chk_hw = wx.CheckBox(
            v_parent,
            label=_("Use GPU hardware encoder automatically (NVIDIA / Intel / AMD) when available"),
        )
        self.chk_hw.SetValue(bool(conf.get("hardwareEncoder", True)))
        vid_box.Add(self.chk_hw, 0, wx.ALL, 4)

        self.chk_hide_panel = wx.CheckBox(
            v_parent,
            label=_("Hide NVDA+V control dialogs completely from captured video"),
        )
        self.chk_hide_panel.SetValue(bool(conf.get("hidePanelFromCapture", True)))
        vid_box.Add(self.chk_hide_panel, 0, wx.ALL, 4)

        cd_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_cd = wx.StaticText(v_parent, label=_("Pre-recording countdown (seconds):"))
        self.spin_countdown = wx.SpinCtrl(v_parent, min=0, max=10, initial=int(conf.get("countdownSeconds", 3)))
        self.chk_cues = wx.CheckBox(v_parent, label=_("Play short confirmation beeps (excluded from video)"))
        self.chk_cues.SetValue(bool(conf.get("soundCues", True)))
        cd_row.Add(lbl_cd, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        cd_row.Add(self.spin_countdown, 0, wx.RIGHT, 14)
        cd_row.Add(self.chk_cues, 0, wx.ALIGN_CENTER_VERTICAL)
        vid_box.Add(cd_row, 0, wx.ALL, 4)

        dir_row = wx.BoxSizer(wx.HORIZONTAL)
        lbl_dir = wx.StaticText(v_parent, label=_("Output folder:"))
        self.txt_outdir = wx.TextCtrl(v_parent, value=get_effective_output_dir(conf))
        btn_browse = wx.Button(v_parent, label=_("Browse..."))
        btn_browse.Bind(wx.EVT_BUTTON, self._on_browse_outdir)
        dir_row.Add(lbl_dir, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        dir_row.Add(self.txt_outdir, 1, wx.RIGHT, 6)
        dir_row.Add(btn_browse, 0)
        vid_box.Add(dir_row, 0, wx.EXPAND | wx.ALL, 4)

        ff_status = (
            _("Ready ({path})").format(path=ffmpeg_path)
            if ffmpeg_path
            else _("Not installed — Click the button to download automatically")
        )
        ff_row = wx.BoxSizer(wx.HORIZONTAL)
        self.lbl_ffmpeg = wx.StaticText(v_parent, label=_("FFmpeg encoder: {status}").format(status=ff_status))
        btn_dl_ff = wx.Button(v_parent, label=_("Auto-Install / Check FFmpeg"))
        btn_dl_ff.Bind(wx.EVT_BUTTON, self._on_install_ffmpeg_btn)
        ff_row.Add(self.lbl_ffmpeg, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
        ff_row.Add(btn_dl_ff, 0)
        vid_box.Add(ff_row, 0, wx.EXPAND | wx.ALL, 4)

        main_sizer.Add(vid_box, 0, wx.EXPAND | wx.ALL, 6)

    def _build_mic_choices(self, audios: List[dict]) -> List[str]:
        self._mic_values = ["wasapi_default"]
        labels = [_("Windows default microphone (WASAPI Auto - Recommended)")]
        for a in audios:
            self._mic_values.append(a["alt"])
            labels.append(_("DirectShow: {name}").format(name=a["name"]))
        return labels

    def _build_cam_choices(self, videos: List[dict]) -> List[str]:
        self._cam_values = ["auto"]
        if videos:
            best = videos[0]["name"]
            labels = [_("Auto-prioritize physical webcam ({name})").format(name=best)]
        else:
            labels = [_("Auto-select physical webcam (No camera detected yet)")]
        for v in videos:
            self._cam_values.append(v["alt"])
            tag = _("Physical Webcam") if is_physical_webcam_entry(v) else _("Virtual Camera")
            labels.append(f"{v['name']} ({tag})")
        return labels

    def _on_rescan_devices_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        ui.message(_("Scanning webcam and microphone devices..."))

        def _bg():
            ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=False)
            if not ff:
                wx.CallAfter(ui.message, _("FFmpeg was not found to scan devices. Please install FFmpeg first."))
                return
            videos, audios = list_dshow_devices(ff, force_refresh=True, non_blocking_ui=False)

            def _apply_ui():
                try:
                    if not self or self.IsBeingDeleted():
                        return
                    prev_cam = self._cam_values[max(0, self.choice_cam.GetSelection())] if self._cam_values else "auto"
                    cam_labels = self._build_cam_choices(videos)
                    self.choice_cam.Set(cam_labels)
                    self.choice_cam.SetSelection(self._cam_values.index(prev_cam) if prev_cam in self._cam_values else 0)

                    prev_mic = self._mic_values[max(0, self.choice_mic.GetSelection())] if self._mic_values else "wasapi_default"
                    mic_labels = self._build_mic_choices(audios)
                    self.choice_mic.Set(mic_labels)
                    self.choice_mic.SetSelection(self._mic_values.index(prev_mic) if prev_mic in self._mic_values else 0)
                except Exception:
                    return
                if videos:
                    names = ", ".join(v["name"] for v in videos)
                    ui.message(_("Found {count} webcam(s): {names}.").format(count=len(videos), names=names))
                else:
                    ui.message(_("No active physical webcam was found on Windows."))

            wx.CallAfter(_apply_ui)

        threading.Thread(target=_bg, name="NvdaStreamerRescanDevices", daemon=True).start()

    def _on_browse_outdir(self, evt) -> None:
        dlg = wx.DirDialog(self, _("Select folder to save recorded videos"), self.txt_outdir.GetValue())
        if dlg.ShowModal() == wx.ID_OK:
            self.txt_outdir.SetValue(dlg.GetPath())
        dlg.Destroy()

    def _on_install_ffmpeg_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        existing = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if existing:
            self.lbl_ffmpeg.SetLabel(_("FFmpeg encoder: Ready ({path})").format(path=existing))
            ui.message(_("FFmpeg encoder is already installed and ready!"))
            return

        def _update_lbl():
            try:
                if self and not self.IsBeingDeleted() and getattr(self, "lbl_ffmpeg", None):
                    self.lbl_ffmpeg.SetLabel(_("FFmpeg encoder: Installed successfully!"))
            except Exception:
                pass

        trigger_ffmpeg_auto_install(self, on_ready_cb=_update_lbl)

    def _on_test_webcam_btn(self, evt) -> None:
        conf = getattr(self, "_form_conf_ref", get_plugin_config())
        ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if not ff:
            ui.message(_("FFmpeg is not installed yet. Click Auto-Install FFmpeg first."))
            return
        cam_sel = self._cam_values[max(0, self.choice_cam.GetSelection())]
        ui.message(_("Capturing test frames to check framing and lighting, please hold still for 1 second..."))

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

        conf["outputDir"] = self.txt_outdir.GetValue().strip()


class StreamerSettingsPanel(settingsDialogs.SettingsPanel, _SettingsFormMixin):
    """Native NVDA Settings category panel (NVDA+N -> Preferences -> Settings -> NVDA Streamer Recorder)."""

    title = _("NVDA Streamer Recorder")

    def makeSettings(self, settingsSizer: wx.BoxSizer) -> None:
        self._build_form_controls(self, settingsSizer, get_plugin_config())

    def onSave(self) -> None:
        self._save_controls_to_conf(get_plugin_config())


class StandaloneSettingsDialog(wx.Dialog, _SettingsFormMixin):
    """Capture-excluded standalone settings dialog opened from NVDA+V -> [S]."""

    def __init__(self, parent: wx.Window, get_conf_fn: Callable[[], dict], on_saved_cb: Optional[Callable[[], None]] = None):
        super().__init__(
            parent,
            title=_("Advanced Settings - NVDA Streamer Video Recorder v{version}").format(version=get_addon_version()),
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
        ui.message(_("NVDA Streamer Recorder settings saved."))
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
            title=_("NVDA Streamer Studio v{version} (NVDA+V)").format(version=get_addon_version()),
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
            label=_("Select an action (Up/Down arrows then Enter, or press the shortcut key in brackets):"),
        )
        vbox.Add(lbl_list, 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)

        self.action_list = wx.ListBox(self, size=(680, 320))
        vbox.Add(self.action_list, 1, wx.EXPAND | wx.ALL, 8)

        btn_close = wx.Button(self, wx.ID_CANCEL, label=_("Close (Esc)"))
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
            prefix = _("RECORDING") if st == STATE_RECORDING else _("PAUSED")
            self.SetTitle(_("NVDA Streamer Studio - {prefix} ({elapsed})").format(prefix=prefix, elapsed=elapsed))
            self.lbl_banner.SetLabel(_("Status: {prefix} — Elapsed: {elapsed}").format(prefix=prefix, elapsed=elapsed))

    def _rebuild_items(self, preserve_idx: int = 0) -> None:
        conf = self._get_conf()
        st = self._engine.state
        elapsed = format_duration_hms(self._engine.get_elapsed_seconds())
        ff_path = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)

        detected_cam = None
        if ff_path and st == STATE_IDLE:
            videos, _unused_audios = list_dshow_devices(ff_path, non_blocking_ui=True)
            detected_cam = resolve_preferred_webcam(videos, conf.get("webcamDevice", "auto"))

        if st == STATE_RECORDING:
            status_txt = _("RECORDING ({elapsed}) — {audio}").format(
                elapsed=elapsed, audio=self._engine.active_isolation_summary
            )
        elif st == STATE_PAUSED:
            status_txt = _("PAUSED ({elapsed})").format(elapsed=elapsed)
        elif st == STATE_FINALIZING:
            status_txt = _("Finalizing and saving MP4 video...")
        else:
            status_txt = _("Ready to record")

        self.SetTitle(_("NVDA Streamer Studio - {status}").format(status=status_txt))
        self.lbl_banner.SetLabel(_("Status: {status}").format(status=status_txt))

        items: List[Tuple[str, str, Callable[[], bool]]] = []

        if not ff_path:
            items.append((
                "F",
                _("[F] Auto-Install FFmpeg Encoder (Missing - Press Enter to download once)"),
                self._act_install_ffmpeg,
            ))

        if st in (STATE_RECORDING, STATE_PAUSED, STATE_COUNTDOWN):
            items.append((
                "R",
                _("[R] Stop Recording & Save MP4 Video ({elapsed})").format(elapsed=elapsed),
                self._act_start_or_stop,
            ))
            pause_lbl = (
                _("[P] Pause Recording")
                if st == STATE_RECORDING
                else _("[P] Resume Recording")
            )
            items.append(("P", pause_lbl, self._act_pause_resume))
        else:
            items.append((
                "R",
                _("[R] Start New Recording Now (Screen + Webcam + Clean System Audio)"),
                self._act_start_or_stop,
            ))

        cam_on = bool(conf.get("webcamEnabled", True))
        corner_txt = get_corner_label(conf.get("webcamCorner", "bottom_right"))
        shape_txt = get_shape_label(conf.get("webcamShape", "circle"))
        size_txt = get_size_label(conf.get("webcamSize", "medium"))
        if cam_on:
            if st in (STATE_RECORDING, STATE_PAUSED):
                cam_hw_txt = self._engine.active_webcam_summary
            elif detected_cam is not None:
                cam_hw_txt = _("ON — {cam_name} ({shape}, {corner})").format(
                    cam_name=detected_cam["name"], shape=shape_txt, corner=corner_txt
                )
            else:
                cam_hw_txt = _("ON — No physical webcam detected ({shape}, {corner})").format(
                    shape=shape_txt, corner=corner_txt
                )
        else:
            cam_hw_txt = _("OFF")

        items.append(("W", _("[W] Streamer Webcam Overlay: {state}").format(state=cam_hw_txt), self._act_toggle_webcam))
        items.append(("G", _("[G] Cycle Webcam Position (Current: {corner})").format(corner=corner_txt), self._act_cycle_corner))
        items.append(("C", _("[C] Cycle Webcam Frame Shape (Current: {shape})").format(shape=shape_txt), self._act_cycle_shape))
        items.append(("Z", _("[Z] Cycle Webcam Overlay Size (Current: {size})").format(size=size_txt), self._act_cycle_size))

        if st == STATE_IDLE:
            items.append((
                "K",
                _("[K] Check Webcam Framing & Room Lighting by Speech"),
                self._act_check_webcam,
            ))

        sys_on = bool(conf.get("recordSystemAudio", True))
        sys_txt = (
            _("ON ({vol}%)").format(vol=conf.get("systemVolumePercent", 100))
            if sys_on
            else _("OFF")
        )
        items.append(("A", _("[A] System Audio Capture (Video, Music, Games): {state}").format(state=sys_txt), self._act_toggle_sys_audio))

        mic_on = bool(conf.get("recordMic", True))
        mic_txt = (
            _("ON ({vol}%)").format(vol=conf.get("micVolumePercent", 115))
            if mic_on
            else _("OFF (System audio only)")
        )
        items.append(("M", _("[M] Microphone Voiceover Capture: {state}").format(state=mic_txt), self._act_toggle_mic))

        excl_on = bool(conf.get("excludeNvdaAudio", True))
        duck_on = bool(conf.get("speakerMicDucking", False))
        if excl_on and duck_on:
            nvda_iso_txt = _("Speakers Max (Kernel isolation + Auto-mute mic while NVDA speaks)")
        elif excl_on:
            nvda_iso_txt = _("Headphones Standard (100% NVDA speech excluded from system audio)")
        else:
            nvda_iso_txt = _("OFF (NVDA speech will be recorded)")
        items.append(("N", _("[N] NVDA Speech Isolation Mode: {mode}").format(mode=nvda_iso_txt), self._act_cycle_nvda_isolation))

        items.append(("O", _("[O] Open Recorded Videos Folder"), self._act_open_folder))
        items.append(("S", _("[S] Advanced Settings (Quality, FPS, Webcam, Mic, FFmpeg...)"), self._act_open_settings))

        if self._browse_cb is not None:
            items.append((
                "B",
                _("[B] Toggle Browse Mode Screen Layout (Default NVDA+V command)"),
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
                for idx, (hk, _unused_lbl, fn) in enumerate(self._actions):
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
                _(
                    "FFmpeg video encoder is not installed on this PC.\n\n"
                    "Would you like the add-on to automatically download and install it now (one-time setup)?"
                ),
                _("Install FFmpeg Recorder"),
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
        ui.message(_("Streamer Webcam overlay enabled.") if new_val else _("Streamer Webcam overlay disabled."))
        return False

    def _act_cycle_corner(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamCorner", "bottom_right")
        idx = (CORNER_ORDER.index(cur) + 1) % len(CORNER_ORDER) if cur in CORNER_ORDER else 0
        nxt = CORNER_ORDER[idx]
        conf["webcamCorner"] = nxt
        ui.message(_("Webcam position set to {corner}.").format(corner=get_corner_label(nxt)))
        return False

    def _act_cycle_shape(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamShape", "circle")
        idx = (SHAPE_ORDER.index(cur) + 1) % len(SHAPE_ORDER) if cur in SHAPE_ORDER else 0
        nxt = SHAPE_ORDER[idx]
        conf["webcamShape"] = nxt
        ui.message(_("Webcam frame shape set to {shape}.").format(shape=get_shape_label(nxt)))
        return False

    def _act_cycle_size(self) -> bool:
        conf = self._get_conf()
        cur = conf.get("webcamSize", "medium")
        idx = (SIZE_ORDER.index(cur) + 1) % len(SIZE_ORDER) if cur in SIZE_ORDER else 0
        nxt = SIZE_ORDER[idx]
        conf["webcamSize"] = nxt
        ui.message(_("Webcam overlay size set to {size}.").format(size=get_size_label(nxt)))
        return False

    def _act_check_webcam(self) -> bool:
        conf = self._get_conf()
        ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
        if not ff:
            ui.message(_("Please press F to install FFmpeg before checking the webcam."))
            return False
        ui.message(_("Checking physical webcam framing and lighting, please hold still for 1 second..."))

        def _bg():
            report = check_webcam_framing_and_lighting(ff, conf.get("webcamDevice", "auto"))
            wx.CallAfter(ui.message, report)

        threading.Thread(target=_bg, daemon=True).start()
        return False

    def _act_toggle_sys_audio(self) -> bool:
        conf = self._get_conf()
        new_val = not bool(conf.get("recordSystemAudio", True))
        conf["recordSystemAudio"] = new_val
        ui.message(_("System audio capture enabled.") if new_val else _("System audio capture disabled."))
        return False

    def _act_toggle_mic(self) -> bool:
        conf = self._get_conf()
        new_val = not bool(conf.get("recordMic", True))
        conf["recordMic"] = new_val
        ui.message(
            _("Microphone voiceover enabled.")
            if new_val
            else _("Microphone disabled (System audio only).")
        )
        return False

    def _act_cycle_nvda_isolation(self) -> bool:
        conf = self._get_conf()
        excl = bool(conf.get("excludeNvdaAudio", True))
        duck = bool(conf.get("speakerMicDucking", False))
        if excl and not duck:
            conf["excludeNvdaAudio"] = True
            conf["speakerMicDucking"] = True
            ui.message(_("Speakers Max mode: NVDA excluded at kernel level and microphone auto-muted while NVDA speaks."))
        elif excl and duck:
            conf["excludeNvdaAudio"] = False
            conf["speakerMicDucking"] = False
            ui.message(_("NVDA speech isolation off: NVDA speech will be included in the video."))
        else:
            conf["excludeNvdaAudio"] = True
            conf["speakerMicDucking"] = False
            ui.message(_("Headphones Standard mode: 100% of NVDA speech excluded from system audio."))
        return False

    def _act_open_folder(self) -> bool:
        out_dir = get_effective_output_dir(self._get_conf())
        try:
            if IS_WINDOWS:
                os.startfile(out_dir)
            else:
                subprocess.Popen(["xdg-open", out_dir])
            ui.message(_("Opened recordings folder: {folder}").format(folder=os.path.basename(out_dir)))
        except Exception as exc:
            ui.message(_("Unable to open folder: {error}").format(error=exc))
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
