# -*- coding: utf-8 -*-
"""Configuration schema, safe NVDA AggregatedSection adapter, and persistent JSON store."""

import json
import os
import threading
from typing import Any, Dict

CONF_SECTION = "streamerRecorder"

CONF_SPEC = {
    "outputDir": "string(default='')",
    "fps": "integer(default=30, min=15, max=60)",
    "videoQuality": "option('high', 'ultra', 'balanced', default='high')",
    "hardwareEncoder": "boolean(default=True)",
    "excludeNvdaAudio": "boolean(default=True)",
    "speakerMicDucking": "boolean(default=False)",
    "recordSystemAudio": "boolean(default=True)",
    "recordMic": "boolean(default=True)",
    "systemVolumePercent": "integer(default=100, min=0, max=200)",
    "micVolumePercent": "integer(default=115, min=0, max=300)",
    "micNoiseFilter": "boolean(default=True)",
    "micDevice": "string(default='wasapi_default')",
    "webcamEnabled": "boolean(default=True)",
    "webcamDevice": "string(default='auto')",
    "webcamCorner": "option('bottom_right', 'bottom_left', 'top_right', 'top_left', default='bottom_right')",
    "webcamShape": "option('circle', 'rounded', 'rect', default='circle')",
    "webcamSize": "option('small', 'medium', 'large', default='medium')",
    "webcamBorderColor": "option('cyan', 'red', 'gold', 'white', 'green', 'none', default='cyan')",
    "webcamMirror": "boolean(default=True)",
    "hidePanelFromCapture": "boolean(default=True)",
    "countdownSeconds": "integer(default=3, min=0, max=10)",
    "soundCues": "boolean(default=True)",
    "ffmpegCustomPath": "string(default='')",
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "outputDir": "",
    "fps": 30,
    "videoQuality": "high",
    "hardwareEncoder": True,
    "excludeNvdaAudio": True,
    "speakerMicDucking": False,
    "recordSystemAudio": True,
    "recordMic": True,
    "systemVolumePercent": 100,
    "micVolumePercent": 115,
    "micNoiseFilter": True,
    "micDevice": "wasapi_default",
    "webcamEnabled": True,
    "webcamDevice": "auto",
    "webcamCorner": "bottom_right",
    "webcamShape": "circle",
    "webcamSize": "medium",
    "webcamBorderColor": "cyan",
    "webcamMirror": True,
    "hidePanelFromCapture": True,
    "countdownSeconds": 3,
    "soundCues": True,
    "ffmpegCustomPath": "",
}


def _get_settings_json_path() -> str:
    try:
        import globalVars
        cfg_root = getattr(globalVars.appArgs, "configPath", None)
        if cfg_root:
            d = os.path.join(cfg_root, "streamerRecorderCache")
            os.makedirs(d, exist_ok=True)
            return os.path.join(d, "settings.json")
    except Exception:
        pass
    d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "nvdaStreamerRecorder")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "settings.json")


