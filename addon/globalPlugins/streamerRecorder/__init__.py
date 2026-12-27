# -*- coding: utf-8 -*-
"""NVDA Global Plugin: NVDA Streamer Video Recorder (NVDA+V Single-Key Command Layer).

Workflow:
- Press `NVDA+V` once to enter the instant single-key command layer (focus stays in your current app).
- Then press a single key:
    R / Space : Start recording or stop & save MP4
    P         : Pause / Resume recording
    T         : Announce elapsed duration, webcam status & NVDA audio isolation mode
    W         : Toggle Streamer Webcam overlay
    G         : Cycle webcam corner position (4 corners)
    C         : Cycle webcam frame shape (Bubble Circle / Rounded 16:9 / Flat 16:9)
    Z         : Cycle webcam overlay size (Small / Medium / Large)
    K         : Check webcam framing & room lighting by speech
    M         : Toggle microphone voiceover capture
    A         : Toggle system audio capture
    N         : Cycle NVDA speech isolation mode (Headphones Standard / Speakers Max / Off)
    O         : Open recorded videos folder
    S         : Open Advanced Settings dialog
    U         : Open accessible action list hub
    F         : Auto-download & install FFmpeg encoder
    B         : Toggle browser screen layout (original NVDA+V browse mode command)
    H / F1    : Show browseable single-key shortcut reference
    Esc       : Cancel command layer
"""

import inspect
import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import api
import globalPluginHandler
import globalVars
import gui
from gui import settingsDialogs
from scriptHandler import script
import tones
import ui
import wx

from .configSpec import (
    CORNER_ORDER,
    SHAPE_ORDER,
    SIZE_ORDER,
    get_addon_version,
    get_corner_label,
    get_effective_output_dir,
    get_plugin_config,
    get_shape_label,
    get_size_label,
)
from .ffmpegManager import (
    check_webcam_framing_and_lighting,
    find_ffmpeg_executable,
    list_dshow_devices,
    resolve_preferred_webcam,
    warm_ffmpeg_and_devices_async,
)
from .i18n import _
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


