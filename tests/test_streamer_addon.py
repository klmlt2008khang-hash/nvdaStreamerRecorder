# -*- coding: utf-8 -*-
"""Unit, localization, packaging, and Store-compliance tests for nvdaStreamerRecorder."""

import ast
import gettext
import os
import pathlib
import py_compile
import sys
import tempfile
import types
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADDON_DIR = ROOT / "addon"
PLUGIN_PARENT = ADDON_DIR / "globalPlugins"
TOOLS_DIR = ROOT / "tools"

if str(PLUGIN_PARENT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_PARENT))
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def _install_nvda_stubs() -> None:
    """Install lightweight NVDA module stubs for standalone unittest execution."""
    if "globalPluginHandler" in sys.modules:
        return

    class _DummyGlobalPlugin:
        def __init__(self, *args, **kwargs):
            pass

        def terminate(self, *args, **kwargs):
            pass

    class _DummySettingsPanel:
        pass

    def _dummy_script(**kwargs):
        def _dec(fn):
            fn.__dict__.update(kwargs)
            return fn
        return _dec

    api_mod = types.ModuleType("api")
    gph_mod = types.ModuleType("globalPluginHandler")
    gph_mod.GlobalPlugin = _DummyGlobalPlugin

    gv_mod = types.ModuleType("globalVars")
    gv_mod.appArgs = types.SimpleNamespace(secure=False, configPath=None)

    sd_mod = types.ModuleType("gui.settingsDialogs")
    sd_mod.SettingsPanel = _DummySettingsPanel
    sd_mod.NVDASettingsDialog = types.SimpleNamespace(categoryClasses=[])

    gui_mod = types.ModuleType("gui")
    gui_mod.settingsDialogs = sd_mod
    gui_mod.mainFrame = types.SimpleNamespace(sysTrayIcon=None)

    sh_mod = types.ModuleType("scriptHandler")
    sh_mod.script = _dummy_script

    tones_mod = types.ModuleType("tones")
    tones_mod.beep = lambda *a, **kw: None

    ui_mod = types.ModuleType("ui")
    ui_mod.message = lambda *a, **kw: None
    ui_mod.browseableMessage = lambda *a, **kw: None

    wx_mod = types.ModuleType("wx")
    wx_mod.Dialog = type("Dialog", (), {})
    wx_mod.Window = type("Window", (), {})
    wx_mod.BoxSizer = type("BoxSizer", (), {})
    wx_mod.Sizer = type("Sizer", (), {})
    wx_mod.KeyEvent = type("KeyEvent", (), {})
    wx_mod.MenuItem = type("MenuItem", (), {})
    wx_mod.OK = 1
    wx_mod.CANCEL = 2
    wx_mod.YES = 4
    wx_mod.YES_NO = 8
    wx_mod.ICON_INFORMATION = 16
    wx_mod.ICON_QUESTION = 32
    wx_mod.ICON_ERROR = 64
    wx_mod.DEFAULT_DIALOG_STYLE = 0
    wx_mod.RESIZE_BORDER = 0
    wx_mod.ID_OK = 1
    wx_mod.ID_CANCEL = 2
    wx_mod.CallAfter = lambda fn, *a, **kw: None
    wx_mod.CallLater = lambda *a, **kw: None

    ah_mod = types.ModuleType("addonHandler")
    ah_mod.initTranslation = lambda: None

    for name, mod in (
        ("api", api_mod),
        ("globalPluginHandler", gph_mod),
        ("globalVars", gv_mod),
        ("gui", gui_mod),
        ("gui.settingsDialogs", sd_mod),
        ("scriptHandler", sh_mod),
        ("tones", tones_mod),
        ("ui", ui_mod),
        ("wx", wx_mod),
        ("addonHandler", ah_mod),
    ):
        sys.modules[name] = mod


_install_nvda_stubs()


class TestSyntaxAndCompatibility(unittest.TestCase):
    def test_all_python_files_compile_and_are_py37_safe(self) -> None:
        for py_path in sorted(ADDON_DIR.rglob("*.py")):
            with self.subTest(file=str(py_path)):
                py_compile.compile(str(py_path), doraise=True)
                src = py_path.read_text(encoding="utf-8")
                tree = ast.parse(src, filename=str(py_path))
                for node in ast.walk(tree):
                    self.assertFalse(
                        isinstance(node, ast.NamedExpr),
                        f"Walrus operator ':=' found in {py_path} (unsupported on Python 3.7)",
                    )
                    if py_path.name != "i18n.py":
                        self.assertFalse(
                            isinstance(node, ast.Name) and node.id == "_" and isinstance(node.ctx, ast.Store),
                            f"Local variable '_' shadows gettext in {py_path}:{getattr(node, 'lineno', 0)}",
                        )


