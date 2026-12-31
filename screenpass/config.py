# -*- coding: utf-8 -*-
"""Configuration loader for ScreenPass Relay.

Profiles are JSON files under ``config/``. Every value has a sensible default in
``DEFAULTS``; a profile only overrides what it needs. Relative paths are resolved
against the project root, never against the current working directory.
"""
from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS: Dict[str, Any] = {
    "profile": "default",
    "runtime_dir": "./runtime",
    "app": {
        "name": "示例屏码转发",
        "brand_initial": "示",
        "subtitle": "桌面端屏幕码 · 实时转发",
        "page_title": "屏码转发",
        "qr_title": "取码",
        "qr_hint": "请将下方二维码对准扫码设备",
        "footer": "示例屏码转发 · 实时同步",
        "event_label": "本次变动",
        "event_empty": "暂无变动记录",
        "event_confirmed": "已确认",
        "history_title": "变动记录",
        "history_empty": "暂无记录",
        "unit": "点",
        "quota_label": "总点数",
        "quota_used_label": "当前已用",
        "quota_remain_label": "剩余点数",
        "quota_total": 0,
        "show_events": True,
        "gate_title": "请输入访问密码",
        "gate_hint": "请输入 4 位数字密码，验证后查看内容",
        "gate_button": "进 入",
        "gate_foot": "· 仅限本人使用 · 请勿转发链接",
        "notices": [
            "· 页面会自动同步最新内容，无需手动刷新。",
            "· 仅限本人授权设备使用，请勿公开分享链接。",
        ],
    },
    "capture": {
        "mode": "window",
        "window_title_contains": "示例窗口",
        "process_exe": "example.exe",
        "interval_active_s": 0.70,
        "interval_idle_s": 2.20,
        "viewer_active_window_s": 15.0,
        "on_demand_max_age_s": 0.70,
        "ok_grace_ms": 3600,
        "title_refresh_every_s": 5.0,
        "fast_window_s": 8.0,
        "image_dir": {
            "directory": "./runtime/inbox",
            "pattern": "*.png",
            "min_interval_s": 1.0,
        },
    },
    "code": {
        "dynamic_suffix_auto": True,
        "dynamic_tolerance_ms": 4000,
        "fallback_expire_ms": 120000,
        "render_box_size": 12,
        "render_border": 4,
        "crop_pad": 40,
        "crop_margin": 4,
    },
    "actions": {
        "restore_minimized": True,
        "tab_refresh": {
            "enabled": True,
            "home_tab": [0.176, 0.956],
            "target_tab": [0.503, 0.928],
            "wait_s": 0.90,
            "trigger_stale_s": 150.0,
            "retry_after_s": 20.0,
        },
        "value_refresh": {
            "enabled": True,
            "button_rel_qr": [0.60, 1.87],
            "second_click_s": 2.2,
            "ocr_boost_s": 8.0,
        },
        "decode_recovery": {
            "enabled": True,
            "after_failures": 3,
            "interval_s": 8.0,
        },
    },
    "counter": {
        "enabled": True,
        "ocr_min_interval_s": 0.45,
        "ocr_periodic_interval_s": 5.0,
        "region": {
            "center_rel_qr": [-0.45, 2.115],
            "half_width_rel_qr": 0.35,
            "half_height_rel_qr": 0.155,
        },
        "wide_region": {
            "x0_rel_qr": -0.80,
            "x1_rel_qr": 0.02,
            "y0_rel_qr": 1.96,
            "y1_rel_qr": 2.42,
        },
        "blue_filter": {"b_minus_r_gt": 45, "b_gt": 120, "b_minus_g_gt": 15},
        "margin_px": 4,
        "scale": 2,
        "min_score": 0.80,
        "records_prefix": "events",
    },
    "auth": {
        "password_file": "./secrets/passwords.txt",
        "fail_window_min": 10,
        "max_failures": 5,
        "block_min": 15,
        "session_ttl_h": 12,
        "error_delay_ms": 250,
        "password_length": 4,
    },
    "server": {
        "host": "127.0.0.1",
        "port": 8791,
        "path_token": "auto",
        "page_template": "./web/page.html",
    },
    "tunnel": {
        "provider": "localtunnel",
        "subdomain": "your-unique-subdomain",
        "health_interval_s": 30,
        "health_fails_to_restart": 2,
        "release_wait_s": 15,
        "start_timeout_s": 30,
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolve_path(cfg: Dict[str, Any], value: str, base: str | None = None) -> str:
    if not value:
        return value
    if os.path.isabs(value):
        return os.path.normpath(value)
    return os.path.normpath(os.path.join(base or PROJECT_ROOT, value))


def load_config(path: str | None = None) -> Dict[str, Any]:
    """Load a JSON profile. ``path`` may be ``None`` -> config/example.json."""
    if path is None:
        path = os.environ.get("SCREENPASS_CONFIG") or os.path.join(PROJECT_ROOT, "config", "example.json")
    path = os.path.abspath(path)
    with open(path, "r", encoding="utf-8") as f:
        user = json.load(f)
    cfg = deep_merge(DEFAULTS, user)
    cfg["_config_path"] = path
    cfg["_root"] = PROJECT_ROOT
    cfg["runtime_dir"] = resolve_path(cfg, cfg.get("runtime_dir") or "./runtime", PROJECT_ROOT)
    cap = cfg["capture"]
    if cap.get("mode") == "image_dir":
        cap["image_dir"]["directory"] = resolve_path(
            cfg, cap["image_dir"].get("directory") or "./runtime/inbox", PROJECT_ROOT
        )
    cfg["auth"]["password_file"] = resolve_path(
        cfg, cfg["auth"].get("password_file") or "./secrets/passwords.txt", PROJECT_ROOT
    )
    cfg["server"]["page_template"] = resolve_path(
        cfg, cfg["server"].get("page_template") or "./web/page.html", PROJECT_ROOT
    )
    return cfg
