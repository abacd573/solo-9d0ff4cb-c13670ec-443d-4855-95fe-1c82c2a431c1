# -*- coding: utf-8 -*-
"""Flask 演练页入口。

运行：
    python3 app.py                 # 默认 0.0.0.0:8000
    PORT=8013 python3 app.py       # 自定义端口

容器中由 gunicorn 加载 ``app:app``（单 worker + gthread，保证内存中的
演练引擎状态一致）。
"""

from __future__ import annotations

import os

from flask import Flask, jsonify, render_template, request

from sim import (
    BOOT_SCREENS,
    DrillError,
    LinkDownError,
    BootDrillError,
    BootDrillConflict,
    engine,
    boot_drill,
)
from sim.screens import screen_meta


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.json.ensure_ascii = False  # 中文 JSON 直接输出，便于 curl 阅读

    # ------------------------------------------------------------------
    # 页面
    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        return render_template("index.html")

    # ------------------------------------------------------------------
    # 元信息 / 状态
    # ------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "service": "oob-boot-drill",
                        "screens": len(BOOT_SCREENS)})

    @app.get("/api/screens")
    def list_screens():
        return jsonify({"ok": True, "screens": BOOT_SCREENS,
                        "meta": [screen_meta(s) for s in BOOT_SCREENS]})

    @app.get("/api/state")
    def get_state():
        return jsonify(engine.state())

    # ------------------------------------------------------------------
    # 控制
    # ------------------------------------------------------------------
    @app.post("/api/config")
    def update_config():
        body = request.get_json(silent=True) or {}
        cap = body.get("step_cap", body.get("cap"))
        if cap is None:
            raise DrillError("缺少 step_cap 参数（每步字节上限）")
        state = engine.set_cap(cap)
        return jsonify({"ok": True, "state": state})

    @app.post("/api/advance")
    def advance():
        result = engine.advance()
        return jsonify(result)

    @app.post("/api/switch")
    def switch_screen():
        body = request.get_json(silent=True) or {}
        screen_id = body.get("screen_id")
        if not screen_id:
            raise DrillError("缺少 screen_id 参数")
        policy = body.get("policy")
        result = engine.switch_screen(screen_id, policy)
        return jsonify(result)

    @app.post("/api/disconnect")
    def disconnect():
        return jsonify(engine.disconnect())

    @app.post("/api/reconnect")
    def reconnect():
        return jsonify(engine.reconnect())

    @app.post("/api/reset")
    def reset():
        state = engine.reset()
        return jsonify({"ok": True, "items": [
            {"kind": "event",
             "event": {"id": 0, "type": "reset", "note": "演练已重置"}}],
            "state": state})

    @app.post("/api/late-drop")
    def report_late_drop():
        body = request.get_json(silent=True) or {}
        count = body.get("count", 1)
        state = engine.report_late_drop(count)
        return jsonify({"ok": True, "state": state})

    # ------------------------------------------------------------------
    # 第二轮演练：GRUB 菜单开放窗口 vs 内存检测按键（共享每步字节上限）
    # ------------------------------------------------------------------
    @app.get("/api/boot-drill/state")
    def boot_drill_state():
        return jsonify(boot_drill.state())

    @app.post("/api/boot-drill/start")
    def boot_drill_start():
        body = request.get_json(silent=True) or {}
        result = boot_drill.start(
            menu_open_steps=body.get("menu_open_steps", body.get("open_steps")),
            key_bytes=body.get("key_bytes", body.get("keys_bytes")),
            step_cap=body.get("step_cap", body.get("cap")),
            priority=body.get("priority"),
        )
        return jsonify(result)

    @app.post("/api/boot-drill/config")
    def boot_drill_config():
        body = request.get_json(silent=True) or {}
        cap = body.get("step_cap", body.get("cap"))
        if cap is None:
            raise DrillError("缺少 step_cap 参数（每步字节上限）")
        # 引擎返回 {ok, state} 信封，直接透传（与 /api/config 不同，那里引擎返回快照）
        return jsonify(boot_drill.set_cap(cap))

    @app.post("/api/boot-drill/priority")
    def boot_drill_priority():
        body = request.get_json(silent=True) or {}
        priority = body.get("priority")
        if not priority:
            raise DrillError("缺少 priority 参数（keys_first / menu_first）")
        result = boot_drill.set_priority(priority)
        return jsonify(result)

    @app.post("/api/boot-drill/submit-keys")
    def boot_drill_submit_keys():
        return jsonify(boot_drill.submit_keys())

    @app.post("/api/boot-drill/advance")
    def boot_drill_advance():
        return jsonify(boot_drill.advance())

    @app.post("/api/boot-drill/reset")
    def boot_drill_reset():
        state = boot_drill.reset()
        return jsonify({"ok": True, "state": state})

    # ------------------------------------------------------------------
    # 错误处理：API 一律返回 JSON
    # ------------------------------------------------------------------
    @app.errorhandler(DrillError)
    def handle_drill_error(exc: DrillError):
        code = 409 if isinstance(exc, (LinkDownError, BootDrillConflict)) else 400
        # 启动演练的错误回带演练快照，便于前端刷新面板；其余错误回带主演练快照。
        if isinstance(exc, BootDrillError):
            snapshot = boot_drill.state()
        else:
            snapshot = engine.state()
        return jsonify({"ok": False, "error": exc.__class__.__name__,
                        "message": str(exc),
                        "state": snapshot}), code

    @app.errorhandler(404)
    def handle_404(_exc):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "NotFound",
                            "message": f"未知接口：{request.path}"}), 404
        return render_template("index.html"), 404

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    # threaded=True 让多个控制请求与静态资源可并发；引擎内部有锁。
    app.run(host="0.0.0.0", port=port, threaded=True, debug=False)