def _get_layer_help_text() -> str:
    """Return localized browseable shortcut help for the active NVDA UI language."""
    return _(
        "NVDA STREAMER VIDEO RECORDER v{version} — Founded by Nguyen Van Khang\n"
        "Official Support Email: k90421173@gmail.com\n\n"
        "SINGLE-KEY COMMANDS AFTER PRESSING NVDA+V:\n"
        "- R or Space: Start a new recording, or stop and save the MP4 file.\n"
        "- P: Pause or resume the current recording session.\n"
        "- T: Announce elapsed time, physical webcam name, and audio isolation mode.\n"
        "- W: Toggle the Streamer Webcam PiP overlay on or off.\n"
        "- G: Cycle webcam corner position (Bottom-Right, Bottom-Left, Top-Left, Top-Right).\n"
        "- C: Cycle webcam frame shape (Streamer Circle, Rounded 16:9, Flat 16:9).\n"
        "- Z: Cycle webcam overlay size (Compact 18%, Standard 24%, Large 32%).\n"
        "- K: Run spoken framing, privacy-shutter, and lighting check on the physical webcam.\n"
        "- M: Toggle microphone voiceover (disable Mic to record pure system audio only).\n"
        "- A: Toggle system audio capture (Video, Music, Browser, Games).\n"
        "- N: Cycle NVDA speech isolation (Headphones Standard / Speakers Max Ducking / Off).\n"
        "- O: Open the recorded videos output folder.\n"
        "- S: Open the Advanced Settings dialog.\n"
        "- U (or press NVDA+V twice): Open the arrow-navigable Studio Control Hub.\n"
        "- F: Auto-download and configure the FFmpeg encoder.\n"
        "- B: Toggle browser screen layout (original NVDA+V browse mode command).\n"
        "- H or F1: Open this browseable shortcut help window.\n"
        "- Esc: Exit the command layer.\n\n"
        "TIPS FOR 100% CLEAN SYSTEM AUDIO WITHOUT NVDA SPEECH:\n"
        "1. With NVDA isolation enabled (default), the add-on excludes NVDA at the Windows WASAPI kernel mixer,\n"
        "   preserving 100% of system video/music audio with zero NVDA speech in the MP4.\n"
        "2. If you use external speakers without headphones: select 'Speakers Max' mode (key N)\n"
        "   to auto-mute the microphone whenever NVDA speaks, or press M to mute the mic when not narrating.\n\n"
        "SUPPORT & LICENSE (GPL v2): Nguyen Van Khang — Email: k90421173@gmail.com"
    ).format(version=get_addon_version())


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
    `synthDriverHandler.synthDoneSpeaking`, and `speech.speechCanceled`, combined with a safety
    watchdog so acoustic speaker-ducking can never stick or miss utterances.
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
        for existing_ep, _unused_handler in self._hooks:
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
                    _("NVDA Streamer Recorder (&NVDA+V)..."),
                    _("Open the NVDA Streamer screen and webcam recording control hub"),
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
                ui.message(_("Recorder layer: R stop, P pause, T time, Esc cancel"))
            else:
                ui.message(_("Recorder layer: R start, W cam, K check cam, M mic, N NVDA isolation, U menu, H help"))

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
                ui.message(_("Unknown command key. Press NVDA+V then H to view the single-key list."))
            except Exception as exc:
                try:
                    import logHandler
                    logHandler.log.exception("NVDA Streamer Recorder layer command failed")
                except Exception:
                    pass
                tones.beep(200, 120)
                ui.message(_("Command execution error: {error}").format(error=exc))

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
                        _(
                            "FFmpeg video encoder is not installed on this PC.\n\n"
                            "Would you like the add-on to automatically download and install it now (one-time setup)?"
                        ),
                        _("Install FFmpeg Recorder"),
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
                cam_name = None
                if ff:
                    vids, _unused_audios = list_dshow_devices(ff, non_blocking_ui=True)
                    cam = resolve_preferred_webcam(vids, conf.get("webcamDevice", "auto"))
                    if cam:
                        cam_name = cam["name"]
                if cam_name:
                    ui.message(_("Streamer Webcam overlay enabled ({cam_name}).").format(cam_name=cam_name))
                else:
                    ui.message(_("Streamer Webcam overlay enabled."))
            else:
                ui.message(_("Streamer Webcam overlay disabled."))

        def _cmd_cycle_corner(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamCorner", "bottom_right")
            idx = (CORNER_ORDER.index(cur) + 1) % len(CORNER_ORDER) if cur in CORNER_ORDER else 0
            nxt = CORNER_ORDER[idx]
            conf["webcamCorner"] = nxt
            ui.message(_("Webcam position: {corner}.").format(corner=get_corner_label(nxt)))

        def _cmd_cycle_shape(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamShape", "circle")
            idx = (SHAPE_ORDER.index(cur) + 1) % len(SHAPE_ORDER) if cur in SHAPE_ORDER else 0
            nxt = SHAPE_ORDER[idx]
            conf["webcamShape"] = nxt
            ui.message(_("Webcam frame shape: {shape}.").format(shape=get_shape_label(nxt)))

        def _cmd_cycle_size(self) -> None:
            conf = self._get_conf()
            cur = conf.get("webcamSize", "medium")
            idx = (SIZE_ORDER.index(cur) + 1) % len(SIZE_ORDER) if cur in SIZE_ORDER else 0
            nxt = SIZE_ORDER[idx]
            conf["webcamSize"] = nxt
            ui.message(_("Webcam overlay size: {size}.").format(size=get_size_label(nxt)))

        def _cmd_check_webcam(self) -> None:
            if self._engine.state != STATE_IDLE:
                ui.message(_("Webcam framing check is only available before starting a recording."))
                return
            conf = self._get_conf()
            ff = find_ffmpeg_executable(conf.get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if not ff:
                ui.message(_("FFmpeg encoder is not installed. Press NVDA+V then F to auto-install."))
                return
            ui.message(_("Capturing test frames to check framing and lighting, please hold still for 1 second..."))

            def _bg():
                report = check_webcam_framing_and_lighting(ff, conf.get("webcamDevice", "auto"))
                wx.CallAfter(ui.message, report)

            threading.Thread(target=_bg, daemon=True).start()

        def _cmd_toggle_mic(self) -> None:
            conf = self._get_conf()
            new_val = not bool(conf.get("recordMic", True))
            conf["recordMic"] = new_val
            ui.message(
                _("Microphone voiceover enabled.")
                if new_val
                else _("Microphone disabled (System audio only).")
            )

        def _cmd_toggle_sys_audio(self) -> None:
            conf = self._get_conf()
            new_val = not bool(conf.get("recordSystemAudio", True))
            conf["recordSystemAudio"] = new_val
            ui.message(_("System audio capture enabled.") if new_val else _("System audio capture disabled."))

        def _cmd_cycle_nvda_isolation(self) -> None:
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

        def _cmd_open_folder(self) -> None:
            out_dir = get_effective_output_dir(self._get_conf())
            try:
                if IS_WINDOWS:
                    os.startfile(out_dir)
                else:
                    subprocess.Popen(["xdg-open", out_dir])
                ui.message(_("Opened recordings folder: {folder}").format(folder=os.path.basename(out_dir)))
            except Exception as exc:
                ui.message(_("Unable to open folder: {error}").format(error=exc))

        def _cmd_open_settings(self) -> None:
            wx.CallAfter(open_standalone_settings, self._get_conf)

        def _cmd_open_menu_ui(self) -> None:
            wx.CallAfter(show_studio_quick_hub, self._engine, self._get_conf, self._saved_browse_cb)

        def _cmd_install_ffmpeg(self) -> None:
            existing = find_ffmpeg_executable(self._get_conf().get("ffmpegCustomPath", ""), non_blocking_ui=True)
            if existing:
                ui.message(_("FFmpeg encoder is already installed and ready to record!"))
                return
            wx.CallAfter(trigger_ffmpeg_auto_install, gui.mainFrame)

        def _cmd_browse_layout(self) -> None:
            if self._saved_browse_cb is not None:
                cb = self._saved_browse_cb
                wx.CallAfter(cb)
            else:
                ui.message(_("Not currently in NVDA browse mode."))

        def _cmd_show_help(self) -> None:
            help_text = _get_layer_help_text()
            title = _("NVDA+V Shortcut Reference - NVDA Streamer Recorder v{version}").format(
                version=get_addon_version()
            )
            try:
                ui.browseableMessage(help_text, title)
            except Exception:
                ui.message(help_text)

        def _cmd_cancel_layer(self) -> None:
            tones.beep(360, 45)
            ui.message(_("Command cancelled."))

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
            description=_("Activate NVDA Streamer single-key command layer (press NVDA+V then R, P, T, W, G, C, Z, K, M, A, N, O, S, U, F, B, H)"),
            gesture="kb:NVDA+v",
            speakOnDemand=True,
        )
        def script_openStreamerHub(self, gesture):
            self._enter_layer(gesture)

        @_compat_script(
            description=_("Start or stop Streamer video recording immediately"),
            gesture="kb:NVDA+shift+v",
        )
        def script_toggleRecordingImmediate(self, gesture):
            self._cmd_start_or_stop()

        @_compat_script(
            description=_("Pause or resume current Streamer video recording"),
            gesture="kb:NVDA+alt+v",
        )
        def script_togglePauseImmediate(self, gesture):
            self._engine.toggle_pause()

        @_compat_script(
            description=_("Report recording duration, physical webcam status, and NVDA audio isolation mode"),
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
