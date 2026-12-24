# -*- coding: utf-8 -*-
"""Install and uninstall lifecycle hooks for NVDA Streamer Video Recorder."""

import os
import shutil


def onInstall():
    """Ensure runtime cache directories can be created cleanly after restart."""
    pass


def onUninstall():
    """Clean up temporary overlay/segment cache while preserving user recordings."""
    try:
        import globalVars
        user_cfg = getattr(globalVars.appArgs, "configPath", None)
        if user_cfg:
            cache_dir = os.path.join(user_cfg, "streamerRecorderCache")
            if os.path.isdir(cache_dir):
                shutil.rmtree(cache_dir, ignore_errors=True)
    except Exception:
        pass