class PluginConfigStore:
    """Thread-safe dictionary-compatible wrapper around NVDA's `config.conf[CONF_SECTION]`.

    Note: NVDA's `AggregatedSection` implements `__getitem__` and `__setitem__`
    without `dict.get()`. This adapter supports BOTH `store[key]` and `store.get(key, default)`
    safely, syncs with `config.conf`, and persists to `settings.json` immediately.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        self._json_path = _get_settings_json_path()
        self._load_initial()

    def _load_initial(self) -> None:
        with self._lock:
            # 1. Load from NVDA config.conf using strictly __getitem__
            try:
                import config
                config.conf.spec[CONF_SECTION] = CONF_SPEC
                nvda_sec = config.conf[CONF_SECTION]
                for k, def_v in DEFAULT_SETTINGS.items():
                    try:
                        val = nvda_sec[k]
                        if val is not None:
                            self._cache[k] = self._coerce(k, val, def_v)
                    except Exception:
                        pass
            except Exception:
                pass

            # 2. Overlay saved JSON settings (preserves settings even if NVDA save-on-exit is off)
            if os.path.isfile(self._json_path):
                try:
                    with open(self._json_path, "r", encoding="utf-8") as fp:
                        disk_data = json.load(fp)
                    if isinstance(disk_data, dict):
                        for k, def_v in DEFAULT_SETTINGS.items():
                            if k in disk_data and disk_data[k] is not None:
                                self._cache[k] = self._coerce(k, disk_data[k], def_v)
                except Exception:
                    pass

    @staticmethod
    def _coerce(key: str, val: Any, default_val: Any) -> Any:
        if isinstance(default_val, bool):
            if isinstance(val, str):
                return val.strip().lower() in ("1", "true", "yes", "on")
            return bool(val)
        if isinstance(default_val, int):
            try:
                return int(val)
            except Exception:
                return default_val
        if isinstance(default_val, str):
            return str(val)
        return val

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            return DEFAULT_SETTINGS.get(key, default)

    def __getitem__(self, key: str) -> Any:
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if key in DEFAULT_SETTINGS:
                return DEFAULT_SETTINGS[key]
            raise KeyError(key)

    def __setitem__(self, key: str, value: Any) -> None:
        with self._lock:
            def_v = DEFAULT_SETTINGS.get(key)
            coerced = self._coerce(key, value, def_v) if def_v is not None else value
            self._cache[key] = coerced

            try:
                import config
                config.conf[CONF_SECTION][key] = coerced
            except Exception:
                pass

            try:
                os.makedirs(os.path.dirname(self._json_path), exist_ok=True)
                with open(self._json_path, "w", encoding="utf-8") as fp:
                    json.dump(self._cache, fp, ensure_ascii=False, indent=2)
            except Exception:
                pass

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self._cache or key in DEFAULT_SETTINGS


_GLOBAL_STORE: PluginConfigStore | None = None


def get_plugin_config() -> PluginConfigStore:
    global _GLOBAL_STORE
    if _GLOBAL_STORE is None:
        _GLOBAL_STORE = PluginConfigStore()
    return _GLOBAL_STORE


CORNER_LABELS = {
    "bottom_right": "Góc dưới bên phải",
    "bottom_left": "Góc dưới bên trái",
    "top_right": "Góc trên bên phải",
    "top_left": "Góc trên bên trái",
}

CORNER_ORDER = ["bottom_right", "bottom_left", "top_left", "top_right"]

SHAPE_LABELS = {
    "circle": "Hình tròn Streamer (Bubble)",
    "rounded": "Hình chữ nhật bo góc (16:9)",
    "rect": "Hình chữ nhật viền phẳng (16:9)",
}

SHAPE_ORDER = ["circle", "rounded", "rect"]

SIZE_LABELS = {
    "small": "Nhỏ gọn (18%)",
    "medium": "Vừa chuẩn Streamer (24%)",
    "large": "Lớn rõ nét (32%)",
}

SIZE_ORDER = ["small", "medium", "large"]

BORDER_COLORS_RGB = {
    "cyan": ((0, 229, 255), "Xanh Cyan Neon"),
    "red": ((255, 59, 92), "Đỏ Live Stream"),
    "gold": ((255, 213, 79), "Vàng Hoàng Kim"),
    "white": ((255, 255, 255), "Trắng Tinh"),
    "green": ((0, 230, 118), "Xanh Lá Nổi Bật"),
    "none": ((0, 0, 0), "Không viền"),
}

QUALITY_LABELS = {
    "balanced": "Tiêu chuẩn (Nhẹ máy, tiết kiệm dung lượng)",
    "high": "Cao Full HD (Sắc nét - Khuyên dùng)",
    "ultra": "Siêu nét Studio (Chất lượng tối đa)",
}


def get_default_recordings_dir() -> str:
    home = os.path.expanduser("~")
    videos_root = os.path.join(home, "Videos")
    if not os.path.isdir(videos_root):
        videos_root = os.path.join(home, "Documents")
    target = os.path.join(videos_root, "NVDA Streamer Recordings")
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        target = home
    return target


def get_effective_output_dir(conf_section) -> str:
    try:
        custom = (conf_section["outputDir"] or "").strip()
    except Exception:
        custom = ""
    if custom:
        try:
            os.makedirs(custom, exist_ok=True)
            return custom
        except OSError:
            pass
    return get_default_recordings_dir()