class TestLocalizationCatalog(unittest.TestCase):
    def test_po_and_mo_complete_with_matching_placeholders(self) -> None:
        import compile_translations

        msgids = compile_translations.extract_msgids(ADDON_DIR)
        self.assertGreaterEqual(len(msgids), 200)

        catalog = compile_translations.parse_po(compile_translations.PO_PATH)
        for m in msgids:
            self.assertIn(m, catalog, f"Missing PO entry for: {m!r}")
            self.assertTrue(catalog[m].strip(), f"Empty PO translation for: {m!r}")

        mo_path = compile_translations.MO_PATH
        self.assertTrue(mo_path.is_file(), "Compiled nvda.mo missing")
        with mo_path.open("rb") as fp:
            tr = gettext.GNUTranslations(fp)
        for m in msgids:
            vi_text = tr.gettext(m)
            self.assertTrue(vi_text.strip())
            if m not in ("DirectShow: {name}", "{fps} FPS"):
                self.assertNotEqual(vi_text, m, f"Untranslated string in MO: {m!r}")

    def test_runtime_en_and_vi_switching(self) -> None:
        from streamerRecorder import configSpec, ffmpegManager, i18n, recorderEngine

        mo_path = ADDON_DIR / "locale" / "vi" / "LC_MESSAGES" / "nvda.mo"
        with mo_path.open("rb") as fp:
            vi_tr = gettext.GNUTranslations(fp)

        orig_getter = i18n._nvda_gettext
        try:
            # English
            i18n._nvda_gettext = None
            self.assertEqual(configSpec.get_corner_label("bottom_right"), "Bottom-right corner")
            self.assertEqual(configSpec.get_shape_label("circle"), "Streamer circle (Bubble)")
            self.assertEqual(configSpec.get_size_label("medium"), "Standard Streamer (24%)")
            self.assertEqual(configSpec.get_border_color_label("cyan"), "Neon Cyan")
            self.assertEqual(configSpec.get_quality_label("high"), "High Full HD (Sharp - Recommended)")

            dark = bytes([2] * (96 * 72 * 3))
            dark_en = ffmpegManager.analyze_webcam_frames_rgb(dark, None, 96, 72, cam_name="USB Cam")
            self.assertIn("privacy shutter", dark_en.lower())

            eng = recorderEngine.StreamerRecorderEngine(
                get_conf_fn=lambda: dict(configSpec.DEFAULT_SETTINGS, webcamEnabled=False),
                is_nvda_speaking_fn=lambda: False,
                notify_user_fn=lambda msg, err: None,
                play_cue_fn=lambda kind: None,
            )
            self.assertIn("Ready to record", eng.get_status_report())

            # Vietnamese
            i18n._nvda_gettext = vi_tr.gettext
            self.assertEqual(configSpec.get_corner_label("bottom_right"), "Góc dưới bên phải")
            self.assertEqual(configSpec.get_shape_label("circle"), "Hình tròn Streamer (Bubble)")
            self.assertEqual(configSpec.get_size_label("medium"), "Vừa chuẩn Streamer (24%)")
            self.assertEqual(configSpec.get_border_color_label("cyan"), "Xanh Cyan Neon")
            self.assertEqual(configSpec.get_quality_label("high"), "Cao Full HD (Sắc nét - Khuyên dùng)")

            dark_vi = ffmpegManager.analyze_webcam_frames_rgb(dark, None, 96, 72, cam_name="USB Cam")
            self.assertIn("nắp gạt che riêng tư", dark_vi.lower())
            self.assertIn("Sẵn sàng quay", eng.get_status_report())
        finally:
            i18n._nvda_gettext = orig_getter


