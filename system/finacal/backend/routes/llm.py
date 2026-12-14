# -*- coding: utf-8 -*-
"""finacal 接入多 provider LLM 的统一调用路由。

底层是 backend/llm_client.py：渠道清单与本应用使用的模型都来自工作台
data/setting/llm.json（设置 → 模型配置 → 应用模型分配 → 金融看板），改完即时生效。
提供：
- POST /api/llm/chat    : 对话（可传 provider 覆盖，默认用设置页分配的；stream=true 走 SSE）
- POST /api/llm/image   : 图像生成
- POST /api/llm/interpret: AI 解读涨停预测
- GET  /api/llm/test    : 连通性自测（?provider=...）
- GET  /api/llm/info    : 返回各渠道配置与当前分配
"""
from flask import Blueprint, request, jsonify, Response, stream_with_context

from llm_client import (
    chat, chat_stream, test_call, image_generate, PROVIDERS, current_target,
)
from core.llm_helper import interpret_predictions as _interpret_predictions


def _target():
    """当前分配给金融看板的 (渠道, 模型)；没配好就返回 (None, None) 交给上层报错。"""
    try:
        name, model, _ = current_target()
        return name, model
    except Exception:
        return None, None


def create_llm_blueprint(deps: dict) -> Blueprint:
    bp = Blueprint("llm", __name__)

    @bp.route("/api/llm/info")
    def api_info():
        info = {name: {"base_url": c.get("base_url"), "default_model": c.get("model")}
                for name, c in PROVIDERS.items()}
        name, model = _target()
        return jsonify({"code": 0, "data": info, "default_provider": name,
                        "default_model": model})

    @bp.route("/api/llm/test")
    def api_test():
        provider = request.args.get("provider") or _target()[0]
        res = test_call(provider=provider,
                        model=request.args.get("model"),
                        prompt=request.args.get("prompt") or "用一句话介绍你自己")
        return jsonify({"code": 0 if res.get("ok") else 1, "data": res})

    @bp.route("/api/llm/chat", methods=["POST"])
    def api_chat():
        body = request.get_json(silent=True) or {}
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            return jsonify({"code": 1, "message": "messages 不能为空"}), 400
        cur_prov, cur_model = _target()
        provider = body.get("provider") or cur_prov
        if not provider:
            return jsonify({"code": 1, "message": "未配置可用渠道，请到工作台"
                                                  "「设置 → 模型配置」为金融看板分配"}), 400
        cfg = PROVIDERS.get(provider)
        if cfg is None:
            return jsonify({"code": 1, "message": "未知 provider: %s" % provider}), 400
        model = (body.get("model")
                 or (cur_model if provider == cur_prov else None)
                 or cfg.get("model"))
        temperature = float(body.get("temperature", 0.7))
        max_tokens = int(body.get("max_tokens", 1000))
        stream = bool(body.get("stream", False))
        with_reasoning = bool(body.get("with_reasoning", False))

        if not stream:
            try:
                reply = chat(messages, model=model, provider=provider,
                             temperature=temperature, max_tokens=max_tokens,
                             with_reasoning=with_reasoning)
            except Exception as exc:  # noqa
                return jsonify({"code": 1, "message": str(exc)}), 502
            return jsonify({"code": 0, "data": {"reply": reply, "model": model,
                                                 "provider": provider}})

        # 流式：使用 SSE 文本流返回
        def gen():
            try:
                def on_token(text, kind=None):
                    if kind == "reason":
                        yield "data: " + _json({"type": "reason", "delta": text}) + "\n\n"
                    else:
                        yield "data: " + _json({"type": "content", "delta": text}) + "\n\n"

                chat_stream(messages, model=model, provider=provider,
                            temperature=temperature, max_tokens=max_tokens,
                            on_token=on_token, with_reasoning=with_reasoning)
                yield "data: " + _json({"type": "done"}) + "\n\n"
            except Exception as exc:  # noqa
                yield "data: " + _json({"type": "error", "error": str(exc)}) + "\n\n"

        return Response(stream_with_context(gen()),
                        mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @bp.route("/api/llm/image", methods=["POST"])
    def api_image():
        body = request.get_json(silent=True) or {}
        prompt = body.get("prompt")
        if not prompt or not isinstance(prompt, str):
            return jsonify({"code": 1, "message": "prompt 不能为空"}), 400
        model = body.get("model") or "agnes-image-2.1-flash"
        n = int(body.get("n", 1))
        size = body.get("size") or "1024x1024"
        timeout = int(body.get("timeout", 180))
        try:
            urls = image_generate(prompt, model=model, n=n, size=size, timeout=timeout)
        except Exception as exc:  # noqa
            return jsonify({"code": 1, "message": str(exc)}), 502
        return jsonify({"code": 0, "data": {"images": urls, "model": model}})

    @bp.route("/api/llm/interpret", methods=["POST"])
    def api_interpret():
        """AI 解读涨停预测：取某预测批次（默认最新）的前排标的，调用 agnes 文本模型生成解读。"""
        body = request.get_json(silent=True) or {}
        get_db = deps.get("get_db")
        if get_db is None:
            return jsonify({"code": 1, "message": "未配置 get_db"}), 500
        conn = get_db()
        try:
            predict_date = body.get("predict_date")
            if not predict_date:
                row = conn.execute(
                    "SELECT MAX(predict_date) FROM limit_up_predictions").fetchone()
                predict_date = row[0] if row and row[0] else None
            if not predict_date:
                return jsonify({"code": 1, "message": "无预测数据"}), 404

            cur_prov, cur_model = _target()
            provider = body.get("provider") or cur_prov
            model = (body.get("model")
                     or (cur_model if provider == cur_prov else None)
                     or PROVIDERS.get(provider, {}).get("model"))
            top_k = int(body.get("top_k", 15))
            max_tokens = int(body.get("max_tokens", 1200))

            try:
                reply = _interpret_predictions(
                    conn, predict_date, provider=provider, model=model,
                    top_k=top_k, max_tokens=max_tokens)
            except Exception as exc:  # noqa
                return jsonify({"code": 1, "message": str(exc)}), 502

            target_row = conn.execute(
                "SELECT target_date FROM limit_up_predictions WHERE predict_date=? "
                "ORDER BY target_date LIMIT 1", (predict_date,)).fetchone()
            target_date = target_row[0] if target_row else None
            return jsonify({"code": 0, "data": {
                "predict_date": predict_date, "target_date": target_date,
                "provider": provider, "model": model,
                "interpretation": reply,
            }})
        finally:
            conn.close()

    return bp


# 兼容导入别名
from core.llm_helper import build_interpret_prompt as _build_interpret_prompt  # noqa: E402


def _json(obj):
    import json
    return json.dumps(obj, ensure_ascii=False)