class TestCoreFunctionality(unittest.TestCase):
    def test_dshow_parser_ffmpeg9_and_physical_priority(self) -> None:
        from streamerRecorder.ffmpegManager import parse_dshow_devices_output

        sample_stderr = "\n".join([
            '[in#0 @ 000001] "OBS Virtual Camera" (video)',
            '[in#0 @ 000001]   Alternative name "@device_sw_{860BB310-5D01-11D0-BD3B-00A0C911CE86}\\OBS"',
            '[in#0 @ 000001] "Integrated Webcam" (video)',
            '[in#0 @ 000001]   Alternative name "@device_pnp_\\\\?\\usb#vid_046d#global"',
            '[in#0 @ 000001] "Microphone Array (Realtek)" (audio)',
            '[in#0 @ 000001]   Alternative name "@device_cm_{33D9A762-90C8-11D0-BD43-00A0C911CE86}\\wave"',
        ])
        videos, audios = parse_dshow_devices_output(sample_stderr)
        self.assertEqual(len(videos), 2)
        self.assertEqual(videos[0]["name"], "Integrated Webcam")
        self.assertEqual(videos[1]["name"], "OBS Virtual Camera")
        self.assertEqual(len(audios), 1)
        self.assertEqual(audios[0]["name"], "Microphone Array (Realtek)")

    def test_framing_analyzer_centered_subject_en_and_vi(self) -> None:
        from streamerRecorder import ffmpegManager, i18n

        w, h = 96, 72
        frame = bytearray([128] * (w * h * 3))
        for y in range(24, 48):
            for x in range(36, 60):
                idx = (y * w + x) * 3
                frame[idx : idx + 3] = b"\xff\xff\xff"

        mo_path = ADDON_DIR / "locale" / "vi" / "LC_MESSAGES" / "nvda.mo"
        with mo_path.open("rb") as fp:
            vi_tr = gettext.GNUTranslations(fp)

        orig_getter = i18n._nvda_gettext
        try:
            i18n._nvda_gettext = None
            en_msg = ffmpegManager.analyze_webcam_frames_rgb(bytes(frame), None, w, h, cam_name="Logitech")
            self.assertIn("well-centered", en_msg.lower())

            i18n._nvda_gettext = vi_tr.gettext
            vi_msg = ffmpegManager.analyze_webcam_frames_rgb(bytes(frame), None, w, h, cam_name="Logitech")
            self.assertIn("cân đối ngay chính giữa", vi_msg.lower())
        finally:
            i18n._nvda_gettext = orig_getter

    def test_overlay_png_generation(self) -> None:
        from streamerRecorder.overlayAssets import compute_pip_dimensions, generate_streamer_overlay_pngs

        with tempfile.TemporaryDirectory() as tmp:
            for shape in ("circle", "rounded", "rect"):
                pw, ph = compute_pip_dimensions(1920, 1080, "medium", shape)
                self.assertEqual(pw % 2, 0)
                self.assertEqual(ph % 2, 0)
                mask_p, border_p = generate_streamer_overlay_pngs(
                    tmp, pw, ph, shape, "cyan", (0, 229, 255)
                )
                self.assertTrue(os.path.isfile(mask_p))
                self.assertTrue(os.path.isfile(border_p))
                self.assertTrue(pathlib.Path(mask_p).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))


class TestManifestAndPackage(unittest.TestCase):
    def test_manifest_and_built_addon_structure(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build_addon

        out_path = pathlib.Path(build_addon.build())
        self.assertTrue(out_path.is_file())
        self.assertEqual(out_path.name, "nvdaStreamerRecorder-1.2.0.nvda-addon")

        with zipfile.ZipFile(out_path, "r") as zf:
            names = set(zf.namelist())
            required = {
                "manifest.ini",
                "installTasks.py",
                "doc/en/readme.html",
                "doc/vi/readme.html",
                "locale/vi/manifest.ini",
                "locale/vi/LC_MESSAGES/nvda.po",
                "locale/vi/LC_MESSAGES/nvda.mo",
                "globalPlugins/streamerRecorder/__init__.py",
                "globalPlugins/streamerRecorder/i18n.py",
                "globalPlugins/streamerRecorder/configSpec.py",
                "globalPlugins/streamerRecorder/studioGui.py",
                "globalPlugins/streamerRecorder/recorderEngine.py",
                "globalPlugins/streamerRecorder/ffmpegManager.py",
                "globalPlugins/streamerRecorder/wasapiLoopback.py",
                "globalPlugins/streamerRecorder/overlayAssets.py",
            }
            for req in required:
                self.assertIn(req, names, f"Missing from package: {req}")
            for n in names:
                self.assertNotIn("__pycache__", n)
                self.assertFalse(n.endswith(".pyc"))

            en_doc = zf.read("doc/en/readme.html").decode("utf-8")
            self.assertIn("1.2.0", en_doc)
            self.assertIn("<svg", en_doc)
            self.assertIn("NVDA Streamer Video Recorder", en_doc)

            vi_doc = zf.read("doc/vi/readme.html").decode("utf-8")
            self.assertIn("1.2.0", vi_doc)

            manifest_txt = zf.read("manifest.ini").decode("utf-8")
            self.assertIn('name = "nvdaStreamerRecorder"', manifest_txt)
            self.assertIn('version = "1.2.0"', manifest_txt)
            self.assertIn('url = "https://github.com/klmlt2008khang-hash/nvdaStreamerRecorder"', manifest_txt)
            self.assertIn('minimumNVDAVersion = "2023.1.0"', manifest_txt)
            self.assertIn('lastTestedNVDAVersion = "2026.3.3"', manifest_txt)

            vi_manifest_txt = zf.read("locale/vi/manifest.ini").decode("utf-8")
            self.assertIn("summary =", vi_manifest_txt)
            self.assertIn("description =", vi_manifest_txt)
            self.assertIn("changelog =", vi_manifest_txt)


if __name__ == "__main__":
    unittest.main()
