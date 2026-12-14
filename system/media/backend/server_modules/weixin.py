# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def _list_weixin_pages():
    """获取所有微信公众号后台标签页，编辑器页优先。"""
    pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    pages = [p for p in pages if "mp.weixin.qq.com" in p.get("url", "")]

    def sort_key(p):
        url = p.get("url", "")
        if "appmsg" in url and "action=edit" in url:
            return 0
        if "masssend" in url or "material" in url or "draft" in url:
            return 1
        return 2

    pages.sort(key=sort_key)
    return pages


def _probe_weixin_page(page):
    """
    探测微信公众号后台页面状态：登录、入口、编辑器。

    参数:
        page: Chrome DevTools 页面元信息。

    返回值:
        dict，包含 ready、needsLogin、hasEditor、hasArticleEntry 等字段。
    """
    try:
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.alt || el.title)) || '').trim();
              const shortTexts = Array.from(new Set(Array.from(document.querySelectorAll('button,a,span,div,li,[role="button"],input,textarea')).map(el => {
                if (!visible(el)) return '';
                const t = textOf(el).replace(/\\s+/g, ' ');
                if (!t || t.length > 24) return '';
                return t;
              }).filter(Boolean))).slice(0, 80);
              const hasText = patterns => shortTexts.some(t => patterns.some(p => p.test(t)));
              const titleInput = document.querySelector('input[name="title"], textarea[name="title"], #title, .js_title, [placeholder*="标题"], [aria-label*="标题"]');
              const iframeEditor = Array.from(document.querySelectorAll('iframe')).some(frame => {
                const desc = [frame.id, frame.name, frame.src, frame.className].join(' ');
                return /ueditor|editor|appmsg|rich/i.test(desc);
              });
              const editable = Array.from(document.querySelectorAll('[contenteditable="true"], textarea')).some(el => {
                if (!visible(el)) return false;
                const r = el.getBoundingClientRect();
                const desc = [el.id, el.className, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || ''].join(' ');
                return r.width > 220 && r.height > 80 && !/标题|title/i.test(desc);
              });
              const pageText = shortTexts.join(' ');
              return {
                ready: document.readyState,
                url: location.href,
                title: document.title,
                needsLogin: /扫码|扫描二维码|登录|微信扫一扫/.test(pageText) || /login/.test(location.href),
                hasEditor: !!titleInput && (iframeEditor || editable || /appmsg.*edit/.test(location.href)),
                hasContentManageEntry: hasText([/^内容管理$/, /^管理$/]),
                hasDraftEntry: hasText([/^草稿箱$/, /^草稿$/]),
                hasArticleEntry: hasText([/^图文消息$/, /^写图文$/, /^新建图文$/, /^新的图文$/]),
                hasCreateEntry: hasText([/^新的创作$/, /^新建$/, /^发表$/, /^创作$/]),
                shortTexts,
              };
            })()
            """,
            "returnByValue": True,
        }, timeout=20)
        return result.get("result", {}).get("result", {}).get("value") or {}
    except Exception as exc:
        return {"error": str(exc), "url": page.get("url")}


def click_weixin_text(texts, page=None, risk_level="balanced"):
    """
    在微信公众号后台点击一组候选文本中的最佳匹配项。

    参数:
        texts: list[str]，候选可见文本。
        page: 可选 Chrome 页面；为空时取微信公众号后台页。
        risk_level: 风控等级。

    返回值:
        dict，包含命中文本、坐标和点击结果。

    异常:
        RuntimeError: 找不到候选文本时抛出。
    """
    if page is None:
        pages = _list_weixin_pages()
        if not pages:
            raise RuntimeError("没有可控制的微信公众号后台页面")
        page = pages[0]
    expression = """
    (() => {
      const targets = __TARGETS__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.alt || el.title)) || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,li,[role="button"]'));
      const hits = [];
      for (const el of nodes) {
        if (!visible(el)) continue;
        const t = textOf(el);
        if (!t || t.length > 32) continue;
        let score = 0;
        for (const target of targets) {
          if (t === target) score = Math.max(score, 140);
          else if (t.indexOf(target) !== -1) score = Math.max(score, 80);
        }
        if (!score) continue;
        const r = el.getBoundingClientRect();
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 18;
        if (r.width >= 36 && r.height >= 22) score += 8;
        if (t.length <= 6) score += 12;
        if (/^文章$/.test(t)) score += 35;
        if (/图文消息|新的创作|草稿箱|内容管理/.test(t)) score += 18;
        if (r.top < 80) score -= 10;
        hits.push({el, text: t, score, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left)});
      }
      hits.sort((a, b) => b.score - a.score || a.top - b.top);
      const hit = hits[0];
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left)};
    })()
    """.replace("__TARGETS__", json.dumps(texts, ensure_ascii=False))
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
    }, timeout=20)
    value = result.get("result", {}).get("result", {}).get("value")
    if not value:
        raise RuntimeError("未找到微信公众号页面文本入口: " + " / ".join(texts))
    click_result = human_chrome_click(page, value["x"], value["y"], risk_level)
    value.update(click_result)
    return value


def wait_for_weixin_page_stable(page, timeout=12):
    """等待微信公众号页面脚本和入口菜单稳定。"""
    deadline = time.time() + timeout
    last_state = {}
    stable_hits = 0
    while time.time() < deadline:
        try:
            live_pages = _list_weixin_pages()
            if live_pages:
                page = live_pages[0]
            state = _probe_weixin_page(page)
            last_state = state
            ready = state.get("ready") == "complete"
            has_entry = any([
                state.get("hasEditor"),
                state.get("hasContentManageEntry"),
                state.get("hasDraftEntry"),
                state.get("hasCreateEntry"),
                state.get("hasArticleEntry"),
            ])
            if ready and has_entry and not state.get("needsLogin"):
                stable_hits += 1
                if stable_hits >= 2:
                    return {"ok": True, "state": state}
            else:
                stable_hits = 0
        except Exception as exc:
            last_state = {"error": str(exc)}
            stable_hits = 0
        time.sleep(0.6)
    return {"ok": False, "state": last_state}


def click_weixin_text_with_retry(texts, page=None, risk_level="balanced", timeout=10):
    """微信后台慢加载时，等待入口出现后再点击。"""
    deadline = time.time() + timeout
    last_error = ""
    last_state = None
    attempts = 0
    while time.time() < deadline:
        attempts += 1
        live_pages = _list_weixin_pages()
        if live_pages:
            page = live_pages[0]
        if page:
            stable = wait_for_weixin_page_stable(page, timeout=2.5)
            last_state = stable.get("state")
        try:
            hit = click_weixin_text(texts, page=page, risk_level=risk_level)
            return {"ok": True, "hit": hit, "attempts": attempts, "state": last_state}
        except RuntimeError as exc:
            last_error = str(exc)
            time.sleep(0.8)
    return {"ok": False, "error": last_error, "attempts": attempts, "state": last_state}


# ---- 发布落地/回读相关常量 ----
# 必须定义在下面的 wait_weixin_publish_landed 之前：它把这几个值当默认参数，
# def 时就要能求值（曾因定义在文件下方导致启动 NameError）。
WEIXIN_LOGIN_HOME = "https://mp.weixin.qq.com/"
# 点完「发表/继续发表」后等提交落地的时间。公众号发表是编辑页里的异步提交，
# 页面还要跑几秒；这期间绝不能跳转（见 wait_weixin_publish_landed 的说明）。
WEIXIN_PUBLISH_LAND_TIMEOUT = 40.0
WEIXIN_PUBLISH_LAND_POLL = 2.0
# 落地后额外静置几秒，再开始回读 —— 回读会开标签页/发 CDP 命令，别和提交抢那几秒
WEIXIN_PUBLISH_GRACE = 6.0


def _weixin_dialog_buttons(page, targets, timeout=15):
    """仍可见的、文本恰好等于 targets 的弹窗按钮清单。

    用途：判断「上一次点击有没有被平台接受」—— 点成功的话弹窗会关掉，这个清单就空了。
    只认弹窗（`.weui-desktop-dialog*` / `[role=dialog]` / `[class*=dialog]`）里的元素，
    避免把编辑器工具栏上同名的文字算进来。
    """
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent)) || '').trim().replace(/\\s+/g, ' ');
      const targets = __TARGETS__;
      const out = [];
      const dialogs = Array.from(document.querySelectorAll(
        '.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"]')).filter(visible);
      for (const d of dialogs) {
        for (const el of Array.from(d.querySelectorAll('button,a,span,div,[role="button"]'))) {
          if (!visible(el)) continue;
          const t = textOf(el);
          if (t && targets.indexOf(t) >= 0) {
            const r = el.getBoundingClientRect();
            out.push({text: t, top: Math.round(r.top), left: Math.round(r.left),
                      cls: String(el.className || '').slice(0, 80),
                      disabled: !!el.disabled || /disabled/.test(String(el.className || ''))});
          }
        }
      }
      return out.slice(0, 6);
    })()
    """.replace("__TARGETS__", json.dumps(list(targets), ensure_ascii=False))
    try:
        got = _weixin_eval(page, expression, timeout=timeout)
    except Exception as exc:
        app_log("warn", "weixin.dialog_buttons_probe_failed", error=str(exc))
        return None
    return got if isinstance(got, list) else []


def _weixin_click_dialog_button_dom(page, targets, timeout=15):
    """在弹窗里用 DOM 事件直接点按钮（坐标点击没被吃下去时的兜底）。

    为什么需要它：`human_chrome_click_from` 是按**量到的坐标**点的，弹窗还在动画里
    （淡入/位移）时量到的位置会偏，点下去就落在别的元素上 —— 表现是「日志里 ok=True、
    平台侧却没反应」。这里直接在元素上派发 mousedown/mouseup/click，绕开坐标。
    """
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent)) || '').trim().replace(/\\s+/g, ' ');
      const targets = __TARGETS__;
      const dialogs = Array.from(document.querySelectorAll(
        '.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"]')).filter(visible);
      for (const d of dialogs) {
        for (const el of Array.from(d.querySelectorAll('button,a,span,div,[role="button"]'))) {
          if (!visible(el)) continue;
          if (targets.indexOf(textOf(el)) < 0) continue;
          if (el.disabled || /disabled/.test(String(el.className || ''))) continue;
          const r = el.getBoundingClientRect();
          const opts = {bubbles: true, cancelable: true, view: window,
                        clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
          try { el.focus && el.focus(); } catch (_) {}
          ['mousedown', 'mouseup', 'click'].forEach(function (type) {
            el.dispatchEvent(new MouseEvent(type, opts));
          });
          return {text: textOf(el), top: Math.round(r.top), left: Math.round(r.left),
                  cls: String(el.className || '').slice(0, 80)};
        }
      }
      return null;
    })()
    """.replace("__TARGETS__", json.dumps(list(targets), ensure_ascii=False))
    try:
        return _weixin_eval(page, expression, timeout=timeout)
    except Exception as exc:
        app_log("warn", "weixin.dialog_dom_click_failed", targets=list(targets), error=str(exc))
        return None


def wait_weixin_publish_landed(page, timeout=WEIXIN_PUBLISH_LAND_TIMEOUT,
                               gap=WEIXIN_PUBLISH_LAND_POLL,
                               buttons_reader=None, text_reader=None, sleeper=None):
    """点完「发表/继续发表」后，等平台真的把这次提交吃下去。

    为什么必须等：点击只是把事件发出去。公众号发表是编辑页里的异步提交，页面还要跑几秒，
    这期间**任何跳转都可能把在途提交掐断**（2026-09-25：两步确认都点了、平台侧没发表、
    稿子停在「更新于 21:11」的草稿箱，而当时紧跟的回读校验正好把编辑页导航走了）。

    判据（任一命中即算落地）：
      - 「继续发表」按钮已从弹窗里消失（弹窗关掉了 —— 这是平台接受点击的直接证据）
      - 页面文本出现 发表成功/已发表/群发成功/发表中/正在发表 等信号

    参数:
        buttons_reader / text_reader / sleeper: 仅测试用，正常运行别传。

    返回值:
        (landed: bool, detail: str)。
    """
    targets = ["继续发表"]
    buttons_reader = buttons_reader or (lambda p, t: _weixin_dialog_buttons(p, t))
    text_reader = text_reader or (lambda p: str(_weixin_eval(
        p, "String((document.body && document.body.innerText) || '').slice(0, 4000)",
        timeout=15) or ""))
    sleeper = sleeper or time.sleep
    success_words = re.compile(r"发表成功|已发表|群发成功|发表中|正在发表|发送成功")

    deadline = time.time() + max(3.0, float(timeout))
    last = ""
    while True:
        try:
            buttons = buttons_reader(page, targets)
        except Exception as exc:
            app_log("warn", "weixin.publish_land_probe_failed", error=str(exc))
            buttons = None
        if buttons is not None and not buttons:
            return True, "确认弹窗已关闭（平台接受了这次发表）"
        try:
            text = text_reader(page) or ""
        except Exception as exc:
            app_log("warn", "weixin.publish_land_text_failed", error=str(exc))
            text = ""
        if success_words.search(text):
            return True, "页面已出现发表成功信号"
        last = "弹窗仍在（继续发表按钮可见）" if buttons else "弹窗状态读不到"
        if time.time() >= deadline:
            break
        sleeper(gap)
    return False, "等了 %.0f 秒，%s，平台没接受这次发表" % (timeout, last)


def click_weixin_publish_confirm_dialog(page=None, risk_level="balanced", timeout=26):
    """点击公众号发布后二次确认弹窗，并继续点击后续“继续发表”。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const disabled = el => {
        if (!el) return true;
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('aria-disabled') === 'true' ||
          /disabled|btn_disabled|weui-desktop-btn_disabled/.test(cls);
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const targets = __TARGETS__;
      const dialogs = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"], [class*="modal"]'))
        .map(el => {
          if (!visible(el)) return null;
          const r = el.getBoundingClientRect();
          const t = textOf(el);
          let score = 0;
          if (/发布|发表|群发|继续发表/.test(t)) score += 160;
          if (/确认|确定|预览|原创|付费|声明|发表后|发布后|群发后|继续发表/.test(t)) score += 90;
          if (/保存|草稿/.test(t)) score -= 40;
          if (/weui-desktop-dialog__wrp/.test(String(el.className || ''))) score += 20;
          return {el, text: t, score, rect: r, area: r.width * r.height};
        })
        .filter(v => v && v.score >= 140)
        .sort((a, b) => b.score - a.score || b.area - a.area);
      const dialog = dialogs[0] && dialogs[0].el;
      if (!dialog) return {open: false, dialog: null, button: null};
      const dr = dialog.getBoundingClientRect();
      const nodes = Array.from(dialog.querySelectorAll('.weui-desktop-dialog__ft button, .weui-desktop-dialog__ft [role="button"], .weui-desktop-dialog__ft a, button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!targets.includes(t)) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        let score = 300;
        if (el.closest('.weui-desktop-dialog__ft')) score += 220;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 140;
        if (/primary|weui-desktop-btn_primary/.test(cls)) score += 90;
        if (r.top > dr.bottom - 150) score += 130;
        if (t === '继续发表') score += 180;
        if (r.left < dr.left + dr.width * 0.55) score += 110;
        if (r.left > dr.left + dr.width * 0.7) score -= 80;
        if (disabled(el)) score -= 700;
        return {
          text: t,
          cls: cls.slice(0, 120),
          score,
          x: r.left + r.width / 2,
          y: r.top + r.height / 2,
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height),
          dialogText: textOf(dialog).slice(-500)
        };
      }).filter(Boolean).sort((a, b) => b.score - a.score || a.left - b.left);
      return {
        open: true,
        dialog: {
          text: textOf(dialog).slice(-500),
          top: Math.round(dr.top),
          left: Math.round(dr.left),
          w: Math.round(dr.width),
          h: Math.round(dr.height)
        },
        button: hits[0] || null,
        buttons: hits.slice(0, 4)
      };
    })()
    """
    expressions = {
        tuple(["发布", "发表", "群发"]): expression.replace("__TARGETS__", json.dumps(["发布", "发表", "群发"], ensure_ascii=False)),
        tuple(["继续发表"]): expression.replace("__TARGETS__", json.dumps(["继续发表"], ensure_ascii=False)),
    }

    def click_confirm_button(targets, step_timeout):
        target_expr = expressions[tuple(targets)]
        deadline = time.time() + step_timeout
        last_state = None
        while time.time() < deadline:
            state = _weixin_eval(page, target_expr, timeout=20) or {}
            last_state = state
            button = state.get("button")
            if button:
                hover = human_chrome_hover(page, button["x"], button["y"], risk_level)
                human_pause(risk_level, "hover_pause")
                click = human_chrome_click_from(page, button["x"], button["y"], button["x"], button["y"], risk_level)
                human_pause(risk_level, "step_pause")
                # 点完回头看一眼：**同一个按钮还在原地**说明这一下没被平台吃下去 ——
                # 最常见的原因是弹窗还在淡入/位移时量到的坐标偏了，点到了别处。
                # 这时补一次 DOM 直点（在元素上派发事件，不依赖坐标），并把补点记进日志，
                # 免得下次又只看到「ok=true 但平台侧没反应」。
                dom_click = None
                try:
                    time.sleep(1.2)
                    still = _weixin_dialog_buttons(page, list(targets)) or []
                    same = [b for b in still
                            if b.get("text") == button.get("text")
                            and abs(int(b.get("top") or 0) - int(button.get("top") or 0)) <= 4]
                    if same:
                        app_log("warn", "weixin.confirm_click_not_taken",
                                targets=list(targets), button=same[0])
                        dom_click = _weixin_click_dialog_button_dom(page, list(targets))
                        human_pause(risk_level, "step_pause")
                except Exception as exc:
                    app_log("warn", "weixin.confirm_click_recheck_failed", error=str(exc))
                return {"ok": True, "targets": targets, "button": button, "hover": hover,
                        "click": click, "state": state, "dom_click": dom_click}
            time.sleep(0.45)
        return {"ok": False, "targets": targets, "state": last_state}

    deadline = time.time() + timeout
    first_timeout = min(18, max(6, timeout - 6))
    first = click_confirm_button(["发布", "发表", "群发"], first_timeout)
    if not first.get("ok"):
        raise RuntimeError("未找到微信公众号发布确认弹窗左下角“发布”按钮: " + json.dumps(first.get("state"), ensure_ascii=False)[:600])

    remaining = max(4, deadline - time.time())
    continue_result = click_confirm_button(["继续发表"], min(10, remaining))
    if continue_result.get("ok"):
        return {"ok": True, "steps": [first, continue_result], "button": first.get("button"), "continue": continue_result}
    continue_state = continue_result.get("state") or {}
    continue_text = json.dumps(continue_state, ensure_ascii=False)
    if continue_state.get("open") and "继续发表" in continue_text:
        raise RuntimeError("已出现微信公众号“继续发表”弹窗，但未点到按钮: " + continue_text[:600])
    return {"ok": True, "steps": [first], "button": first.get("button"), "continue": continue_result, "continue_skipped": True}


# ── 发表结果回读校验 ──────────────────────────────────────────────────────────
# 「点到了发表按钮」≠「文章发出去了」。
# 2026-09-23 实测：9 条报成功的微信发布里有 4 条在公众号「发表记录」里查不到
# （09-14 / 09-19 / 09-20 以及当天 21:04 那篇），稿子还留在草稿箱 —— 因为原来
# 只看确认弹窗的点击结果：click_weixin_submit_button 里
#     publish_confirmed = action != "publish" or not confirm or bool(confirm_result)
# confirm_result 为真只说明 click_weixin_text 找到了元素并点了下去。表现就是
# 「定时任务好几天没动静」，而队列里全是 success。
# 所以发完必须回读平台侧的「发表记录」才算数；核对不上就抛错，交给上层
# daily_pipeline 的「退回待发 + 当天重试」处理（见 daily_pipeline._dp_defer_publish_row）。
# 观察窗口必须**大于平台的传播延迟**，否则会把成功的发布误判成失败。
# 2026-09-25 实测：21:58 发表成功，但「发表记录」到 ~21:59:25 才出现（约 1.5~2 分钟）；
# 当时窗口只有 4×10s≈40s → 假阴性 → 稿子被退回待发，620s 后重试就会**重复发布**同一篇。
# 所以把窗口拉到 10×18s≈3 分钟（含每次导航耗时，实测总耗时 ~3.5 分钟），覆盖 2 分钟延迟还有余量。
WEIXIN_VERIFY_TRIES = 10       # 发表落地到发表记录有延迟（实测 ~2 分钟），多读几次再判死
WEIXIN_VERIFY_GAP = 18.0       # 两次回读之间等几秒（总观察窗口 ≥3 分钟）
WEIXIN_VERIFY_NAV_TIMEOUT = 16
# 注：WEIXIN_LOGIN_HOME / WEIXIN_PUBLISH_LAND_* 定义在文件上方（_weixin_dialog_buttons 之前），
# 因为 wait_weixin_publish_landed 把它们当默认参数，def 时就要能求值。


def _weixin_is_editor_page(page):
    """这个标签页是不是「文章编辑页」。回读校验必须避开它。"""
    url = str((page or {}).get("url") or "")
    return "action=edit" in url


def _weixin_record_tab(timeout=12.0):
    """要一个**非编辑页**的微信标签页来读「发表记录」，没有就新开一个。

    为什么非要另开：2026-09-25 实测一次发布「两步确认都点了、平台侧却没发表、稿子留在草稿箱」。
    公众号的发表是编辑页里的异步提交，而回读校验会把拿到的标签页导航到发表记录 ——
    原来传进去的是编辑页本身，等于在提交在途时把页面跳走，很可能就是掐断提交的元凶。
    宁可多一个标签页，也不碰正在发布的那个。
    """
    deadline = time.time() + max(1.0, timeout)
    tried_open = False
    while time.time() < deadline:
        for p in _list_weixin_pages():
            if not _weixin_is_editor_page(p):
                return p
        if not tried_open:
            tried_open = True
            try:
                open_in_chrome(WEIXIN_LOGIN_HOME)
            except Exception as exc:
                app_log("warn", "weixin.record_tab_open_failed", error=str(exc))
                return None
        time.sleep(0.5)
    return None


def _weixin_title_key(text):
    """标题归一化：只留字母/数字/汉字，抹掉空白、标点与全半角差异。

    用 `[\\W_]+` 一把清掉所有非单词字符，比逐个列标点靠谱 —— 之前列了全角「，」
    却漏了半角「,」，同样一个标题两种标点就匹配不上，会把成功的发布误判成失败。
    """
    return re.sub(r"[\W_]+", "", str(text or ""))


def _weixin_record_lines(text):
    """把发表记录页切成「一行一条」的归一化标题列表。

    平台把这条信息渲染成
        ...
        已发表
        上汽再投10亿押注尚界，华为协同能走多远
        原创
        ...
    标题是**独立成行**的，所以逐行比对比「整页包含」准得多。
    """
    lines = []
    for raw in str(text or "").splitlines():
        key = _weixin_title_key(raw)
        # 太短的行（「原创」「0」「¥0.00」）没必要参与比对，只留像标题的
        if len(key) >= 4:
            lines.append(key)
    return lines


def _weixin_find_in_record(text, want):
    """在发表记录里找标题，返回 (found, how)。

    为什么不能直接 `want in 整页文本`：这套流水线会给**同一个热点反复换稿**
    （q=463 作废 → q=468 就是同一热点），新旧标题高度相似。若新稿标题恰好是
    某篇已发旧稿标题的**前缀**（新「上汽再投10亿押注尚界」vs 旧
    「上汽再投10亿押注尚界，华为协同能走多远」），整页包含会命中那篇旧稿，
    于是把「只进了草稿箱」误判成「已发表」—— 刚好把这个 bug 修回原样。
    逐行比对 + 只认「相等」和「列表把过长标题截断」两种情况，就不会误判。
    """
    if not want:
        return False, ""
    lines = _weixin_record_lines(text)
    for line in lines:
        if line == want:
            return True, "完全匹配"
    # 列表会把过长标题截断（末尾「…」被归一化抹掉）→ 行是标题的前缀
    for line in lines:
        if len(line) >= 12 and want.startswith(line):
            return True, "标题过长被列表截断（行内 %d 字）" % len(line)
    return False, ""


def read_weixin_publish_record(page):
    """读当前页正文（纯只读，不发任何东西）。用于核对「发表记录」。"""
    text = _weixin_eval(
        page,
        "String((document.body && (document.body.innerText || document.body.textContent)) || '').slice(0, 30000)",
        timeout=15,
    )
    return str(text or "")


def verify_weixin_published(title, page=None, tries=WEIXIN_VERIFY_TRIES, gap=WEIXIN_VERIFY_GAP):
    """回读公众号「发表记录」，确认这篇文章真的发出去了。

    参数:
        title: 期望出现在发表记录里的文章标题。
        page: 用来做跳转的后台标签页；不传就自动挑一个 mp.weixin.qq.com 的。

    返回值:
        (ok, detail)。ok=True 时可能只是「核对不可用」（打不开记录页/找不到标签页），
        这种情况按放行处理——不能因为环境问题把一次成功的发布判死。
    """
    want = _weixin_title_key(title)
    if not want:
        return True, "标题为空，跳过发表记录核对"
    # 不传 page 时**不要**用 _list_weixin_pages()[0]：那个函数刻意把编辑页排在第一位，
    # 拿它去读发表记录就等于把正在提交的编辑页导航走（见 _weixin_record_tab 的说明）
    page = page or _weixin_record_tab()
    if not page:
        return True, "找不到可用的微信公众号标签页，跳过发表记录核对"
    if _weixin_is_editor_page(page):
        app_log("warn", "weixin.verify_page_is_editor",
                url=str(page.get("url"))[:120])
        spare = _weixin_record_tab()
        if spare:
            page = spare
        else:
            return True, "只找到编辑页、不方便导航走，跳过发表记录核对"

    tries = max(1, int(tries))
    head = ""
    for attempt in range(1, tries + 1):
        try:
            # 每次都必须重新导航：发表记录是服务端渲染的列表，不重新加载的话
            # 重复读 DOM 只会拿到同一份旧内容，重试就没有意义了。
            nav = navigate_weixin_appmsgpublish_page(page, timeout=WEIXIN_VERIFY_NAV_TIMEOUT)
            if not nav.get("ok"):
                # 拿不到 token 就打不开记录页，无法核对 —— 别把发布判死，只记告警
                app_log("warn", "weixin.verify_nav_failed", state=nav, attempt=attempt)
                return True, "打不开发表记录页，跳过核对：%s" % (nav.get("reason") or "")
            text = read_weixin_publish_record(page)
            found, how = _weixin_find_in_record(text, want)
            if found:
                app_log("info", "weixin.verify_published", title=title, attempt=attempt, how=how)
                return True, "发表记录里已出现该标题（第 %d 次核对 · %s）" % (attempt, how)
            head = re.sub(r"\s+", " ", text).strip()[:180]
            app_log("warn", "weixin.verify_not_found", title=title, attempt=attempt,
                    tries=tries, head=head)
        except Exception as exc:
            app_log("warn", "weixin.verify_error", title=title, attempt=attempt,
                    error=str(exc)[:200])
        if attempt < tries:
            time.sleep(gap)
    return False, ("连读 %d 次发表记录都没找到《%s》，大概率只存进了草稿箱没有真发表；"
                   "记录页当前开头：%s" % (tries, title, head))


def _weixin_token_from_url(url):
    """从微信公众号后台 URL 中提取 token。"""
    try:
        import urllib.parse
        parsed = urllib.parse.urlparse(url or "")
        qs = urllib.parse.parse_qs(parsed.query)
        values = qs.get("token") or qs.get("Token")
        return values[0] if values else ""
    except Exception:
        return ""


def follow_weixin_draft_creation_path(page, risk_level="balanced"):
    """
    按用户指定路径进入公众号编辑器：内容管理 -> 草稿箱 -> 新的创作 -> 文章。

    参数:
        page: Chrome DevTools 页面元信息。
        risk_level: 风控等级。

    返回值:
        dict，包含每一步点击结果；某一步找不到会记录失败并继续尝试下一步。
    """
    steps = []
    wait_for_weixin_page_stable(page, timeout=12)
    for name, candidates in (
        ("content_management", ["内容管理"]),
        ("draft_box", ["草稿箱", "草稿"]),
        ("new_creation", ["新的创作", "新建", "创作"]),
        ("article_type", ["文章", "写文章", "图文消息", "写图文", "新建图文"]),
    ):
        result = click_weixin_text_with_retry(candidates, page=page, risk_level=risk_level, timeout=10)
        steps.append({"step": name, "ok": bool(result.get("ok")), "result": result})
        if not result.get("ok"):
            app_log("warn", "weixin.draft_path_step_missed", step=name, candidates=candidates, error=result.get("error"), state=result.get("state"))
        wait_for_weixin_page_stable(page, timeout=8)
        human_pause(risk_level, "step_pause")
    return {
        "ok": any(step.get("ok") for step in steps),
        "steps": steps,
    }


def wait_for_weixin_article_editor(timeout=120, risk_level="balanced"):
    """
    打开后等待并尽量通过真人路径进入微信公众号图文编辑器。

    参数:
        timeout: 最长等待秒数。
        risk_level: 风控等级。

    返回值:
        dict，Chrome 页面元信息。

    异常:
        RuntimeError: 超时、未登录或无法找到图文入口时抛出。
    """
    deadline = time.time() + timeout
    last_states = []
    path_attempts = 0
    last_path_attempt_at = 0.0
    while time.time() < deadline:
        pages = _list_weixin_pages()
        if not pages:
            time.sleep(0.8)
            continue
        last_states = []
        for page in pages:
            state = _probe_weixin_page(page)
            last_states.append({
                "url": state.get("url") or page.get("url"),
                "ready": state.get("ready"),
                "needsLogin": state.get("needsLogin"),
                "hasEditor": state.get("hasEditor"),
                "hasContentManageEntry": state.get("hasContentManageEntry"),
                "hasDraftEntry": state.get("hasDraftEntry"),
                "hasArticleEntry": state.get("hasArticleEntry"),
                "hasCreateEntry": state.get("hasCreateEntry"),
                "texts": (state.get("shortTexts") or [])[:12],
            })
            if state.get("hasEditor"):
                human_pause(risk_level, "step_pause")
                return page
            if state.get("needsLogin"):
                continue
            # 公众号必须优先按真实后台菜单路径进入：
            # 内容管理 -> 草稿箱 -> 新的创作 -> 文章。
            now = time.time()
            if path_attempts < 4 and now - last_path_attempt_at > 5.0:
                last_path_attempt_at = now
                path_attempts += 1
                wait_state = wait_for_weixin_page_stable(page, timeout=6)
                app_log("info", "weixin.before_follow_draft_path", attempt=path_attempts, state=wait_state.get("state"), stable=wait_state.get("ok"))
                result = follow_weixin_draft_creation_path(page, risk_level)
                app_log("info", "weixin.follow_draft_path", attempt=path_attempts, result=result)
                break
        time.sleep(0.8)
    raise RuntimeError(
        "等待微信公众号图文编辑器超时；请确认已在 Chrome 中完成扫码登录，并可按“内容管理 -> 草稿箱 -> 新的创作 -> 文章”进入编辑器。最近状态: "
        + json.dumps(last_states, ensure_ascii=False)[:800]
    )


def locate_and_clear_weixin_fields(page):
    """
    定位并清空微信公众号编辑器的标题、作者和正文输入区。

    参数:
        page: Chrome DevTools 页面元信息。

    返回值:
        dict，包含标题/作者/正文输入区坐标和调试信息。

    异常:
        RuntimeError: 找不到标题或正文输入区时抛出。
    """
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const scrollTopEverywhere = () => {
        try { window.scrollTo(0, 0); } catch (_) {}
        try { document.documentElement.scrollTop = 0; document.body.scrollTop = 0; } catch (_) {}
        Array.from(document.querySelectorAll('main,section,article,div')).forEach(el => {
          try {
            const s = getComputedStyle(el);
            if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 80) el.scrollTop = 0;
          } catch (_) {}
        });
      };
      scrollTopEverywhere();
      const fireInput = el => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'deleteContentBackward', data:null})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const clearTextEl = el => {
        if (!el) return false;
        el.focus();
        if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, ''); else el.value = '';
        } else if (el.isContentEditable) {
          el.innerHTML = '';
          el.innerText = '';
        } else {
          el.textContent = '';
        }
        fireInput(el);
        return true;
      };
      const describe = el => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return {
          tag: el.tagName,
          id: el.id || '',
          name: el.getAttribute('name') || '',
          cls: String(el.className || '').slice(0, 120),
          placeholder: el.getAttribute('placeholder') || '',
          aria: el.getAttribute('aria-label') || '',
          x: Math.round(r.left + r.width / 2),
          y: Math.round(r.top + Math.min(36, Math.max(18, r.height / 2))),
          w: Math.round(r.width),
          h: Math.round(r.height),
          top: Math.round(r.top),
          left: Math.round(r.left),
        };
      };
      const firstVisible = selectors => {
        for (const sel of selectors) {
          const el = document.querySelector(sel);
          if (visible(el)) return el;
        }
        return null;
      };
      let titleEl = firstVisible([
        'input[name="title"]',
        'textarea[name="title"]',
        '#title',
        '.js_title',
        'input[placeholder*="标题"]',
        'textarea[placeholder*="标题"]',
        '[aria-label*="标题"]',
        '[data-placeholder*="标题"]',
      ]);
      if (!titleEl) {
        const titleCandidates = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).map(el => {
          if (!visible(el)) return null;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          let score = 0;
          if (/标题|title/i.test(desc)) score += 100;
          if (r.top < 280 && r.height < 120 && r.width > 220) score += 35;
          if (r.height > 180) score -= 60;
          return {el, score};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        if (titleCandidates.length && titleCandidates[0].score > 30) titleEl = titleCandidates[0].el;
      }
      let authorEl = firstVisible([
        'input[name="author"]',
        'textarea[name="author"]',
        '#author',
        '.js_author',
        'input[placeholder*="作者"]',
        'textarea[placeholder*="作者"]',
        '[aria-label*="作者"]',
        '[data-placeholder*="作者"]',
      ]);
      if (!authorEl) {
        const authorCandidates = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).map(el => {
          if (!visible(el) || el === titleEl) return null;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          let score = 0;
          if (/作者|author/i.test(desc)) score += 120;
          if (titleEl) {
            const tr = titleEl.getBoundingClientRect();
            if (r.top > tr.top && r.top < tr.top + 180) score += 30;
          }
          if (r.height <= 90 && r.width > 120) score += 20;
          if (/标题|正文|内容|content|editor/i.test(desc)) score -= 80;
          return {el, score};
        }).filter(Boolean).sort((a,b) => b.score - a.score);
        if (authorCandidates.length && authorCandidates[0].score > 50) authorEl = authorCandidates[0].el;
      }
      const contentFrames = Array.from(document.querySelectorAll('iframe')).map(frame => {
        const desc = [frame.id, frame.name, frame.src, frame.className].join(' ');
        let body = null;
        try { body = frame.contentDocument && frame.contentDocument.body; } catch (_) {}
        if (!body) return null;
        const r = frame.getBoundingClientRect();
        let score = 0;
        if (/ueditor|editor|appmsg|rich|content/i.test(desc)) score += 90;
        if (r.width > 300 && r.height > 150) score += 35;
        if (titleEl && r.top > titleEl.getBoundingClientRect().top) score += 10;
        return {frame, body, score, r};
      }).filter(Boolean).sort((a,b) => b.score - a.score);
      let contentEl = null;
      let contentFrame = null;
      let contentMode = 'dom';
      if (contentFrames.length && contentFrames[0].score > 40) {
        contentFrame = contentFrames[0].frame;
        contentEl = contentFrames[0].body;
        contentMode = 'iframe';
      }
      if (!contentEl) {
        const contentCandidates = Array.from(document.querySelectorAll('[contenteditable="true"], textarea')).map(el => {
          if (!visible(el) || el === titleEl || el === authorEl) return null;
          if (el.id === 'js_description' || el.getAttribute('name') === 'digest' || /js_desc/.test(String(el.className || ''))) return null;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          let score = 0;
          if (/ProseMirror/.test(String(el.className || '')) && !/标题|title/.test(desc)) score += 140;
          if (/编辑|正文|内容|content|editor|rich/i.test(desc)) score += 80;
          if (r.width > 300 && r.height > 120) score += 45;
          if (/标题|title|作者|author/i.test(desc)) score -= 80;
          if (/摘要|digest|description|js_desc/i.test(desc)) score -= 240;
          if (titleEl && r.top > titleEl.getBoundingClientRect().top) score += 10;
          return {el, score, area: r.width * r.height};
        }).filter(Boolean).sort((a,b) => b.score - a.score || b.area - a.area);
        if (contentCandidates.length && contentCandidates[0].score > 35) contentEl = contentCandidates[0].el;
      }
      const titleOk = clearTextEl(titleEl);
      const authorOk = authorEl ? clearTextEl(authorEl) : false;
      let contentOk = false;
      let contentPoint = null;
      if (contentMode === 'iframe' && contentFrame && contentEl) {
        contentEl.innerHTML = '';
        fireInput(contentEl);
        const fr = contentFrame.getBoundingClientRect();
        contentPoint = {
          x: Math.round(fr.left + Math.min(80, Math.max(32, fr.width / 4))),
          y: Math.round(fr.top + Math.min(80, Math.max(32, fr.height / 5))),
          w: Math.round(fr.width),
          h: Math.round(fr.height),
          mode: 'iframe',
        };
        contentOk = true;
      } else if (contentEl) {
        clearTextEl(contentEl);
        const cr = contentEl.getBoundingClientRect();
        contentPoint = {
          x: Math.round(cr.left + Math.min(80, Math.max(32, cr.width / 4))),
          y: Math.round(cr.top + Math.min(80, Math.max(32, cr.height / 5))),
          w: Math.round(cr.width),
          h: Math.round(cr.height),
          mode: 'dom',
        };
        contentOk = true;
      }
      return {
        ok: !!titleOk && !!contentOk,
        title: describe(titleEl),
        author: describe(authorEl),
        authorCleared: !!authorOk,
        content: contentPoint,
        debug: {
          url: location.href,
          titleFound: !!titleEl,
          authorFound: !!authorEl,
          contentMode,
          iframeCount: document.querySelectorAll('iframe').length,
          editableCount: document.querySelectorAll('[contenteditable="true"], textarea').length,
          scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0),
        },
      };
    })()
    """
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=30)
    value = result.get("result", {}).get("result", {}).get("value")
    if not value or not value.get("ok"):
        raise RuntimeError("未能定位微信公众号标题或正文输入区: " + json.dumps(value, ensure_ascii=False))
    return value


def verify_weixin_article(page):
    """读取微信公众号编辑器当前标题、作者和正文长度，用于写入后校验。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const valueOf = el => String((el && (/^(INPUT|TEXTAREA)$/.test(el.tagName) ? el.value : (el.innerText || el.textContent))) || '');
      const titleEl = Array.from(document.querySelectorAll('input[name="title"], textarea[name="title"], #title, .js_title, input[placeholder*="标题"], textarea[placeholder*="标题"], [aria-label*="标题"], [data-placeholder*="标题"]')).find(visible)
        || Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).find(el => {
          if (!visible(el)) return false;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          return /标题|title/i.test(desc) || (r.top < 260 && r.height < 120 && r.width > 220);
        });
      const authorEl = Array.from(document.querySelectorAll('input[name="author"], textarea[name="author"], #author, .js_author, input[placeholder*="作者"], textarea[placeholder*="作者"], [aria-label*="作者"], [data-placeholder*="作者"]')).find(visible)
        || Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).find(el => {
          if (!visible(el) || el === titleEl) return false;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          if (/作者|author/i.test(desc)) return true;
          if (!titleEl) return false;
          const tr = titleEl.getBoundingClientRect();
          return r.top > tr.top && r.top < tr.top + 180 && r.height <= 90 && r.width > 120 && !/标题|正文|内容|content|editor/i.test(desc);
        });
      let contentText = '';
      for (const frame of Array.from(document.querySelectorAll('iframe'))) {
        try {
          const body = frame.contentDocument && frame.contentDocument.body;
          const r = frame.getBoundingClientRect();
          const desc = [frame.id, frame.name, frame.src, frame.className].join(' ');
          if (body && (r.width > 300 || /ueditor|editor|appmsg|rich|content/i.test(desc))) {
            contentText = String(body.innerText || body.textContent || '').trim();
            if (contentText) break;
          }
        } catch (_) {}
      }
      if (!contentText) {
        const editors = Array.from(document.querySelectorAll('[contenteditable="true"], textarea')).filter(el => {
          if (!visible(el) || el === titleEl || el === authorEl) return false;
          if (el.id === 'js_description' || el.getAttribute('name') === 'digest' || /js_desc/.test(String(el.className || ''))) return false;
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          return !/摘要|digest|description|js_desc/i.test(desc);
        }).sort((a,b) => {
          const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
          const aScore = /ProseMirror/.test(String(a.className || '')) ? 100000000 : 0;
          const bScore = /ProseMirror/.test(String(b.className || '')) ? 100000000 : 0;
          if (aScore !== bScore) return bScore - aScore;
          return (br.width * br.height) - (ar.width * ar.height);
        });
        if (editors[0]) contentText = valueOf(editors[0]).trim();
      }
      return {
        title: valueOf(titleEl).trim(),
        author: valueOf(authorEl).trim(),
        authorFound: !!authorEl,
        titleLength: valueOf(titleEl).trim().length,
        contentLength: contentText.length,
        contentSample: contentText.slice(0, 80),
        url: location.href,
      };
    })()
    """
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=30)
    return result.get("result", {}).get("result", {}).get("value") or {}


def set_weixin_article_via_dom(page, article):
    """
    真人输入失败时的兜底：直接通过 DOM 写入标题和正文；作者仍优先保留已下拉选择结果。

    参数:
        page: Chrome DevTools 页面元信息。
        article: dict，包含 title/content。

    返回值:
        dict，DOM 写入结果。

    异常:
        RuntimeError: 兜底写入失败时抛出。
    """
    expression = """
    (() => {
      const title = __TITLE__;
      const author = __AUTHOR__;
      const content = __CONTENT__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const escapeHtml = value => String(value || '').replace(/[&<>]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[ch]));
      const markdownToHtml = value => String(value || '').split(/\\n{2,}/).map(block => {
        const raw = block.trim();
        if (!raw) return '';
        const heading = raw.match(/^#{1,3}\\s+(.+)$/);
        if (heading) return '<h2>' + escapeHtml(heading[1]) + '</h2>';
        return '<p>' + escapeHtml(raw).replace(/\\n/g, '<br>') + '</p>';
      }).filter(Boolean).join('');
      const fireInput = el => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:null})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const writeText = (el, value) => {
        if (!el) return false;
        el.focus();
        if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, value); else el.value = value;
        } else if (el.isContentEditable) {
          el.innerText = value;
        } else {
          el.textContent = value;
        }
        fireInput(el);
        return true;
      };
      const writeHtml = (el, html) => {
        if (!el) return false;
        el.focus();
        el.innerHTML = html;
        fireInput(el);
        return true;
      };
      const titleEl = Array.from(document.querySelectorAll('input[name="title"], textarea[name="title"], #title, .js_title, input[placeholder*="标题"], textarea[placeholder*="标题"], [aria-label*="标题"], [data-placeholder*="标题"]')).find(visible)
        || Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).find(el => {
          if (!visible(el)) return false;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          return /标题|title/i.test(desc) || (r.top < 260 && r.height < 120 && r.width > 220);
        });
      const authorEl = Array.from(document.querySelectorAll('input[name="author"], textarea[name="author"], #author, .js_author, input[placeholder*="作者"], textarea[placeholder*="作者"], [aria-label*="作者"], [data-placeholder*="作者"]')).find(visible)
        || Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).find(el => {
          if (!visible(el) || el === titleEl) return false;
          const r = el.getBoundingClientRect();
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          if (/作者|author/i.test(desc)) return true;
          if (!titleEl) return false;
          const tr = titleEl.getBoundingClientRect();
          return r.top > tr.top && r.top < tr.top + 180 && r.height <= 90 && r.width > 120 && !/标题|正文|内容|content|editor/i.test(desc);
        });
      let contentOk = false;
      const html = markdownToHtml(content);
      for (const frame of Array.from(document.querySelectorAll('iframe'))) {
        try {
          const body = frame.contentDocument && frame.contentDocument.body;
          const r = frame.getBoundingClientRect();
          const desc = [frame.id, frame.name, frame.src, frame.className].join(' ');
          if (body && (r.width > 300 || /ueditor|editor|appmsg|rich|content/i.test(desc))) {
            contentOk = writeHtml(body, html);
            if (contentOk) break;
          }
        } catch (_) {}
      }
      if (!contentOk) {
        const editor = Array.from(document.querySelectorAll('[contenteditable="true"], textarea')).filter(el => {
          if (!visible(el) || el === titleEl || el === authorEl) return false;
          if (el.id === 'js_description' || el.getAttribute('name') === 'digest' || /js_desc/.test(String(el.className || ''))) return false;
          const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
          return !/摘要|digest|description|js_desc/i.test(desc);
        }).sort((a,b) => {
          const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
          const aScore = /ProseMirror/.test(String(a.className || '')) ? 100000000 : 0;
          const bScore = /ProseMirror/.test(String(b.className || '')) ? 100000000 : 0;
          if (aScore !== bScore) return bScore - aScore;
          return (br.width * br.height) - (ar.width * ar.height);
        })[0];
        contentOk = editor && (editor.isContentEditable ? writeHtml(editor, html) : writeText(editor, content));
      }
      const titleOk = writeText(titleEl, title);
      const authorValue = String((authorEl && (authorEl.value || authorEl.innerText || authorEl.textContent)) || '').trim();
      return {titleOk, authorOk: !!authorValue || !authorEl, authorFound: !!authorEl, authorValue, contentOk};
    })()
    """.replace("__TITLE__", json.dumps(article["title"], ensure_ascii=False)).replace("__AUTHOR__", json.dumps(article.get("author") or DEFAULT_WEIXIN_AUTHOR, ensure_ascii=False)).replace("__CONTENT__", json.dumps(article["content"], ensure_ascii=False))
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=30)
    value = result.get("result", {}).get("result", {}).get("value") or {}
    if not value.get("titleOk") or not value.get("contentOk"):
        raise RuntimeError("微信公众号 DOM 兜底写入失败: " + json.dumps(value, ensure_ascii=False))
    return value


def build_weixin_image_prompt(article):
    """
    为微信公众号 AI 配图生成安全、非政治化的图片主题描述。

    参数:
        article: dict，包含 title/content。

    返回值:
        str，适合粘贴到公众号 AI 配图输入框的中文提示词。
    """
    title = re.sub(r"\s+", " ", str(article.get("title") or "")).strip()
    if len(title) > 42:
        title = title[:42]
    prompt = (
        "一张适合微信公众号文章的中性配图，主题围绕“%s”。"
        "画面为现代城市阅读与信息整理场景，干净、稳重、明亮，有轻微科技感，"
        "无真实人物肖像、无公众人物、无旗帜、无地图、无武器装备、无文字。"
    ) % (title or "日常生活观察")
    assert_not_political_content({"title": title, "image_prompt": prompt}, "微信公众号 AI 配图")
    return prompt


def build_weixin_summary(article, max_len=110):
    """生成公众号摘要，避免把整篇正文写进摘要框。"""
    raw_summary = re.sub(r"\s+", " ", str(article.get("summary") or "")).strip()
    content = re.sub(r"\s+", " ", str(article.get("content") or "")).strip()
    metadata_like = (
        not raw_summary
        or raw_summary.startswith("热点点评 -")
        or raw_summary.startswith("热点点评-")
        or len(raw_summary) > max_len + 60
        or (content and raw_summary in content and len(raw_summary) > max_len)
    )
    summary = content if metadata_like else raw_summary
    summary = re.sub(r"^#+\s*", "", summary).strip()
    if not summary:
        summary = re.sub(r"\s+", " ", str(article.get("title") or "")).strip()
    if len(summary) > max_len:
        summary = summary[:max_len].rstrip("，。；、,. ")
    assert_not_political_content({"title": article.get("title") or "", "summary": summary}, "微信公众号摘要")
    return summary


def _weixin_eval(page, expression, timeout=30):
    """执行微信公众号页面 JS，并取出 Runtime.evaluate 的 value。"""
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=timeout)
    return result.get("result", {}).get("result", {}).get("value")


def locate_weixin_author_field(page):
    """定位微信公众号作者输入框。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const nodes = Array.from(document.querySelectorAll('#author, .js_author, input[name="author"], textarea[name="author"], input[placeholder*="作者"], textarea[placeholder*="作者"], [aria-label*="作者"], [data-placeholder*="作者"]'));
      let el = nodes.find(visible);
      if (!el) {
        el = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).map(item => {
          if (!visible(item)) return null;
          const r = item.getBoundingClientRect();
          const desc = [item.id, item.className, item.name, item.getAttribute('placeholder') || '', item.getAttribute('aria-label') || '', item.getAttribute('data-placeholder') || ''].join(' ');
          let score = 0;
          if (/作者|author/i.test(desc)) score += 140;
          if (r.top > 120 && r.top < 340 && r.height <= 90 && r.width > 120) score += 20;
          if (/标题|正文|摘要|内容|digest|description|content|title/i.test(desc)) score -= 120;
          return {el:item, score};
        }).filter(Boolean).sort((a,b) => b.score - a.score)[0]?.el;
      }
      if (!el) return null;
      try { el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r = el.getBoundingClientRect();
      return {
        x: r.left + Math.min(80, Math.max(28, r.width / 4)),
        y: r.top + Math.min(28, Math.max(14, r.height / 2)),
        top: Math.round(r.top),
        left: Math.round(r.left),
        w: Math.round(r.width),
        h: Math.round(r.height),
        value: String(el.value || el.innerText || el.textContent || '').trim(),
        id: el.id || '',
        cls: String(el.className || '').slice(0, 100),
      };
    })()
    """
    value = _weixin_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到微信公众号作者输入框")
    return value


def select_weixin_author_dropdown(page, author, risk_level="balanced"):
    """点击作者输入框，并从下拉框中选择指定作者。"""
    target_author = (author or DEFAULT_WEIXIN_AUTHOR).strip() or DEFAULT_WEIXIN_AUTHOR
    field = locate_weixin_author_field(page)
    click_result = human_chrome_click(page, field["x"], field["y"], risk_level)
    field.update({"click": click_result})
    human_pause(risk_level, "hover_pause")
    option_expr = """
    (() => {
      const target = __AUTHOR__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('.weui-desktop-dropdown-menu li, .weui-desktop-dropdown-menu a, .weui-desktop-dropdown-menu div, li, a, div, span, [role="option"], [role="menuitem"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!t || t.length > 32) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        const inDropdown = !!el.closest('.weui-desktop-dropdown-menu, [role="listbox"], [role="menu"], .dropdown, .popover');
        let score = 0;
        if (t === target) score += 220;
        else if (t.indexOf(target) !== -1) score += 120;
        if (inDropdown) score += 90;
        if (/js_item|dropdown|list-ele|option|menu/i.test(cls)) score += 35;
        if (r.width >= 60 && r.height >= 24) score += 15;
        if (/标题|摘要|正文|保存|发布|预览/.test(t)) score -= 160;
        return {text:t, score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), cls:cls.slice(0,80)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      return hits.find(v => v.score >= 180) || null;
    })()
    """.replace("__AUTHOR__", json.dumps(target_author, ensure_ascii=False))
    option = None
    for _ in range(16):
        option = _weixin_eval(page, option_expr, timeout=20)
        if option:
            break
        time.sleep(0.25)
    if not option:
        raise RuntimeError("作者下拉框中未找到选项: " + target_author)
    click_option = human_chrome_click(page, option["x"], option["y"], risk_level)
    option.update(click_option)
    human_pause(risk_level, "step_pause")
    verify = locate_weixin_author_field(page)
    return {"ok": True, "author": target_author, "field": field, "option": option, "verify": verify}


def locate_and_clear_weixin_summary(page):
    """定位并清空公众号摘要框。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const fireInput = el => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'deleteContentBackward', data:null})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const el = document.querySelector('textarea#js_description[name="digest"]') ||
        document.querySelector('#js_description') ||
        document.querySelector('textarea[name="digest"]') ||
        document.querySelector('textarea.js_desc');
      if (!el || !visible(el)) {
        const anchor = document.querySelector('#article_setting_area, #js_cover_description_area, #js_cover_area');
        if (anchor) {
          try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
        }
      }
      const target = document.querySelector('textarea#js_description[name="digest"]') ||
        document.querySelector('#js_description') ||
        document.querySelector('textarea[name="digest"]') ||
        document.querySelector('textarea.js_desc');
      if (!target) return null;
      try { target.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      target.focus();
      const proto = Object.getPrototypeOf(target);
      const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
      if (setter) setter.call(target, ''); else target.value = '';
      fireInput(target);
      const r = target.getBoundingClientRect();
      return {
        x: r.left + Math.min(90, Math.max(30, r.width / 4)),
        y: r.top + Math.min(32, Math.max(16, r.height / 2)),
        top: Math.round(r.top),
        left: Math.round(r.left),
        w: Math.round(r.width),
        h: Math.round(r.height),
        placeholder: target.getAttribute('placeholder') || '',
      };
    })()
    """
    value = _weixin_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到微信公众号摘要输入框")
    return value


def fill_weixin_summary_field(page, article, risk_level="balanced"):
    """按正文下滑后的顺序填写公众号摘要，但只写短摘要。"""
    summary = build_weixin_summary(article)
    box = locate_and_clear_weixin_summary(page)
    human_chrome_click(page, box["x"], box["y"], risk_level)
    human_insert_text(page, summary, risk_level)
    human_pause(risk_level, "step_pause")
    return {"ok": True, "summary": summary, "box": box}


def human_chrome_click_from(page, start_x, start_y, x, y, risk_level="balanced"):
    """
    从当前悬停区域平滑移动到目标并点击，适合 hover 菜单，避免随机起点导致菜单收起。
    """
    waited = wait_for_post_rate_limit()
    profile = get_risk_profile(risk_level)
    steps = random.randint(profile["mouse_steps"][0], profile["mouse_steps"][1])
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception:
        pass
    for i in range(steps):
        t = float(i + 1) / float(steps)
        ease = t * t * (3 - 2 * t)
        cx = start_x + (x - start_x) * ease + random.uniform(-2, 2) * (1 - t)
        cy = start_y + (y - start_y) * ease + random.uniform(-1.5, 1.5) * (1 - t)
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mouseMoved",
            "x": cx,
            "y": cy,
            "button": "none",
        }, timeout=10)
        time.sleep(random.uniform(0.025, 0.065))
    human_pause(risk_level, "hover_pause")
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mousePressed",
        "x": x,
        "y": y,
        "button": "left",
        "buttons": 1,
        "clickCount": 1,
    }, timeout=10)
    time.sleep(random.uniform(0.07, 0.15))
    send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
        "type": "mouseReleased",
        "x": x,
        "y": y,
        "button": "left",
        "buttons": 0,
        "clickCount": 1,
    }, timeout=10)
    return {"x": x, "y": y, "steps": steps, "waited_seconds": waited, "qps_limit": POST_QPS_LIMIT}


WEIXIN_COVER_AREA_EXPR = r"""
(() => {
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  // 没设封面时是「拖拽或选择封面」按钮；已设封面时是缩略图预览，两种形态都在 #js_cover_area 里
  const el = document.querySelector('#js_cover_area .js_cover_btn_area')
    || document.querySelector('#js_cover_area .js_cover_preview_new')
    || document.querySelector('#js_cover_area')
    || Array.from(document.querySelectorAll('div,span,a,button')).find(item =>
        visible(item) && /拖拽或选择封面/.test(item.innerText || item.textContent || ''));
  if (!el) return null;
  try { el.scrollIntoView({block: 'center', inline: 'center'}); } catch (e) {}
  const r = el.getBoundingClientRect();
  return {text: String(el.innerText || el.textContent || '').trim().slice(0, 40),
          x: r.left + r.width / 2, y: r.top + r.height / 2,
          top: Math.round(r.top), left: Math.round(r.left),
          w: Math.round(r.width), h: Math.round(r.height)};
})()
"""


def _weixin_cover_option_expr(pattern):
    """生成「在封面 hover 菜单里找某个来源」的 JS。

    参数:
        pattern: JS 正则字面量字符串，例如 r"/从图片库选择/"。
    """
    return r"""
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const want = __PATTERN__;
      const nodes = Array.from(document.querySelectorAll(
        '.js_aiImage, .js_chooseCoverWrap a, .js_chooseCoverWrap li, .js_chooseCoverWrap div,' +
        '.js_cover_opr a, .js_cover_opr li, a, li, div, span, button'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = String(el.innerText || el.textContent || el.value || el.title ||
          el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
        if (!want.test(t)) return null;
        if (t.length > 14) return null;
        const r = el.getBoundingClientRect();
        if (r.width > 260 || r.height > 60) return null;
        const cls = String(el.className || '');
        let score = 0;
        if (/js_aiImage/.test(cls)) score += 140;
        if (el.tagName === 'A' || el.tagName === 'LI') score += 40;
        if (el.closest('.js_chooseCoverWrap, .js_cover_opr, .pop-opr__group-select-cover, .cover-hover-link-group')) score += 80;
        return {text: t, score, x: r.left + r.width / 2, y: r.top + r.height / 2,
                top: Math.round(r.top), left: Math.round(r.left),
                w: Math.round(r.width), h: Math.round(r.height), cls: cls.slice(0, 80)};
      }).filter(Boolean).sort((a, b) => b.score - a.score || b.top - a.top);
      return hits[0] || null;
    })()
    """.replace("__PATTERN__", pattern)


def open_weixin_cover_source(page, pattern, label, risk_level="balanced", tries=12):
    """悬停封面区，点开菜单里指定的封面来源。

    说明:
        封面菜单是 hover 才展开的（不是点击），而且必须用 human_chrome_click_from 从封面区
        滑到菜单项——鼠标一旦跳出封面区，菜单会立刻收起。
        实测这个菜单在「已设封面」时挂在 div.js_chooseCoverWrap 下，选项是
        换一张 / 从正文选择 / 从图片库选择 / 微信扫码上传 / AI 配图；
        「未设封面」时挂在 .js_cover_opr 下，所以两个容器都要认。

    参数:
        page: 页面句柄。
        pattern: JS 正则字面量，用来匹配来源文案。
        label: 人类可读的来源名，仅用于报错信息。
        risk_level: 风控等级。
        tries: 菜单轮询次数。

    返回值:
        dict，含 cover（封面区）、hover、option（命中的菜单项）。

    异常:
        RuntimeError: 找不到封面区或该来源时抛出。
    """
    cover = _weixin_eval(page, WEIXIN_COVER_AREA_EXPR, timeout=20)
    if not cover:
        raise RuntimeError("未找到微信公众号封面区域（#js_cover_area）")
    hover = human_chrome_hover(page, cover["x"], cover["y"], risk_level)
    human_pause(risk_level, "hover_pause")
    expr = _weixin_cover_option_expr(pattern)
    option = None
    for _ in range(tries):
        option = _weixin_eval(page, expr, timeout=20)
        if option:
            break
        time.sleep(0.25)
    if not option:
        raise RuntimeError("封面菜单中未找到「%s」" % label)
    click = human_chrome_click_from(page, cover["x"], cover["y"], option["x"], option["y"], risk_level)
    option.update(click)
    human_pause(risk_level, "step_pause")
    return {"ok": True, "cover": cover, "hover": hover, "option": option}


def open_weixin_cover_ai_image(page, risk_level="balanced"):
    """悬停封面区，点菜单里的「AI 配图」。"""
    result = open_weixin_cover_source(page, r"/AI\s*配图/", "AI 配图", risk_level=risk_level)
    return {"ok": True, "cover": result["cover"], "hover": result["hover"], "ai_menu": result["option"]}


WEIXIN_COVER_PICKER_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\s+/g, ' ');
  const vis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 20 && r.height > 20 && s.display !== 'none' &&
      s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.05;
  };
  const dialogs = Array.from(document.querySelectorAll(
    '.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"]')).filter(vis)
    .filter(d => d.getBoundingClientRect().width > 300);
  if (!dialogs.length) return null;
  // 取面积最大的那个当选图弹窗
  dialogs.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    return rb.width * rb.height - ra.width * ra.height;
  });
  const dlg = dialogs[0];
  // 缩略图有两种画法：<img src>，以及 div 上挂 background-image。
  // 公众号图片库用的是后者，只查 img 会得到 0 张，然后误判成「没有可用图片」。
  const seen = new Set();
  const imgs = [];
  const push = (el, src) => {
    const r = el.getBoundingClientRect();
    if (r.width < 50 || r.height < 50) return;
    const key = Math.round(r.left) + ',' + Math.round(r.top);
    if (seen.has(key)) return;
    seen.add(key);
    imgs.push({src: String(src || '').slice(0, 90), w: Math.round(r.width), h: Math.round(r.height),
               x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top)});
  };
  for (const i of Array.from(dlg.querySelectorAll('img')).filter(vis)) {
    push(i, i.getAttribute('src') || '');
  }
  for (const el of Array.from(dlg.querySelectorAll('div,span,a,li')).filter(vis)) {
    const bg = getComputedStyle(el).backgroundImage;
    if (!bg || bg === 'none' || !/url\(/.test(bg)) continue;
    push(el, bg.slice(0, 90));
  }
  imgs.sort((a, b) => a.top - b.top || a.x - b.x);
  // 图片库弹窗有多个标签页：最近使用 (349) / 我的图片 (69) / 未分组 (0) / 手机图片 (14) / AI 配图 (55)。
  // 默认可能停在「未分组 (0)」这种空页上 —— 那时 imgCount=0，看着像「没有可用图片」，
  // 其实换个标签页就有。把标签页连计数一起报出去，交给调用方决定要不要切。
  const tabs = [];
  const tabSeen = new Set();
  for (const el of Array.from(dlg.querySelectorAll('div,span,a,li,button')).filter(vis)) {
    const m = /^(.{1,12}?)\s*[（(](\d+)[）)]$/.exec(txt(el));
    if (!m) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 16 || r.height < 12 || r.width > 280) continue;
    if (tabSeen.has(m[1])) continue;
    tabSeen.add(m[1]);
    tabs.push({text: m[1], count: parseInt(m[2], 10), top: Math.round(r.top),
               x: r.left + r.width / 2, y: r.top + r.height / 2});
  }
  tabs.sort((a, b) => a.top - b.top);
  const buttons = Array.from(dlg.querySelectorAll(
    '.weui-desktop-dialog__ft button, .weui-desktop-dialog__ft [role="button"], button, [role="button"]'))
    .filter(vis).map(b => {
      const r = b.getBoundingClientRect();
      return {text: txt(b).slice(0, 14), cls: String(b.className || '').slice(0, 60),
              x: r.left + r.width / 2, y: r.top + r.height / 2};
    });
  return {cls: String(dlg.className || '').slice(0, 70), head: txt(dlg).slice(0, 100),
          imgCount: imgs.length, imgs: imgs.slice(0, 6), buttons: buttons.slice(0, 10),
          tabs: tabs.slice(0, 10)};
})()
"""


WEIXIN_DIALOG_CANCEL_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\s+/g, ' ');
  const vis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 20 && r.height > 20 && s.display !== 'none' &&
      s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.05;
  };
  const dlg = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, [role="dialog"]'))
    .filter(vis).filter(d => d.getBoundingClientRect().width > 200)[0];
  if (!dlg) return null;
  const head = txt(dlg).slice(0, 80);
  // 优先点「取消」，没有就点右上角关闭 X
  let btn = Array.from(dlg.querySelectorAll('button,a,[role="button"],span,div')).filter(vis)
    .find(b => /^(取消|关闭)$/.test(txt(b)));
  if (!btn) {
    btn = Array.from(dlg.querySelectorAll(
      '.weui-desktop-dialog__close-btn, .icon_dialog_close, [class*="close-btn"], [class*="dialog__close"]'))
      .filter(vis)[0];
  }
  if (!btn) return {head, noCancel: true};
  const r = btn.getBoundingClientRect();
  return {head, text: txt(btn).slice(0, 10), cls: String(btn.className || '').slice(0, 50),
          x: r.left + r.width / 2, y: r.top + r.height / 2};
})()
"""


def cancel_weixin_dialog(page, risk_level="balanced", passes=3):
    """关掉当前打开的业务弹窗（点「取消」或右上角 X）。

    说明:
        dismiss_weixin_popups 只清「我知道了」这类引导弹窗，业务弹窗按设计不碰。
        但换封面来源时必须能把上一条来源弹出的「选择图片」窗关掉——它不关，后面
        所有 hover / 点击都会被它吃掉，报错还会伪装成「封面菜单中未找到 AI 配图」。

    返回值:
        dict，含 closed（关了几个）、hits（关掉的弹窗标题和按钮）。
    """
    hits = []
    for _ in range(max(1, passes)):
        found = _weixin_eval(page, WEIXIN_DIALOG_CANCEL_EXPR, timeout=15)
        if not found or found.get("noCancel"):
            break
        human_chrome_click(page, found["x"], found["y"], risk_level)
        hits.append({k: found.get(k) for k in ("head", "text", "cls")})
        human_pause(risk_level, "hover_pause")
    if hits:
        app_log("info", "weixin.dialog_cancelled", hits=hits)
    return {"closed": len(hits), "hits": hits}


WEIXIN_COVER_TAB_PREFER = ("最近使用", "我的图片", "手机图片", "AI配图", "AI 配图")


def _weixin_pick_nonempty_tab(state, already=None):
    """从选图弹窗的标签页里挑一个「有图」且还没试过的，返回它的坐标。

    背景（2026-09-25）: 图片库弹窗默认可能停在「未分组 (0)」这种空分组上，此时弹窗里
    一张缩略图都没有，代码直接判「选图弹窗里没有可用图片」—— 其实「最近使用 (349)」
    「我的图片 (69)」里全是图，换个标签页就好。这就是那次「三条封面来源全失败」的一环。

    参数:
        state: WEIXIN_COVER_PICKER_EXPR 的返回值（含 tabs）。
        already: 已经切过的标签页文案，避免来回点同一个。

    返回值:
        dict(text/count/x/y)，或 None（没有可切的非空标签页）。
    """
    tried = {str(x) for x in (already or [])}
    candidates = []
    for tab in (state.get("tabs") or []):
        if not isinstance(tab, dict):
            continue
        if int(tab.get("count") or 0) <= 0:
            continue
        if str(tab.get("text") or "") in tried:
            continue
        candidates.append(tab)
    if not candidates:
        return None
    for name in WEIXIN_COVER_TAB_PREFER:
        for tab in candidates:
            if str(tab.get("text") or "") == name:
                return tab
    return candidates[0]


def pick_weixin_cover_from_picker(page, risk_level="balanced", timeout=25):
    """在封面选图弹窗里挑第一张图并确认。

    说明:
        「从图片库选择」「从正文选择」点开后弹出的选图窗，代码里以前从没定位过。
        这里按通用套路走：取面积最大的 weui 弹窗 → 里面 >=50px 的图按位置排序取第一张 →
        点它 → 点底部主按钮（下一步/确定/确认/完成）。之后的「编辑封面」裁剪确认框由
        已有的 confirm_weixin_cover_edit 接手。

    参数:
        page: 页面句柄。
        risk_level: 风控等级。
        timeout: 等弹窗和图片出现的秒数。

    返回值:
        dict，含 picked（点了哪张）、confirm（点了哪个按钮）、state。

    异常:
        RuntimeError: 弹窗没出现、没有可选图片、或找不到确认按钮时抛出。
    """
    state = None
    switched = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = _weixin_eval(page, WEIXIN_COVER_PICKER_EXPR, timeout=20)
        if state:
            head = str(state.get("head") or "")
            # 「正文里根本没有图」这一句是平台对**这条来源**的终结判定，立刻失败别干等 25 秒。
            # 注意只认这一句：图片库弹窗停在空分组时也会显示「暂无图片」，那种情况是能靠换
            # 标签页救回来的，不能在这里当死。
            if re.search(r"无可用做封面的图片|请在正文中插入", head) and not state.get("imgCount"):
                raise RuntimeError("这条来源没有可选图片: " + head[:80])
            if state.get("imgCount"):
                break
            # 弹窗出来了但一张图都没有：多半停在「未分组 (0)」这种空标签页上。
            # 换到有图的标签页再读一次（每个标签页最多试一次，别在空页上死等）。
            target = _weixin_pick_nonempty_tab(state, switched)
            if target:
                switched.append(str(target.get("text") or ""))
                app_log("info", "weixin.cover_picker_tab_switch", to=target.get("text"),
                        count=target.get("count"),
                        tabs=[{k: t.get(k) for k in ("text", "count")} for t in (state.get("tabs") or [])])
                human_chrome_click(page, target["x"], target["y"], risk_level)
                human_pause(risk_level, "hover_pause")
        time.sleep(0.6)
    if not state:
        raise RuntimeError("点了封面来源后没有出现选图弹窗")
    if not state.get("imgCount"):
        raise RuntimeError("选图弹窗里没有可用图片: " + json.dumps(state, ensure_ascii=False)[:300])
    first = state["imgs"][0]
    human_chrome_click(page, first["x"], first["y"], risk_level)
    human_pause(risk_level, "step_pause")
    # 点完图之后底部按钮是异步换的（「下一步」要等选中态生效才出现），只读一次
    # 会在渲染出来之前就报「没找到确认按钮」—— 和 confirm_weixin_cover_edit 是同一个坑，
    # 所以这里也轮询几轮再判死。
    after = state
    confirm = None
    confirm_deadline = time.time() + 8
    while time.time() < confirm_deadline:
        after = _weixin_eval(page, WEIXIN_COVER_PICKER_EXPR, timeout=20) or after
        for btn in (after.get("buttons") or []):
            if re.match(r"^(下一步|确定|确认|完成|使用)$", str(btn.get("text") or "").strip()):
                confirm = btn
                break
        if confirm:
            break
        time.sleep(0.4)
    if not confirm:
        raise RuntimeError("选图弹窗里没找到确认按钮，按钮有: " + json.dumps(
            [b.get("text") for b in (after.get("buttons") or [])], ensure_ascii=False)[:200])
    human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    human_pause(risk_level, "step_pause")
    return {"ok": True, "picked": first, "confirm": confirm, "state": after}


def select_weixin_cover_image(article, risk_level="balanced"):
    """给公众号文章选封面：图片库/正文优先，AI 配图兜底。

    说明:
        顺序是刻意的。AI 配图出来的图质量不稳定（这条是他的原话「ai的图不太行」），
        而且要等最多 180 秒；公众号自己就有现成来源，实测封面 hover 菜单里有
        换一张 / 从正文选择 / 从图片库选择 / 微信扫码上传 / AI 配图。
        所以先「从正文选择」（正文里已插好的配图，风格和文章天然一致），
        再「从图片库选择」（公众号素材库），都不行才退回 AI。
        跟百家号 select_baijiahao_ai_cover_image 的「图库优先、AI 兜底」是同一套思路。

    参数:
        article: dict，含 title/content。
        risk_level: 风控等级。

    返回值:
        dict，含 via（最终用了哪条来源）和各步细节；attempts 记录失败过的来源和原因。

    异常:
        RuntimeError: 三条来源都拿不到封面时抛出。
    """
    page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    dismiss_weixin_popups(page, risk_level=risk_level)
    # 上一次跑挂在半路时，可能留着一个「选择图片」窗没关，它会挡住封面区的 hover
    cancel_weixin_dialog(page, risk_level=risk_level)
    attempts = []
    for pattern, label, via in (
        (r"/从正文选择/", "从正文选择", "body_image"),
        (r"/从图片库选择/", "从图片库选择", "material_library"),
    ):
        try:
            opened = open_weixin_cover_source(page, pattern, label, risk_level=risk_level)
            picked = pick_weixin_cover_from_picker(page, risk_level=risk_level)
            # 给封面预览图加载留余量：弹窗打开后「确认」按钮要等图渲染完才出现
            confirmed = confirm_weixin_cover_edit(page, risk_level=risk_level, timeout=30)
            app_log("info", "weixin.cover_ok", via=via, picked=picked.get("picked"))
            return {"ok": True, "via": via, "opened": opened, "picked": picked,
                    "confirmed": confirmed, "attempts": attempts}
        except Exception as exc:
            attempts.append({"via": via, "label": label, "error": str(exc)[:200]})
            app_log("warn", "weixin.cover_source_failed", via=via, error=str(exc)[:200])
            # 这条来源自己弹出的「选择图片」窗必须关掉再试下一条，
            # 否则它会挡住后面所有 hover，报错还会伪装成「封面菜单中未找到 AI 配图」
            cancel_weixin_dialog(page, risk_level=risk_level)
            # 「编辑封面」弹窗没有取消按钮，上面这步关不掉它，必须单独兜底；
            # 漏掉这步 = 遮罩残留 = 后两条来源必然全灭（2026-10-14 的坑）
            close_weixin_cover_edit_dialog(page, risk_level=risk_level)
            dismiss_weixin_popups(page, risk_level=risk_level)
    app_log("warn", "weixin.cover_fallback_ai", attempts=attempts)
    try:
        ai = select_weixin_cover_ai_image(article, risk_level=risk_level)
    except Exception as exc:
        raise RuntimeError("三条封面来源都失败了。前两条: %s；AI 兜底: %s" % (
            json.dumps(attempts, ensure_ascii=False)[:300], str(exc)[:200]))
    ai.update({"via": "ai", "attempts": attempts})
    return ai


def select_weixin_cover_ai_image(article, risk_level="balanced"):
    """按封面区域路径生成并使用微信公众号 AI 配图（现在只作为兜底，主路见 select_weixin_cover_image）。"""
    prompt = build_weixin_image_prompt(article)
    page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    cover_menu = open_weixin_cover_ai_image(page, risk_level=risk_level)
    prompt_box = locate_and_clear_weixin_ai_image_prompt(page)
    human_chrome_click(page, prompt_box["x"], prompt_box["y"], risk_level)
    human_insert_text(page, prompt, risk_level)
    human_pause(risk_level, "step_pause")
    generate_button = click_weixin_ai_image_generate_button(page, risk_level=risk_level)
    ready = wait_weixin_ai_image_ready(page, timeout=180)
    use_result = hover_and_use_weixin_ai_image(page, risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    return {
        "ok": True,
        "prompt": prompt,
        "cover_menu": cover_menu,
        "prompt_box": prompt_box,
        "generate_button": generate_button,
        "ready": ready,
        "use_result": use_result,
    }



def declare_weixin_original(page=None, risk_level="balanced"):
    """
    点击公众号原创区域，在弹窗中勾选原创声明协议，并点击左下角确定。

    参数:
        page: 可选 Chrome 页面；为空时取当前公众号编辑器页。
        risk_level: 风控等级。

    返回值:
        dict，包含原创入口、协议勾选和确定按钮点击结果。

    异常:
        RuntimeError: 找不到原创入口、协议勾选项或确定按钮时抛出。
    """
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)

    trigger_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const scrollToSettings = () => {
        const anchor = document.querySelector('#article_setting_area, #article_setting_area2, .js_original_type, .js_original_apply');
        if (anchor) {
          try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
        } else {
          try { window.scrollBy(0, 900); } catch (_) {}
        }
      };
      scrollToSettings();
      const nodes = Array.from(document.querySelectorAll('.js_original_apply, .js_edit_ori, .js_original_type, .origined__area-new, .setting-group__content, .setting-group__switch, button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const desc = [t, cls, el.id || '', el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
        let score = 0;
        if (/js_original_apply|js_edit_ori/.test(cls)) score += 240;
        if (/js_original_type|origined__area-new/.test(cls)) score += 180;
        if (/原创/.test(t)) score += 80;
        if (/未声明|声明原创|原创声明/.test(t)) score += 80;
        if (getComputedStyle(el).cursor === 'pointer') score += 30;
        if (r.top > 80 && r.top < window.innerHeight - 40) score += 20;
        if (/赞赏|付费|留言|合集|广告|平台推荐|原文链接|创作来源/.test(t)) score -= 120;
        if (!/原创|original|ori/i.test(desc)) score -= 80;
        return {text:t.slice(0,120), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), cls:cls.slice(0,100)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      const declared = hits.some(v => /已声明|声明成功|原创已声明|文字原创/.test(v.text));
      if (declared) return {alreadyDeclared:true, candidates:hits.slice(0, 5)};
      return hits.find(v => v.score >= 180) || null;
    })()
    """
    trigger = _weixin_eval(page, trigger_expr, timeout=20)
    if not trigger:
        raise RuntimeError("未找到微信公众号原创声明入口")
    if trigger.get("alreadyDeclared"):
        return {"ok": True, "already_declared": True, "trigger": trigger}

    trigger_click = human_chrome_click(page, trigger["x"], trigger["y"], risk_level)
    trigger.update(trigger_click)
    human_pause(risk_level, "step_pause")

    agreement_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const checked = el => {
        if (!el) return false;
        const cls = String(el.className || '');
        const input = el.matches && el.matches('input[type="checkbox"]') ? el : (el.querySelector && el.querySelector('input[type="checkbox"]'));
        return !!(input && input.checked) ||
          !!el.checked ||
          el.getAttribute('aria-checked') === 'true' ||
          /checked|selected|active/.test(cls);
      };
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .filter(el => /原创声明|原创保护|我已阅读并同意|原创声明及相关功能使用协议|声明原创/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      if (!dialog) return null;
      const dr = dialog.getBoundingClientRect();
      const agreementLabel = Array.from(dialog.querySelectorAll('label'))
        .filter(visible)
        .map(el => ({el, text:textOf(el), r:el.getBoundingClientRect()}))
        .filter(v => /我已阅读并同意|原创声明及相关功能使用协议/.test(v.text))
        .sort((a,b) => {
          const aCls = String(a.el.className || '');
          const bCls = String(b.el.className || '');
          const aCheck = /weui-desktop-form__check-label|check-label|checkbox/i.test(aCls) ? 1 : 0;
          const bCheck = /weui-desktop-form__check-label|check-label|checkbox/i.test(bCls) ? 1 : 0;
          return (bCheck - aCheck) || (a.r.top - b.r.top) || (a.r.left - b.r.left);
        })[0] || null;
      if (agreementLabel) {
        const label = agreementLabel.el;
        const input = label.querySelector('input[type="checkbox"]');
        const icon = Array.from(label.querySelectorAll('.weui-desktop-icon-checkbox, .weui-desktop-checkbox, i, [role="checkbox"]'))
          .filter(visible)
          .sort((a,b) => {
            const ar = a.getBoundingClientRect();
            const br = b.getBoundingClientRect();
            return ar.left - br.left || ar.top - br.top;
          })[0] || input || label;
        const r = icon.getBoundingClientRect();
        const lr = label.getBoundingClientRect();
        const alreadyChecked = checked(input || label);
        const x = (r.width >= 8 && r.width <= 40 && r.height >= 8 && r.height <= 40)
          ? r.left + r.width / 2
          : Math.max(dr.left + 24, Math.min(lr.left + 8, lr.right - 8));
        const y = (r.width >= 8 && r.width <= 40 && r.height >= 8 && r.height <= 40)
          ? r.top + r.height / 2
          : lr.top + lr.height / 2;
        return {
          ready:true,
          alreadyChecked,
          x,
          y,
          text:agreementLabel.text.slice(0,120),
          score:520,
          top:Math.round(r.top),
          left:Math.round(r.left),
          w:Math.round(r.width),
          h:Math.round(r.height),
          cls:String(icon.className || label.className || '').slice(0,100),
          mode:'agreement-checkbox-icon'
        };
      }
      const textNodes = Array.from(dialog.querySelectorAll('label,span,div,p,a'))
        .filter(visible)
        .map(el => ({el, text:textOf(el), r:el.getBoundingClientRect()}))
        .filter(v => /我已阅读并同意|原创声明及相关功能使用协议/.test(v.text))
        .sort((a,b) => {
          const aCls = String(a.el.className || '');
          const bCls = String(b.el.className || '');
          const aLabel = /weui-desktop-form__check-label/.test(aCls) ? 1 : 0;
          const bLabel = /weui-desktop-form__check-label/.test(bCls) ? 1 : 0;
          const aExact = /^我已阅读并同意/.test(a.text) ? 1 : 0;
          const bExact = /^我已阅读并同意/.test(b.text) ? 1 : 0;
          return (bLabel - aLabel) || (bExact - aExact) || (a.r.top - b.r.top) || (a.r.width - b.r.width);
        });
      const agreementText = textNodes[0];
      const controls = Array.from(dialog.querySelectorAll('input[type="checkbox"], [role="checkbox"], label, .weui-desktop-checkbox, .weui-desktop-icon-checkbox, i, span, div'))
        .filter(visible)
        .map(el => {
          const r = el.getBoundingClientRect();
          const t = textOf(el);
          const cls = String(el.className || '');
          let score = 0;
          if (/weui-desktop-icon-checkbox/.test(cls)) score += 420;
          if (el.tagName === 'INPUT' && el.getAttribute('type') === 'checkbox') score += 260;
          if (el.getAttribute('role') === 'checkbox') score += 230;
          if (/checkbox|check|icon_checkbox|weui-desktop-checkbox/i.test(cls)) score += 180;
          if (/我已阅读并同意|原创声明及相关功能使用协议/.test(t)) score += 30;
          if (agreementText) {
            const ar = agreementText.r;
            if (Math.abs((r.top + r.height / 2) - (ar.top + ar.height / 2)) < 30) score += 140;
            if (r.left >= ar.left - 8 && r.left < ar.left + 42) score += 170;
            if (r.left <= ar.left + 12) score += 70;
            if (r.left < ar.left && r.left > ar.left - 80) score += 80;
          }
          if (r.width >= 8 && r.width <= 36 && r.height >= 8 && r.height <= 36) score += 90;
          if (/我已阅读并同意|原创声明及相关功能使用协议/.test(t) && r.width > 80) score -= 220;
          if (/链接|公告|getannouncement/.test(t)) score -= 120;
          return {el, text:t.slice(0,120), cls:cls.slice(0,100), score, checked:checked(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
        })
        .filter(v => v.score >= 130)
        .sort((a,b) => b.score - a.score || a.left - b.left);
      const control = controls[0];
      if (control) return {ready:true, alreadyChecked:control.checked, x:control.x, y:control.y, text:control.text, score:control.score, top:control.top, left:control.left, w:control.w, h:control.h, cls:control.cls};
      if (agreementText) {
        return {
          ready:true,
          alreadyChecked:false,
          x:Math.max(dr.left + 24, agreementText.r.left - 18),
          y:agreementText.r.top + agreementText.r.height / 2,
          text:agreementText.text.slice(0,120),
          score:120,
          top:Math.round(agreementText.r.top),
          left:Math.round(agreementText.r.left),
          w:Math.round(agreementText.r.width),
          h:Math.round(agreementText.r.height),
          fallback:true
        };
      }
      return {ready:false, dialogText:textOf(dialog).slice(0,500)};
    })()
    """
    agreement = None
    for _ in range(20):
        agreement = _weixin_eval(page, agreement_expr, timeout=20)
        if agreement and agreement.get("ready"):
            break
        time.sleep(0.4)
    if not agreement or not agreement.get("ready"):
        raise RuntimeError("原创声明弹窗中未找到协议勾选项: " + json.dumps(agreement or {}, ensure_ascii=False)[:500])
    agreement_click = None
    if not agreement.get("alreadyChecked"):
        last_agreement = agreement
        for _ in range(3):
            agreement_click = human_chrome_click(page, last_agreement["x"], last_agreement["y"], risk_level)
            human_pause(risk_level, "hover_pause")
            checked_state = _weixin_eval(page, agreement_expr, timeout=20)
            if checked_state and checked_state.get("ready") and checked_state.get("alreadyChecked"):
                agreement = checked_state
                break
            if checked_state and checked_state.get("ready"):
                last_agreement = checked_state
        else:
            raise RuntimeError("原创声明协议勾选后未生效: " + json.dumps(agreement or {}, ensure_ascii=False)[:500])

    confirm_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('disabled') !== null || el.getAttribute('aria-disabled') === 'true' ||
          s.cursor === 'not-allowed' || s.pointerEvents === 'none' || /disabled/.test(cls);
      };
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .filter(el => /原创声明|原创保护|我已阅读并同意|原创声明及相关功能使用协议|声明原创/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      if (!dialog) return null;
      const dr = dialog.getBoundingClientRect();
      const seen = new Set();
      const hits = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).map(el => {
        if (!visible(el)) return null;
        let clickEl = el;
        for (let cur = el, i = 0; cur && i < 5; cur = cur.parentElement, i++) {
          if (!visible(cur)) continue;
          if (cur.tagName === 'BUTTON' || cur.getAttribute('role') === 'button' || getComputedStyle(cur).cursor === 'pointer') {
            clickEl = cur;
            break;
          }
        }
        if (!visible(clickEl) || seen.has(clickEl)) return null;
        seen.add(clickEl);
        const r = clickEl.getBoundingClientRect();
        const t = textOf(clickEl) || textOf(el);
        let score = 0;
        if (/^确定$|^确认$|^同意并确定$/.test(t)) score += 240;
        if (/取消|关闭|返回|协议|公告/.test(t)) score -= 160;
        if (r.top > dr.top + dr.height * 0.58) score += 80;
        if (r.left < dr.left + dr.width * 0.55) score += 80;
        if (clickEl.tagName === 'BUTTON' || clickEl.getAttribute('role') === 'button') score += 30;
        if (disabled(clickEl)) score -= 260;
        return {text:t, score, disabled:disabled(clickEl), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left);
      return hits.find(v => v.score >= 180 && !v.disabled) || {notReady:true, candidates:hits.slice(0,5)};
    })()
    """
    confirm = None
    for _ in range(20):
        confirm = _weixin_eval(page, confirm_expr, timeout=20)
        if confirm and not confirm.get("notReady"):
            break
        time.sleep(0.4)
    if not confirm or confirm.get("notReady"):
        raise RuntimeError("原创声明弹窗中未找到左下角“确定”按钮: " + json.dumps(confirm or {}, ensure_ascii=False)[:500])
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    human_pause(risk_level, "step_pause")
    close_state = _weixin_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const text = String(document.body && (document.body.innerText || document.body.textContent) || '');
      const hasOriginalDialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .some(el => visible(el) && /原创声明|原创声明及相关功能使用协议|我已阅读并同意/.test(String(el.innerText || el.textContent || '')));
      return {closed: !hasOriginalDialog, hasOriginalDialog, preview: text.slice(-300)};
    })()
    """, timeout=20) or {}
    return {
        "ok": True,
        "trigger": trigger,
        "agreement": agreement,
        "agreement_click": agreement_click,
        "confirm": confirm,
        "close_state": close_state,
    }


def configure_weixin_reward(page=None, risk_level="balanced"):
    """开启公众号赞赏：点击赞赏，打开“赞赏自动回复”右侧开关，再点左下角确定。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    trigger_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const anchor = document.querySelector('.js_reward_open_cell, .js_reward_open, .js_reward_setting_title') ||
        Array.from(document.querySelectorAll('span,div,label')).find(el => /赞赏/.test(textOf(el)));
      if (anchor) {
        try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      }
      const nodes = Array.from(document.querySelectorAll('.js_reward_open_cell, .js_reward_open, .js_reward_setting_title, .setting-group__content-info, .setting-group__switch, div,span,label,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const parentText = textOf(el.parentElement || el);
        let score = 0;
        if (/js_reward_open/.test(cls)) score += 240;
        if (/^赞赏$/.test(t)) score += 220;
        if (/赞赏/.test(parentText) && /不开启|账户|赞赏/.test(parentText)) score += 120;
        if (/setting-group__switch/.test(cls)) score += 80;
        if (r.left > 450 && r.left < 1080 && r.top > 80 && r.top < window.innerHeight - 30) score += 40;
        if (/付费|原创|留言|合集|广告|平台推荐|确定|取消/.test(t) && !/^赞赏$|^不开启$/.test(t)) score -= 140;
        return {text:t.slice(0,120), cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits.filter(v => v.score >= 180).slice(0, 3);
    })()
    """
    candidates = _weixin_eval(page, trigger_expr, timeout=20) or []
    if not candidates:
        raise RuntimeError("未找到微信公众号赞赏设置入口")

    dialog_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('disabled') !== null || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(cls) || s.pointerEvents === 'none';
      };
      const isOn = el => {
        if (!el) return false;
        const cls = String(el.className || '');
        const label = el.closest && el.closest('.weui-desktop-switch, label, [role="switch"]');
        const labelCls = String(label && label.className || '');
        const input = (label && label.querySelector && label.querySelector('input')) || (el.querySelector && el.querySelector('input'));
        return !!(input && input.checked) ||
          !!el.checked ||
          el.getAttribute('aria-checked') === 'true' ||
          (label && label.getAttribute && label.getAttribute('aria-checked') === 'true') ||
          /checked|selected|active|switch_on|weui-desktop-switch_on|weui-desktop-switch_checked/.test(cls + ' ' + labelCls);
      };
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .find(el => /赞赏/.test(textOf(el)) && /赞赏自动回复|赞赏功能使用协议|确定/.test(textOf(el)));
      if (!dialog) return null;
      const autoReplyGroup = Array.from(dialog.querySelectorAll('.with-switch, .weui-desktop-form__control-group, .reward-reply-setting, .reward-reply-switch__wrp, div,label,span'))
        .filter(visible)
        .map(el => ({el, text:textOf(el), r:el.getBoundingClientRect()}))
        .filter(v => /赞赏自动回复|开启后，用户赞赏将会收到自动回复/.test(v.text))
        .sort((a,b) => {
          const aCls = String(a.el.className || '');
          const bCls = String(b.el.className || '');
          const aGroup = /with-switch|control-group/.test(aCls) ? 1 : 0;
          const bGroup = /with-switch|control-group/.test(bCls) ? 1 : 0;
          return (bGroup - aGroup) || ((b.r.width * b.r.height) - (a.r.width * a.r.height));
        })[0] || null;
      const autoRoot = autoReplyGroup ? autoReplyGroup.el : dialog;
      const autoReply = Array.from(autoRoot.querySelectorAll('.weui-desktop-switch__box, .weui-desktop-switch, [role="switch"], label,div,span')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/weui-desktop-switch__box/.test(cls)) score += 320;
        if (/weui-desktop-switch/.test(cls)) score += 280;
        if (el.getAttribute('role') === 'switch') score += 260;
        if (autoReplyGroup) {
          const gr = autoReplyGroup.r;
          if (r.top >= gr.top - 8 && r.top < gr.bottom + 8) score += 160;
          if (r.left > gr.left + 70 && r.left < gr.left + 180) score += 170;
        }
        if (r.width >= 20 && r.width <= 60 && r.height >= 14 && r.height <= 34) score += 90;
        if (/^赞赏自动回复$/.test(t) || /weui-desktop-form__label/.test(cls)) score -= 220;
        if (/开启后，用户赞赏将会收到自动回复/.test(t) && r.width > 80) score -= 120;
        return {text:t.slice(0,120), cls:cls.slice(0,120), score, checked:isOn(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left)[0];
      const confirm = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^确定$|^确认$/.test(t)) score += 260;
        if (el.tagName === 'BUTTON') score += 120;
        if (/primary/.test(cls)) score += 80;
        if (/取消|关闭/.test(t)) score -= 180;
        if (disabled(el)) score -= 500;
        return {text:t, cls:cls.slice(0,100), score, disabled:disabled(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0];
      return {autoReply, confirm, dialogText:textOf(dialog).slice(0,500)};
    })()
    """
    dialog_state = None
    trigger = None
    # 「赞赏」入口有好几个文字节点能命中，最高分的那个不一定是真正可点的那层。
    # 点完等不到弹窗就换下一个候选再点，别一次点不开就整条流程 500。
    for candidate in candidates:
        trigger = dict(candidate)
        trigger.update(human_chrome_click(page, candidate["x"], candidate["y"], risk_level) or {})
        human_pause(risk_level, "step_pause")
        for _ in range(12):
            dialog_state = _weixin_eval(page, dialog_expr, timeout=20)
            if dialog_state and dialog_state.get("confirm"):
                break
            time.sleep(0.4)
        if dialog_state and dialog_state.get("confirm"):
            break
    if not dialog_state or not dialog_state.get("autoReply") or not dialog_state.get("confirm"):
        raise RuntimeError("赞赏弹窗未找到“赞赏自动回复”或“确定”: "
                           + json.dumps({"dialog": dialog_state or {}, "candidates": candidates},
                                        ensure_ascii=False)[:500])
    auto_reply = dialog_state["autoReply"]
    auto_reply_click = None
    if not auto_reply.get("checked"):
        auto_reply_click = human_chrome_click(page, auto_reply["x"], auto_reply["y"], risk_level)
        auto_reply.update(auto_reply_click)
        human_pause(risk_level, "hover_pause")
        refreshed = _weixin_eval(page, dialog_expr, timeout=20) or {}
        refreshed_auto = refreshed.get("autoReply")
        if refreshed_auto and refreshed_auto.get("checked"):
            auto_reply = refreshed_auto
    confirm = dialog_state["confirm"]
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    human_pause(risk_level, "step_pause")
    close_state = _weixin_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const hasDialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .some(el => visible(el) && /赞赏功能使用协议|赞赏自动回复|赞赏类型/.test(textOf(el)));
      return {closed: !hasDialog, preview:textOf(document.body).slice(-300)};
    })()
    """, timeout=20) or {}
    return {"ok": True, "trigger": trigger, "auto_reply": auto_reply, "confirm": confirm, "close_state": close_state}


def configure_weixin_paid_gift(page=None, risk_level="balanced"):
    """开启公众号付费设置里的“赠送”右侧开关，并点击确定。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    trigger_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const bodyText = textOf(document.body);
      if (/已开启赠送/.test(bodyText)) return {alreadyConfigured:true, preview:bodyText.slice(-300)};
      const anchor = document.querySelector('.js_pay_open_cell, .js_pay_open') ||
        Array.from(document.querySelectorAll('span,div,label')).find(el => /^付费$/.test(textOf(el)));
      if (anchor) {
        try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      }
      const nodes = Array.from(document.querySelectorAll('.js_pay_open_cell, .js_pay_open, .js_pay_type_explicit, .setting-group__content-info, .setting-group__switch, div,span,label,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const parentText = textOf(el.parentElement || el);
        let score = 0;
        if (/js_pay_open/.test(cls)) score += 240;
        if (/^付费$/.test(t)) score += 220;
        if (/付费/.test(parentText) && /不开启|单篇付费|微信豆/.test(parentText)) score += 120;
        if (/setting-group__switch/.test(cls)) score += 80;
        if (r.left > 450 && r.left < 1080 && r.top > 80 && r.top < window.innerHeight - 30) score += 40;
        if (/赞赏|原创|留言|合集|广告|平台推荐|确定|取消/.test(t) && !/^付费$|^不开启$/.test(t)) score -= 140;
        return {text:t.slice(0,120), cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits.find(v => v.score >= 180) || null;
    })()
    """
    trigger = _weixin_eval(page, trigger_expr, timeout=20)
    if not trigger:
        raise RuntimeError("未找到微信公众号付费设置入口")
    if trigger.get("alreadyConfigured"):
        return {"ok": True, "already_configured": True, "trigger": trigger}
    trigger_click = human_chrome_click(page, trigger["x"], trigger["y"], risk_level)
    trigger.update(trigger_click)
    human_pause(risk_level, "step_pause")

    dialog_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const isOn = el => {
        const cls = String(el && el.className || '');
        return /checked|selected|active|switch_on|weui-desktop-switch_on/.test(cls) || el.getAttribute('aria-checked') === 'true' || !!el.checked;
      };
      const disabled = el => {
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('disabled') !== null || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(cls) || s.pointerEvents === 'none';
      };
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .find(el => /付费以下设置|付费方式/.test(textOf(el)) && /赠送|确定/.test(textOf(el)));
      if (!dialog) return null;
      const single = Array.from(dialog.querySelectorAll('label,span,div')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^单篇付费$/.test(t)) score += 220;
        if (/weui-desktop-form__check-label/.test(cls)) score += 50;
        return {text:t, cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0] || null;
      const giftGroup = Array.from(dialog.querySelectorAll('.weui-desktop-form__control-group, .pay__reward-switch, div,label,span'))
        .filter(visible)
        .map(el => ({el, text:textOf(el), r:el.getBoundingClientRect()}))
        .filter(v => /赠送/.test(v.text) && /免费阅读|开启后|赠送/.test(v.text))
        .sort((a,b) => (b.r.width * b.r.height) - (a.r.width * a.r.height))[0];
      const giftRoot = giftGroup ? giftGroup.el : dialog;
      const giftSwitch = Array.from(giftRoot.querySelectorAll('.weui-desktop-switch, .weui-desktop-switch__box, [role="switch"], label,div,span')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        let score = 0;
        if (/weui-desktop-switch/.test(cls)) score += 260;
        if (/switch__box/.test(cls)) score += 240;
        if (giftGroup) {
          const gr = giftGroup.r;
          if (r.top >= gr.top - 8 && r.top < gr.bottom + 8) score += 160;
          if (r.left >= gr.left && r.left < gr.left + 80) score += 130;
        }
        if (r.width >= 20 && r.width <= 60 && r.height >= 14 && r.height <= 34) score += 80;
        return {text:textOf(el).slice(0,80), cls:cls.slice(0,120), score, checked:isOn(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0] || null;
      const confirm = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^确定$|^确认$/.test(t)) score += 260;
        if (el.tagName === 'BUTTON') score += 120;
        if (/primary/.test(cls)) score += 80;
        if (/取消|关闭/.test(t)) score -= 180;
        if (disabled(el)) score -= 500;
        return {text:t, cls:cls.slice(0,100), score, disabled:disabled(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0] || null;
      return {single, giftSwitch, confirm, dialogText:textOf(dialog).slice(0,600)};
    })()
    """
    dialog_state = None
    for _ in range(20):
        dialog_state = _weixin_eval(page, dialog_expr, timeout=20)
        if dialog_state and dialog_state.get("giftSwitch") and dialog_state.get("confirm"):
            break
        time.sleep(0.4)
    if not dialog_state or not dialog_state.get("giftSwitch") or not dialog_state.get("confirm"):
        raise RuntimeError("付费弹窗未找到“赠送”右侧开关或“确定”: " + json.dumps(dialog_state or {}, ensure_ascii=False)[:500])
    single_click = None
    single = dialog_state.get("single")
    if single:
        single_click = human_chrome_click(page, single["x"], single["y"], risk_level)
        human_pause(risk_level, "hover_pause")
    gift = dialog_state["giftSwitch"]
    gift_click = None
    if not gift.get("checked"):
        gift_click = human_chrome_click(page, gift["x"], gift["y"], risk_level)
        human_pause(risk_level, "hover_pause")
    confirm = dialog_state["confirm"]
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    human_pause(risk_level, "step_pause")
    close_state = _weixin_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const hasDialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .some(el => visible(el) && /付费以下设置|付费功能服务条款/.test(textOf(el)));
      return {closed: !hasDialog, preview:textOf(document.body).slice(-360)};
    })()
    """, timeout=20) or {}
    return {"ok": True, "trigger": trigger, "single": single, "single_click": single_click, "gift_switch": gift, "gift_click": gift_click, "confirm": confirm, "close_state": close_state}


def configure_weixin_paid_disabled(page=None, risk_level="balanced"):
    """打开公众号付费设置，选择“不开启”并点击确定。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    trigger_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const anchor = document.querySelector('.js_pay_open_cell, .js_pay_open') ||
        Array.from(document.querySelectorAll('span,div,label')).find(el => /^付费$/.test(textOf(el)));
      if (anchor) {
        try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      }
      const nodes = Array.from(document.querySelectorAll('.js_pay_open_cell, .js_pay_open, .js_pay_type_explicit, .setting-group__content-info, .setting-group__switch, div,span,label,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const parentText = textOf(el.parentElement || el);
        let score = 0;
        if (/js_pay_open/.test(cls)) score += 240;
        if (/^付费$/.test(t)) score += 220;
        if (/付费/.test(parentText) && /不开启|单篇付费|微信豆/.test(parentText)) score += 120;
        if (/setting-group__switch/.test(cls)) score += 80;
        if (r.left > 450 && r.left < 1080 && r.top > 80 && r.top < window.innerHeight - 30) score += 40;
        if (/赞赏|原创|留言|合集|广告|平台推荐|确定|取消/.test(t) && !/^付费$|^不开启$/.test(t)) score -= 140;
        return {text:t.slice(0,120), cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits.find(v => v.score >= 180) || null;
    })()
    """
    trigger = _weixin_eval(page, trigger_expr, timeout=20)
    if not trigger:
        raise RuntimeError("未找到微信公众号付费设置入口")
    trigger_click = human_chrome_click(page, trigger["x"], trigger["y"], risk_level)
    trigger.update(trigger_click)
    human_pause(risk_level, "step_pause")

    dialog_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('disabled') !== null || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(cls) || s.pointerEvents === 'none';
      };
      const checked = el => {
        const root = el.closest && (el.closest('label') || el.closest('.weui-desktop-form__check-label') || el.closest('.weui-desktop-form__control-group'));
        const input = (root && root.querySelector && root.querySelector('input[type="radio"],input[type="checkbox"]')) ||
          (el.querySelector && el.querySelector('input[type="radio"],input[type="checkbox"]'));
        const cls = String(el.className || '') + ' ' + String(root && root.className || '');
        return !!(input && input.checked) ||
          !!el.checked ||
          el.getAttribute('aria-checked') === 'true' ||
          (root && root.getAttribute && root.getAttribute('aria-checked') === 'true') ||
          /checked|selected|active|weui-desktop-form__check-label_checked|weui-desktop-radio_checked/.test(cls);
      };
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .find(el => /付费以下设置|付费方式/.test(textOf(el)) && /不开启|单篇付费|确定/.test(textOf(el)));
      if (!dialog) return null;
      const freeOption = Array.from(dialog.querySelectorAll('label,span,div,[role="radio"],[role="button"]')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const parentText = textOf(el.parentElement || el);
        let score = 0;
        if (/^不开启$/.test(t)) score += 260;
        if (/不开启/.test(parentText) && parentText.length < 120) score += 120;
        if (/weui-desktop-form__check-label|radio|check/.test(cls)) score += 60;
        if (/单篇付费|微信豆|赠送|确定|取消|赞赏|原创|留言/.test(t) && !/^不开启$/.test(t)) score -= 180;
        if (r.left > 0 && r.left < window.innerWidth && r.top > 0 && r.top < window.innerHeight) score += 20;
        return {text:t.slice(0,120), cls:cls.slice(0,100), parentText:parentText.slice(0,160), score, checked:checked(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left)[0] || null;
      const confirm = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^确定$|^确认$/.test(t)) score += 260;
        if (el.tagName === 'BUTTON') score += 120;
        if (/primary/.test(cls)) score += 80;
        if (/取消|关闭/.test(t)) score -= 180;
        if (disabled(el)) score -= 500;
        return {text:t, cls:cls.slice(0,100), score, disabled:disabled(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0] || null;
      return {freeOption, confirm, dialogText:textOf(dialog).slice(0,600)};
    })()
    """
    dialog_state = None
    for _ in range(20):
        dialog_state = _weixin_eval(page, dialog_expr, timeout=20)
        if dialog_state and dialog_state.get("freeOption") and dialog_state.get("confirm"):
            break
        time.sleep(0.4)
    if not dialog_state or not dialog_state.get("freeOption") or not dialog_state.get("confirm"):
        raise RuntimeError("付费弹窗未找到“不开启”或“确定”: " + json.dumps(dialog_state or {}, ensure_ascii=False)[:500])
    free_option = dialog_state["freeOption"]
    free_click = None
    if not free_option.get("checked"):
        free_click = human_chrome_click(page, free_option["x"], free_option["y"], risk_level)
        human_pause(risk_level, "hover_pause")
        refreshed = _weixin_eval(page, dialog_expr, timeout=20) or {}
        if refreshed.get("freeOption"):
            free_option = refreshed["freeOption"]
        if refreshed.get("confirm"):
            dialog_state["confirm"] = refreshed["confirm"]
    confirm = dialog_state["confirm"]
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    human_pause(risk_level, "step_pause")
    close_state = _weixin_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const hasDialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .some(el => visible(el) && /付费以下设置|付费方式|付费功能服务条款/.test(textOf(el)));
      const bodyText = textOf(document.body);
      return {closed: !hasDialog, disabled:/付费[^\\n。；]{0,80}不开启/.test(bodyText), preview:bodyText.slice(-360)};
    })()
    """, timeout=20) or {}
    return {
        "ok": bool(close_state.get("closed", True)),
        "paid_mode": "free",
        "trigger": trigger,
        "free_option": free_option,
        "free_click": free_click,
        "confirm": confirm,
        "close_state": close_state,
    }


def set_weixin_paid_preview_first_paragraph(page=None, risk_level="balanced", min_percent=1, max_percent=25):
    """发布前把付费文章试读线放在首段附近；已在 1-25% 则不再扰动。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    locate_expr = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight + 900 && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      try { window.scrollTo(0, 0); } catch (_) {}
      await sleep(280);
      const bodyText = textOf(document.body);
      const m = bodyText.match(/试读\\s*(\\d{1,3})\\s*%/);
      const percent = m ? parseInt(m[1], 10) : null;
      const paid = /单篇付费|微信豆|试读\\s*\\d{1,3}\\s*%/.test(bodyText);
      const editor = document.querySelector('.ProseMirror') ||
        document.querySelector('.editor-v-root') ||
        document.querySelector('.js_editor_area') ||
        document.querySelector('#edui1_iframeholder');
      const roots = editor ? [editor] : [document];
      const nodes = [];
      for (const root of roots) {
        nodes.push(...Array.from(root.querySelectorAll('section,p')));
      }
      if (!nodes.length) {
        nodes.push(...Array.from(document.querySelectorAll('.ProseMirror section,.ProseMirror p,.editor-v-root section,.editor-v-root p,section,p')));
      }
      const paragraphs = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (el.tagName === 'SECTION' || el.tagName === 'P') score += 100;
        if (t.length >= 40) score += 80;
        if (r.left >= 450 && r.left <= 620 && r.width >= 260) score += 80;
        if (r.top >= 250 && r.top <= window.innerHeight - 80) score += 60;
        if (/试读|拖拽|原创|赞赏|付费|留言|合集|发布|预览/.test(t)) score -= 220;
        if (r.height < 20 || r.width < 220) score -= 100;
        return {
          tag: el.tagName,
          cls: cls.slice(0, 100),
          text: t.slice(0, 120),
          textLen: t.length,
          score,
          top: Math.round(r.top),
          bottom: Math.round(r.bottom),
          left: Math.round(r.left),
          right: Math.round(r.right),
          w: Math.round(r.width),
          h: Math.round(r.height),
          x: r.left + r.width / 2,
          y: r.top + r.height / 2
        };
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      const first = paragraphs.find(v => v.score >= 120) || paragraphs[0] || null;
      return {
        paid,
        percent,
        previewText: m ? m[0] : '',
        first,
        paragraphs: paragraphs.slice(0, 6),
        scrollY: window.scrollY,
        bodyTail: bodyText.slice(-500)
      };
    })()
    """
    state = _weixin_eval(page, locate_expr, timeout=30) or {}
    if not state.get("paid"):
        return {"ok": True, "skipped": True, "reason": "not_paid_article", "state": state}
    percent = state.get("percent")
    if isinstance(percent, int) and min_percent <= percent <= max_percent:
        return {"ok": True, "already_set": True, "percent": percent, "state": state}
    first = state.get("first")
    if not first:
        raise RuntimeError("未找到微信公众号正文第一段，无法设置试读线: " + json.dumps(state, ensure_ascii=False)[:500])

    paragraphs = []
    for item in state.get("paragraphs") or []:
        try:
            paragraphs.append({
                "top": float(item.get("top") or 0),
                "bottom": float(item.get("bottom") or item.get("y") or 0),
                "left": float(item.get("left") or 495),
                "h": float(item.get("h") or 80),
                "textLen": int(item.get("textLen") or len(item.get("text") or "")),
                "score": int(item.get("score") or 0),
            })
        except Exception:
            continue
    paragraphs = [p for p in paragraphs if p["score"] >= 120 and p["h"] >= 20]
    paragraphs.sort(key=lambda p: p["top"])
    if not paragraphs:
        paragraphs = [{
            "top": float(first.get("top") or 0),
            "bottom": float(first.get("bottom") or first.get("y") or 420),
            "left": float(first.get("left") or 495),
            "h": float(first.get("h") or 80),
            "textLen": int(first.get("textLen") or len(first.get("text") or "")),
            "score": int(first.get("score") or 0),
        }]
    total_len = sum(max(1, p["textLen"]) for p in paragraphs)
    target_percent = (min_percent + max_percent) / 2
    target_ratio = target_percent / 100.0
    target_points = []
    cumulative = 0
    for idx, para in enumerate(paragraphs):
        length = max(1, para["textLen"])
        start_ratio = cumulative / total_len if total_len else 0
        end_ratio = (cumulative + length) / total_len if total_len else 0
        if start_ratio <= target_ratio <= end_ratio:
            within = (target_ratio - start_ratio) / max(0.01, end_ratio - start_ratio)
            y = para["top"] + max(0.18, min(0.86, within)) * para["h"]
            target_points.append({"paragraph": idx, "reason": "estimated_target", "x_base": para["left"], "y": y})
        if min_percent / 100.0 <= end_ratio <= max_percent / 100.0:
            target_points.append({"paragraph": idx, "reason": "paragraph_end_in_range", "x_base": para["left"], "y": para["bottom"] + 14})
        cumulative += length
    for idx, para in enumerate(paragraphs[:4]):
        target_points.append({"paragraph": idx, "reason": "fallback_mid", "x_base": para["left"], "y": para["top"] + para["h"] * 0.62})
        target_points.append({"paragraph": idx, "reason": "fallback_end", "x_base": para["left"], "y": para["bottom"] + 14})

    hover_points = []
    seen_points = set()
    for point in target_points:
        y = float(point["y"])
        for x in (
            float(point["x_base"]) - 25,
            float(point["x_base"]),
            float(point["x_base"]) + 25,
            float(point["x_base"]) + 60,
        ):
            if 40 <= x <= 1120 and 110 <= y <= 700:
                key = (round(x), round(y))
                if key not in seen_points:
                    seen_points.add(key)
                    hover_points.append((x, y, point["reason"], point["paragraph"]))

    candidate_expr_template = """
    (() => {
      const targetY = __TARGET_Y__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const bodyText = textOf(document.body);
      const percentMatch = bodyText.match(/试读\\s*(\\d{1,3})\\s*%/);
      const candidates = Array.from(document.querySelectorAll('.pay__preview-popup'))
        .filter(visible)
        .map(el => {
          const r = el.getBoundingClientRect();
          const cls = String(el.className || '');
          const t = textOf(el);
          let score = 0;
          if (/试读至此/.test(t)) score += 220;
          if (!/active/.test(cls)) score += 80;
          score -= Math.abs((r.top + r.height / 2) - targetY) * 0.6;
          return {
            text: t,
            cls: cls.slice(0, 100),
            score,
            x: r.left + r.width / 2,
            y: r.top + r.height / 2,
            top: Math.round(r.top),
            left: Math.round(r.left),
            w: Math.round(r.width),
            h: Math.round(r.height)
          };
        })
        .filter(v => /试读至此/.test(v.text))
        .sort((a,b) => b.score - a.score);
      return {
        percent: percentMatch ? parseInt(percentMatch[1], 10) : null,
        candidate: candidates[0] || null,
        candidates: candidates.slice(0, 4)
      };
    })()
    """
    tried = []
    click_result = None
    candidate = None
    last_verify = {}
    for x, y, reason, paragraph_idx in hover_points:
        hover = human_chrome_hover(page, x, y, risk_level)
        human_pause(risk_level, "hover_pause")
        candidate_state = _weixin_eval(
            page,
            candidate_expr_template.replace("__TARGET_Y__", str(round(y, 2))),
            timeout=20,
        ) or {}
        tried.append({"x": x, "y": y, "reason": reason, "paragraph": paragraph_idx, "hover": hover, "state": candidate_state})
        candidate = candidate_state.get("candidate")
        if candidate:
            click_result = human_chrome_click_from(page, x, y, candidate["x"], candidate["y"], risk_level)
            human_pause(risk_level, "step_pause")
            last_verify = _weixin_eval(page, """
            (() => {
              const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
              const bodyText = textOf(document.body);
              const m = bodyText.match(/试读\\s*(\\d{1,3})\\s*%/);
              return {percent: m ? parseInt(m[1], 10) : null, previewText: m ? m[0] : '', tail: bodyText.slice(-500)};
            })()
            """, timeout=20) or {}
            candidate["verify"] = last_verify
            percent = last_verify.get("percent")
            if isinstance(percent, int) and min_percent <= percent <= max_percent:
                break
            click_result = None

    if not click_result:
        raise RuntimeError("未能把微信公众号试读比例设置到 %s-%s%%: " % (min_percent, max_percent) + json.dumps({"state": state, "last_verify": last_verify, "tried": tried[-6:]}, ensure_ascii=False)[:900])

    verify = _weixin_eval(page, """
    (() => {
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const bodyText = textOf(document.body);
      const m = bodyText.match(/试读\\s*(\\d{1,3})\\s*%/);
      return {percent: m ? parseInt(m[1], 10) : null, previewText: m ? m[0] : '', tail: bodyText.slice(-500)};
    })()
    """, timeout=20) or {}
    return {
        "ok": True,
        "percent": verify.get("percent"),
        "preview_text": verify.get("previewText"),
        "state": state,
        "candidate": candidate,
        "click": click_result,
        "verify": verify,
        "tried": tried,
    }


def select_weixin_claim_source_ai(page=None, risk_level="balanced"):
    """设置公众号“创作来源”为“内容由AI生成”，并在弹窗中下滑后确认。"""
    if page is None:
        page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    trigger_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const bodyText = textOf(document.body);
      if (/创作来源\\s+内容由AI生成/.test(bodyText)) return {alreadyConfigured:true, preview:bodyText.slice(-320)};
      const anchor = document.querySelector('.js_claim_source_desc, .claim_source_label_wrapper') ||
        Array.from(document.querySelectorAll('span,div,label')).find(el => /创作来源/.test(textOf(el)));
      if (anchor) {
        try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      }
      const nodes = Array.from(document.querySelectorAll('.js_claim_source_desc, .claim_source_label_wrapper, .setting-group__checkbox-item, div,span,label,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        const parentText = textOf(el.parentElement || el);
        let score = 0;
        if (/js_claim_source_desc/.test(cls)) score += 260;
        if (/创作来源/.test(parentText)) score += 150;
        if (/^未添加|内容由AI生成/.test(t)) score += 130;
        if (/创作来源/.test(t)) score += 100;
        if (getComputedStyle(el).cursor === 'pointer') score += 50;
        if (r.left > 450 && r.left < 1080 && r.top > 80 && r.top < window.innerHeight - 30) score += 40;
        if (/原创|赞赏|付费|留言|合集|平台推荐|确定|取消/.test(t) && !/创作来源|未添加|内容由AI生成/.test(t)) score -= 120;
        return {text:t.slice(0,120), cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits.find(v => v.score >= 180) || null;
    })()
    """
    trigger = _weixin_eval(page, trigger_expr, timeout=20)
    if not trigger:
        raise RuntimeError("未找到微信公众号创作来源入口")
    if trigger.get("alreadyConfigured"):
        return {"ok": True, "already_configured": True, "trigger": trigger}
    trigger_click = human_chrome_click(page, trigger["x"], trigger["y"], risk_level)
    trigger.update(trigger_click)
    human_pause(risk_level, "step_pause")

    option_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const dialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .find(el => /创作来源/.test(textOf(el)) && /内容由AI生成/.test(textOf(el)));
      if (!dialog) return null;
      const ai = Array.from(dialog.querySelectorAll('label,span,div,[role="radio"],input')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^内容由AI生成$/.test(t)) score += 300;
        if (/内容由\\s*AI\\s*生成|AI生成|AI 生成/.test(t)) score += 220;
        if (/weui-desktop-form__check-label/.test(cls)) score += 70;
        if (r.width > 20 && r.height > 12) score += 20;
        return {text:t.slice(0,120), cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left)[0];
      return ai || {notReady:true, dialogText:textOf(dialog).slice(0,500)};
    })()
    """
    ai_option = None
    for _ in range(20):
        ai_option = _weixin_eval(page, option_expr, timeout=20)
        if ai_option and not ai_option.get("notReady"):
            break
        time.sleep(0.4)
    if not ai_option or ai_option.get("notReady"):
        raise RuntimeError("创作来源弹窗未找到“内容由AI生成”: " + json.dumps(ai_option or {}, ensure_ascii=False)[:500])
    option_click = human_chrome_click(page, ai_option["x"], ai_option["y"], risk_level)
    ai_option.update(option_click)
    human_pause(risk_level, "hover_pause")

    confirm_expr = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled || el.getAttribute('disabled') !== null || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(cls) || s.pointerEvents === 'none';
      };
      const dialog = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .find(el => /创作来源/.test(textOf(el)) && /内容由AI生成/.test(textOf(el)));
      if (!dialog) return null;
      const scrollables = [dialog, dialog.parentElement, ...Array.from(dialog.querySelectorAll('*'))].filter((el, idx, arr) => {
        if (!el || arr.indexOf(el) !== idx) return false;
        return el.scrollHeight > el.clientHeight + 10;
      });
      scrollables.forEach(el => {
        try { el.scrollTop = el.scrollHeight; } catch (_) {}
        try { el.dispatchEvent(new WheelEvent('wheel', {deltaY:900, bubbles:true, cancelable:true})); } catch (_) {}
      });
      await sleep(250);
      const hits = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).map(el => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const cls = String(el.className || '');
        let score = 0;
        if (/^确认$|^确定$/.test(t)) score += 260;
        if (el.tagName === 'BUTTON') score += 140;
        if (/primary/.test(cls)) score += 90;
        if (/取消|关闭/.test(t)) score -= 180;
        if (disabled(el)) score -= 500;
        return {text:t, cls:cls.slice(0,100), score, disabled:disabled(el), x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), scrolls:scrollables.map(item => ({top:Math.round(item.scrollTop || 0), sh:Math.round(item.scrollHeight || 0), ch:Math.round(item.clientHeight || 0)})).slice(0,4)};
      }).filter(Boolean).sort((a,b) => b.score - a.score)[0];
      return hits || {notReady:true, dialogText:textOf(dialog).slice(-500)};
    })()
    """
    confirm = None
    for _ in range(20):
        confirm = _weixin_eval(page, confirm_expr, timeout=20)
        if confirm and not confirm.get("notReady") and not confirm.get("disabled"):
            break
        time.sleep(0.4)
    if not confirm or confirm.get("notReady") or confirm.get("disabled"):
        raise RuntimeError("创作来源弹窗未找到可点击的“确认”: " + json.dumps(confirm or {}, ensure_ascii=False)[:500])
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    human_pause(risk_level, "step_pause")
    close_state = _weixin_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const hasDialog = Array.from(document.querySelectorAll('[role="dialog"], .weui-desktop-dialog, .weui-desktop-dialog__wrp, [class*="dialog"], [class*="modal"]'))
        .some(el => visible(el) && /创作来源/.test(textOf(el)) && /内容由AI生成/.test(textOf(el)));
      return {closed: !hasDialog, preview:textOf(document.body).slice(-420)};
    })()
    """, timeout=20) or {}
    return {"ok": True, "trigger": trigger, "ai_option": ai_option, "confirm": confirm, "close_state": close_state}


def click_weixin_left_plus(page, risk_level="balanced"):
    """滚动到正文下方后，点击编辑器左侧加号。"""
    expression = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '') || '').trim().replace(/\\s+/g, ' ');
      const scrollDown = async () => {
        for (let i = 0; i < 4; i++) {
          try { window.dispatchEvent(new WheelEvent('wheel', {deltaY: 900, bubbles:true, cancelable:true})); } catch (_) {}
          try { window.scrollBy(0, 900); } catch (_) {}
          const scrollers = Array.from(document.querySelectorAll('main,section,article,div')).filter(el => {
            try {
              const s = getComputedStyle(el);
              return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 100;
            } catch (_) { return false; }
          }).sort((a,b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
          scrollers.slice(0, 5).forEach(el => {
            try { el.scrollTop = Math.min(el.scrollHeight, el.scrollTop + 900); } catch (_) {}
          });
          await sleep(280);
        }
      };
      await scrollDown();
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,i,[role="button"],[class*="add"],[class*="plus"],[aria-label*="添加"],[title*="添加"]'));
      const hits = nodes.map((el, idx) => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        const desc = [t, el.id || '', String(el.className || ''), el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
        let score = 0;
        if (t === '+' || t === '＋') score += 160;
        if (/添加|插入|素材|add|plus|create|toolbar/i.test(desc)) score += 65;
        if (r.left < Math.min(360, window.innerWidth * 0.38)) score += 50;
        if (r.left < 180) score += 20;
        if (r.top > 90 && r.top < window.innerHeight - 70) score += 35;
        if (r.width >= 18 && r.width <= 88 && r.height >= 18 && r.height <= 88) score += 30;
        if (/AI配图|发布|保存|预览/.test(t)) score -= 80;
        return {el, idx, text: t || '+', score, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left || b.top - a.top);
      const hit = hits.find(v => v.score >= 95) || hits[0];
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      await sleep(150);
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left), w: Math.round(r2.width), h: Math.round(r2.height)};
    })()
    """
    value = _weixin_eval(page, expression, timeout=45)
    if not value:
        raise RuntimeError("未找到微信公众号正文左侧加号")
    click_result = human_chrome_click(page, value["x"], value["y"], risk_level)
    value.update(click_result)
    return value


def click_weixin_ai_image_menu(page, risk_level="balanced"):
    """点击加号菜单中的最后一个 AI配图。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,li,[role="button"]'));
      const hits = nodes.map((el, idx) => {
        if (!visible(el)) return null;
        const t = String(el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ');
        if (!/AI\\s*配图|配图|AI绘图|AI图片/i.test(t)) return null;
        const r = el.getBoundingClientRect();
        let score = 0;
        if (/AI\\s*配图/.test(t)) score += 120;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || el.tagName === 'LI') score += 20;
        if (r.top > 80 && r.top < window.innerHeight - 30) score += 20;
        return {el, idx, text: t, score, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left)};
      }).filter(Boolean).sort((a,b) => b.top - a.top || b.idx - a.idx);
      const hit = hits[0];
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left)};
    })()
    """
    value = _weixin_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到加号菜单中的 AI配图")
    click_result = human_chrome_click(page, value["x"], value["y"], risk_level)
    value.update(click_result)
    return value


def locate_and_clear_weixin_ai_image_prompt(page):
    """定位并清空 AI 配图的提示词输入框。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      const fireInput = el => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'deleteContentBackward', data:null})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const clearTextEl = el => {
        if (!el) return false;
        el.focus();
        if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, ''); else el.value = '';
        } else if (el.isContentEditable) {
          el.innerHTML = '';
          el.innerText = '';
        } else {
          el.textContent = '';
        }
        fireInput(el);
        return true;
      };
      const direct = document.querySelector('#ai-image-prompt');
      if (direct && visible(direct)) {
        clearTextEl(direct);
        const r = direct.getBoundingClientRect();
        return {
          score: 260,
          x: r.left + Math.min(140, Math.max(30, r.width / 5)),
          y: r.top + Math.min(32, Math.max(16, r.height / 2)),
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height),
          placeholder: direct.getAttribute('placeholder') || ''
        };
      }
      const nodes = Array.from(document.querySelectorAll('textarea,input,[contenteditable="true"]'));
      const hits = nodes.map((el, idx) => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const desc = [
          el.id || '',
          String(el.className || ''),
          el.name || '',
          el.getAttribute('placeholder') || '',
          el.getAttribute('aria-label') || '',
          el.getAttribute('data-placeholder') || '',
          String(el.innerText || el.textContent || '').slice(0, 60),
        ].join(' ');
        let score = 0;
        if (/描述|主题|提示词|关键词|请输入|想要|图片|配图|prompt/i.test(desc)) score += 100;
        if (r.width > 220 && r.height > 32) score += 35;
        if (r.top > 80 && r.top < window.innerHeight - 80) score += 25;
        if (r.left > window.innerWidth * 0.35) score += 12;
        if (/标题|作者|正文|content|title|author/i.test(desc)) score -= 120;
        return {el, idx, score, x: r.left + Math.min(80, Math.max(28, r.width / 4)), y: r.top + Math.min(44, Math.max(18, r.height / 2)), top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height), placeholder: el.getAttribute('placeholder') || ''};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.top - a.top);
      const hit = hits.find(v => v.score >= 80) || hits[0];
      if (!hit) return null;
      clearTextEl(hit.el);
      return {score: hit.score, x: hit.x, y: hit.y, top: hit.top, left: hit.left, w: hit.w, h: hit.h, placeholder: hit.placeholder};
    })()
    """
    value = _weixin_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到 AI配图文字描述输入框")
    return value


def click_weixin_ai_image_generate_button(page, risk_level="balanced"):
    """点击 AI 配图面板右下角绿色生成按钮。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const colorScore = value => {
        const nums = String(value || '').match(/\\d+(?:\\.\\d+)?/g) || [];
        const rgb = nums.slice(0, 3).map(Number);
        if (rgb.length < 3) return 0;
        const [r, g, b] = rgb;
        return (g > 120 && g > r * 1.15 && g > b * 1.15) ? 55 : 0;
      };
      const directPrompt = document.querySelector('#ai-image-prompt');
      const promptRect = directPrompt ? directPrompt.getBoundingClientRect() : null;
      const disabled = el => {
        if (!el) return true;
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled ||
          el.getAttribute('disabled') !== null ||
          el.getAttribute('aria-disabled') === 'true' ||
          s.cursor === 'not-allowed' ||
          s.pointerEvents === 'none' ||
          /disabled|send-btn_disabled/.test(cls);
      };
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,svg,path,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        let clickEl = el;
        for (let cur = el, i = 0; cur && i < 5; cur = cur.parentElement, i++) {
          if (!visible(cur)) continue;
          const cls = String(cur.className || '');
          if (cur.tagName === 'BUTTON' || cur.getAttribute('role') === 'button' || /send-btn|生成|submit|button|btn/i.test(cls) || getComputedStyle(cur).cursor === 'pointer') {
            clickEl = cur;
            break;
          }
        }
        if (!visible(clickEl)) return null;
        const r = clickEl.getBoundingClientRect();
        const t = String(clickEl.innerText || clickEl.textContent || clickEl.value || clickEl.title || clickEl.getAttribute('aria-label') || el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
        const s = getComputedStyle(clickEl);
        const cls = String(clickEl.className || '');
        let score = colorScore(s.backgroundColor);
        if (/生成|开始生成|立即生成|提交|发送/.test(t)) score += 95;
        if (/send-btn/.test(cls)) score += 220;
        if (promptRect && r.left > promptRect.right - 90 && r.left < promptRect.right + 40 && r.top > promptRect.bottom - 20 && r.top < promptRect.bottom + 90) score += 180;
        if (/取消|关闭|返回/.test(t)) score -= 120;
        if (r.left > window.innerWidth * 0.45) score += 25;
        if (r.top > window.innerHeight * 0.45) score += 25;
        if (clickEl.tagName === 'BUTTON' || clickEl.getAttribute('role') === 'button') score += 20;
        if (r.width >= 48 && r.height >= 28) score += 10;
        if (disabled(clickEl)) score -= 300;
        return {el: clickEl, text: t, score, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left), cls: cls.slice(0, 80)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left || b.top - a.top);
      const hit = hits.find(v => v.score >= 80);
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left)};
    })()
    """
    value = _weixin_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到 AI配图右下角绿色生成按钮")
    click_result = human_chrome_click(page, value["x"], value["y"], risk_level)
    value.update(click_result)
    return value


def wait_weixin_ai_image_ready(page, timeout=180):
    """等待公众号 AI 配图生成进度达到 100%。"""
    deadline = time.time() + timeout
    last_state = {}
    expression = """
    (() => {
      const text = String(document.body && (document.body.innerText || document.body.textContent) || '');
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const progressNodes = Array.from(document.querySelectorAll('[role="progressbar"],progress,[aria-valuenow]')).map(el => {
        const now = el.getAttribute('aria-valuenow') || el.value || '';
        const max = el.getAttribute('aria-valuemax') || el.max || '';
        return {now: String(now), max: String(max)};
      });
      const percentMatches = Array.from(text.matchAll(/(\\d{1,3})\\s*%/g)).map(m => parseInt(m[1], 10)).filter(n => !Number.isNaN(n));
      progressNodes.forEach(p => {
        const n = parseInt(p.now, 10);
        const m = parseInt(p.max || '100', 10);
        if (!Number.isNaN(n) && (n >= 100 || (m && n >= m))) percentMatches.push(100);
      });
      const maxPercent = percentMatches.length ? Math.max(...percentMatches) : 0;
      const generating = /图片生成中|生成中|正在生成|排队|请稍候|加载中/.test(text) && maxPercent < 100;
      const hasGeneratedText = /已为你生成图片|已生成图片|生成完成/.test(text);
      const hasUse = Array.from(document.querySelectorAll('button,a,span,div,[role="button"]')).some(el => {
        if (!visible(el)) return false;
        const t = textOf(el);
        const r = el.getBoundingClientRect();
        return /^使用$/.test(t) && r.top > 80 && r.left > 120 && r.left < window.innerWidth - 80;
      });
      const mediaCount = Array.from(document.querySelectorAll('img,canvas,[style*="background-image"],.ai-image-item')).filter(el => {
        if (!visible(el)) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        const bg = String(s.backgroundImage || '');
        const hasMedia = el.tagName === 'IMG' || el.tagName === 'CANVAS' || /url\\(/.test(bg) || /ai-image-item/.test(String(el.className || ''));
        return hasMedia && r.width >= 100 && r.height >= 60 && r.top > 70 && r.left > 120;
      }).length;
      return {
        ready: maxPercent >= 100 || ((hasGeneratedText || hasUse) && mediaCount > 0 && !generating),
        maxPercent,
        hasUse,
        hasGeneratedText,
        mediaCount,
        generating,
        preview: text.slice(-500),
      };
    })()
    """
    while time.time() < deadline:
        state = _weixin_eval(page, expression, timeout=20) or {}
        last_state = state
        if state.get("ready"):
            return state
        time.sleep(3.0)
    raise RuntimeError("AI配图生成等待超时，最后状态: " + json.dumps(last_state, ensure_ascii=False)[:500])


def confirm_weixin_cover_edit(page, risk_level="balanced", timeout=20, optional=False):
    """在微信公众号“编辑封面”弹窗中下滑到底部，并点击右下角确认。"""
    deadline = time.time() + timeout
    last_state = {}
    expression = """
    (async () => {
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => {
        if (!el) return true;
        const s = getComputedStyle(el);
        const cls = String(el.className || '');
        return !!el.disabled ||
          el.getAttribute('disabled') !== null ||
          el.getAttribute('aria-disabled') === 'true' ||
          s.pointerEvents === 'none' ||
          /disabled/.test(cls);
      };
      const dialogs = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .map((el, idx) => {
          const t = textOf(el);
          const r = el.getBoundingClientRect();
          let score = 0;
          if (/编辑封面/.test(t)) score += 260;
          if (/2\\.35:1|消息列表|1:1|转发卡片|公众号主页/.test(t)) score += 140;
          if (/确认/.test(t)) score += 40;
          if (/weui-desktop-dialog__wrp/.test(String(el.className || ''))) score += 35;
          return {
            el,
            info: {
              idx,
              tag: el.tagName,
              id: el.id || '',
              cls: String(el.className || '').slice(0, 100),
              text: t.slice(0, 220),
              score,
              top: Math.round(r.top),
              left: Math.round(r.left),
              w: Math.round(r.width),
              h: Math.round(r.height),
              area: r.width * r.height
            }
          };
        })
        .filter(v => v.info.score >= 260)
        .sort((a,b) => b.info.score - a.info.score || b.info.area - a.info.area);
      const dialog = dialogs[0] && dialogs[0].el;
      if (!dialog) return {open: false, notOpen: true};

      const scrollables = [dialog, dialog.parentElement, ...Array.from(dialog.querySelectorAll('*'))].filter((el, idx, arr) => {
        if (!el || arr.indexOf(el) !== idx) return false;
        try {
          const s = getComputedStyle(el);
          return el.scrollHeight > el.clientHeight + 20 && (/(auto|scroll|overlay)/.test(s.overflowY) || el.scrollHeight > el.clientHeight + 100);
        } catch (_) {
          return false;
        }
      });
      scrollables.forEach(el => {
        try { el.scrollTop = el.scrollHeight; } catch (_) {}
        try { el.dispatchEvent(new WheelEvent('wheel', {deltaY: 900, bubbles:true, cancelable:true})); } catch (_) {}
      });
      try { dialog.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      await sleep(260);

      const dr = dialog.getBoundingClientRect();
      const nodes = Array.from(dialog.querySelectorAll('.weui-desktop-dialog__ft button, .weui-desktop-dialog__ft [role="button"], button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!/^确认$/.test(t)) return null;
        const cls = String(el.className || '');
        const r = el.getBoundingClientRect();
        let score = 300;
        if (el.tagName === 'BUTTON') score += 160;
        if (/weui-desktop-btn_primary|primary/.test(cls)) score += 140;
        if (el.closest('.weui-desktop-dialog__ft')) score += 180;
        if (r.top > dr.bottom - 150) score += 120;
        if (r.left > dr.left + dr.width * 0.45) score += 70;
        if (disabled(el)) score -= 600;
        return {
          text: t,
          cls: cls.slice(0, 100),
          score,
          x: r.left + r.width / 2,
          y: r.top + r.height / 2,
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height),
          dialogText: textOf(dialog).slice(-300),
          scrollTop: scrollables.map(item => Math.round(item.scrollTop || 0)).filter(v => v > 0)[0] || 0,
          scrollHeight: scrollables.map(item => Math.round(item.scrollHeight || 0)).sort((a,b) => b-a)[0] || 0
        };
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return {open: true, confirm: hits[0] || null, dialog: dialogs[0] ? dialogs[0].info : null};
    })()
    """
    while time.time() < deadline:
        state = _weixin_eval(page, expression, timeout=20) or {}
        last_state = state
        if state.get("notOpen"):
            time.sleep(0.35)
            continue
        confirm = state.get("confirm")
        if not confirm:
            # 弹窗是**异步渲染**的：DOM 先挂出标题和左下角「上一步」，「确认」按钮要等
            # 封面预览图加载完才出现。2026-10-14 排查「发微信卡住」时日志铁证：
            # 出错那一刻 dialog.text 只有 "编辑封面 上一步"（score 295 = 260「编辑封面」
            # + 35 weui-desktop-dialog__wrp，**既没有**「确认」的 +40，**也没有**
            # "2.35:1 (消息列表) 1:1 (转发卡片和公众号主页)" 的 +140）；
            # 几秒后同一个弹窗的文本才变成 "编辑封面 2.35:1 (消息列表) 1:1
            # (转发卡片和公众号主页) 上一步 确认" —— 按钮一直都在，只是当时还没渲染出来。
            #
            # 所以「弹窗已开、按钮还没出来」必须继续轮询到 deadline，不能立刻判死：
            # 立刻抛错会让 20 秒等待窗口一次都没用上，还留下一个关不掉的弹窗+遮罩，
            # 把后面「从图片库选择 / AI 配图」两条来源全部挡死（表现为
            # 「封面菜单中未找到 …」），最终整篇发布失败、620 秒后重试、无限循环。
            if state.get("open"):
                time.sleep(0.35)
                continue
            if optional:
                return {"ok": False, "skipped": True, "reason": "cover_edit_confirm_not_found", "state": state}
            raise RuntimeError("编辑封面弹窗已打开，但未找到右下角“确认”: " + json.dumps(state, ensure_ascii=False)[:500])
        hover = human_chrome_hover(page, confirm["x"], confirm["y"], risk_level)
        human_pause(risk_level, "hover_pause")
        click = human_chrome_click_from(page, confirm["x"], confirm["y"], confirm["x"], confirm["y"], risk_level)
        close_state = {}
        for _ in range(24):
            close_state = _weixin_eval(page, """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
                  r.top < window.innerHeight && r.left < window.innerWidth &&
                  s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
              const dialog = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"], [class*="dialog"], [class*="modal"]'))
                .filter(visible)
                .find(el => /编辑封面/.test(textOf(el)) && /确认/.test(textOf(el)));
              return {closed: !dialog, preview: dialog ? textOf(dialog).slice(-240) : ''};
            })()
            """, timeout=10) or {}
            if close_state.get("closed"):
                return {"ok": True, "confirm": confirm, "hover": hover, "click": click, "close_state": close_state}
            time.sleep(0.45)
        if optional:
            return {"ok": False, "skipped": True, "reason": "cover_edit_confirm_click_not_closed", "confirm": confirm, "close_state": close_state}
        raise RuntimeError("已点击编辑封面“确认”，但弹窗未关闭: " + json.dumps(close_state, ensure_ascii=False)[:500])
    if optional:
        return {"ok": False, "skipped": True, "reason": "cover_edit_not_open", "state": last_state}
    raise RuntimeError("等待微信公众号“编辑封面”弹窗超时: " + json.dumps(last_state, ensure_ascii=False)[:500])


# 「编辑封面」弹窗只有「上一步 / 确认」，没有取消按钮也没有右上角 X。
# 这里只在**清理路径**上用：要么找到极少出现的取消/关闭，要么直接强隐。
WEIXIN_COVER_EDIT_CLOSE_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim();
  const vis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' &&
      s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.05;
  };
  const dlgs = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, [role="dialog"]'))
    .filter(vis).filter(d => txt(d).indexOf('编辑封面') >= 0);
  if (!dlgs.length) return {present: false};
  const dlg = dlgs[0];
  let btn = Array.from(dlg.querySelectorAll('button,a,[role="button"],span,div'))
    .filter(vis).find(b => { const t = txt(b); return t === '取消' || t === '关闭'; });
  if (!btn) {
    btn = Array.from(dlg.querySelectorAll(
      '.weui-desktop-dialog__close-btn, .icon_dialog_close, [class*="close-btn"], [class*="dialog__close"]')).filter(vis)[0];
  }
  if (btn) {
    const r = btn.getBoundingClientRect();
    return {present: true, mode: 'button', text: txt(btn).slice(0, 10),
            x: r.left + r.width / 2, y: r.top + r.height / 2};
  }
  return {present: true, mode: 'force'};
})()
"""

WEIXIN_COVER_EDIT_FORCE_HIDE_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim();
  const out = [];
  document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-dialog, .weui-desktop-mask').forEach(el => {
    const cls = String(el.className || '');
    const isCover = txt(el).indexOf('编辑封面') >= 0;
    const isMask = cls.indexOf('weui-desktop-mask') >= 0;
    if (!isCover && !isMask) return;
    if (getComputedStyle(el).display === 'none') return;
    el.style.display = 'none';
    out.push(cls.slice(0, 60));
  });
  return out;
})()
"""


def close_weixin_cover_edit_dialog(page, risk_level="balanced"):
    """兜底关掉卡住的「编辑封面」弹窗。

    背景（2026-10-14 排查「发微信卡住」）:
        这个弹窗只有「上一步 / 确认」，**没有取消按钮、也没有右上角 X**。于是现有三道
        清理全都不管用：
        - cancel_weixin_dialog 只认「取消|关闭」文案和 close-btn → noCancel，直接放弃
        - dismiss_weixin_popups 只点「我知道了」这类引导按钮 → 不匹配，closed=0
        - WEIXIN_POPUP_SETTLE_EXPR 只强隐 opacity≈0 的离场容器 → 它 opacity=1，只报 blocking
        它一旦残留，全屏遮罩 .weui-desktop-mask 会吃掉后面**所有** hover/点击，而报错
        伪装成「封面菜单中未找到『从图片库选择』/『AI 配图』」—— 三条封面来源连锁失败，
        整篇发布挂掉、620 秒后重试、无限循环。

    关闭顺序: 取消/关闭按钮 → Escape → 对该容器直接 display:none。
    只认文案里含「编辑封面」的弹窗（外加遮罩层），不会误伤发布确认/原创声明等业务弹窗。

    参数:
        page: 页面句柄。
        risk_level: 风控等级。

    返回值:
        dict，含 closed、mode（button/force）和 forced（被强隐的容器类名）。
    """
    state = _weixin_eval(page, WEIXIN_COVER_EDIT_CLOSE_EXPR, timeout=15) or {}
    if not state.get("present"):
        return {"closed": False, "reason": "not_open"}
    if state.get("mode") == "button":
        human_chrome_click(page, state["x"], state["y"], risk_level)
        human_pause(risk_level, "hover_pause")
    else:
        # 没有正规出口：先 Escape 试探，再硬隐。此刻封面本来就没确认成功，弹窗里没有
        # 需要保留的用户改动，强隐是安全的 —— 和 dismiss_weixin_popups 对离场动画中的
        # 容器做的是同一件事，只是这里不等它自己淡出。
        try:
            send_chrome_key(page, "Escape", code="Escape")
        except Exception as exc:
            app_log("warn", "weixin.cover_edit_escape_failed", error=str(exc)[:120])
        time.sleep(0.5)
    forced = _weixin_eval(page, WEIXIN_COVER_EDIT_FORCE_HIDE_EXPR, timeout=15) or []
    app_log("info", "weixin.cover_edit_dialog_closed", mode=state.get("mode"), forced=forced)
    return {"closed": bool(forced) or state.get("mode") == "button",
            "mode": state.get("mode"), "forced": forced}


def wait_and_confirm_weixin_cover_edit_after_use(page, risk_level="balanced", timeout=38, use_expression=None):
    """点击 AI 配图“使用”后，等待“编辑封面”弹窗出现并完成右下角确认。"""
    deadline = time.time() + timeout
    retry_clicks = []
    retried_marks = set()
    close_state = {}
    cover_confirm = {"ok": False, "skipped": True, "reason": "not_checked"}
    close_expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || '')) || '').trim().replace(/\\s+/g, ' ');
      const dialogs = Array.from(document.querySelectorAll('.weui-desktop-dialog, .weui-desktop-dialog__wrp, [role="dialog"], [class*="dialog"], [class*="modal"]'))
        .filter(visible);
      const aiDialog = dialogs.find(el => /AI配图|AI 配图|已为你生成图片|图片生成/.test(textOf(el)));
      const coverDialog = dialogs.find(el => /编辑封面/.test(textOf(el)) && /确认/.test(textOf(el)));
      const finetuningUse = Array.from(document.querySelectorAll('.ai_image_finetuning_view .ft_action_area button, .ai_image_finetuning_view button'))
        .some(el => visible(el) && /^使用$/.test(textOf(el)));
      return {
        closed: !aiDialog,
        hasDialog: !!aiDialog,
        hasUse: finetuningUse,
        coverOpen: !!coverDialog,
        preview: coverDialog ? textOf(coverDialog).slice(-300) : (aiDialog ? textOf(aiDialog).slice(-300) : '')
      };
    })()
    """
    while time.time() < deadline:
        cover_confirm = confirm_weixin_cover_edit(page, risk_level=risk_level, timeout=1.2, optional=True)
        if cover_confirm.get("ok"):
            app_log("info", "weixin.cover_edit_confirmed_after_use", cover_confirm=cover_confirm, retry_count=len(retry_clicks))
            return {
                "ok": True,
                "cover_confirm": cover_confirm,
                "close_state": close_state,
                "retry_clicks": retry_clicks,
            }

        close_state = _weixin_eval(page, close_expression, timeout=10) or close_state
        elapsed = timeout - max(0, deadline - time.time())
        if use_expression and close_state.get("hasUse"):
            for mark in (4, 12, 24):
                if elapsed >= mark and mark not in retried_marks:
                    retried_marks.add(mark)
                    retry_button = _weixin_eval(page, use_expression, timeout=20)
                    if retry_button:
                        retry_hover = human_chrome_hover(page, retry_button["x"], retry_button["y"], risk_level)
                        human_pause(risk_level, "hover_pause")
                        retry_click = human_chrome_click_from(page, retry_button["x"], retry_button["y"], retry_button["x"], retry_button["y"], risk_level)
                        retry_click["hover"] = retry_hover
                        retry_click["elapsed"] = round(elapsed, 2)
                        retry_clicks.append(retry_click)
                        app_log("info", "weixin.cover_use_retry_click", elapsed=round(elapsed, 2), retry_button=retry_button)
                    break
        time.sleep(0.5)

    app_log("warn", "weixin.cover_edit_confirm_after_use_timeout", cover_confirm=cover_confirm, close_state=close_state, retry_count=len(retry_clicks))
    cover_confirm = confirm_weixin_cover_edit(page, risk_level=risk_level, timeout=10, optional=False)
    return {
        "ok": True,
        "cover_confirm": cover_confirm,
        "close_state": close_state,
        "retry_clicks": retry_clicks,
    }


def hover_and_use_weixin_ai_image(page, risk_level="balanced"):
    """点击生成图片选中它，再点击出现的“使用”，避免误进入编辑/调整。"""
    image_expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 80 && r.height > 60 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const dialog = Array.from(document.querySelectorAll('.weui-desktop-dialog, .weui-desktop-dialog__wrp, [role="dialog"], [class*="dialog"], [class*="modal"]'))
        .filter(visible)
        .filter(el => /AI配图|AI 配图|已为你生成图片|图片生成/.test(textOf(el)))
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      const root = dialog || document;
      const nodes = Array.from(root.querySelectorAll('.ai-image-item, img,canvas,[style*="background-image"],div'));
      const hits = nodes.map((el, idx) => {
        if (!visible(el)) return null;
        const r = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        const bg = style.backgroundImage || '';
        const cls = String(el.className || '');
        const t = textOf(el);
        const desc = [el.alt || '', el.title || '', cls, bg.slice(0, 60), t.slice(0, 80)].join(' ');
        let score = 0;
        if (/ai-image-item/.test(cls)) score += 220;
        if (el.tagName === 'IMG' || el.tagName === 'CANVAS' || /url\\(/.test(bg)) score += 80;
        if (/ai|image|pic|cover|material|图片|配图/i.test(desc)) score += 35;
        if (r.width >= 120 && r.height >= 90) score += 30;
        if (r.left > 120 && r.left < window.innerWidth * 0.75) score += 30;
        if (r.top > 80 && r.top < window.innerHeight - 80) score += 20;
        if (/调整/.test(t) && /使用/.test(t) && /AI/.test(t)) score += 120;
        if (/编辑|重新生成|改仰拍|加蜜蜂|改黄昏|风格|2\\.35/.test(t) && !/ai-image-item/.test(cls)) score -= 120;
        if (r.width > window.innerWidth * 0.9 || r.height > window.innerHeight * 0.9) score -= 60;
        return {
          el,
          idx,
          text: t.slice(0, 80),
          cls: cls.slice(0, 100),
          score,
          x: r.left + r.width / 2,
          y: r.top + r.height / 2,
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height)
        };
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.top - a.top);
      const hit = hits.find(v => v.score >= 180) || hits.find(v => v.score >= 95) || hits[0];
      if (!hit) return null;
      try { hit.el.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, cls: hit.cls, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left), w: Math.round(r2.width), h: Math.round(r2.height)};
    })()
    """
    image = _weixin_eval(page, image_expression, timeout=20)
    if not image:
        raise RuntimeError("AI配图已生成但未找到可点击的图片")
    image_click = human_chrome_click(page, image["x"], image["y"], risk_level)
    human_pause(risk_level, "step_pause")
    use_expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const view = Array.from(document.querySelectorAll('.ai_image_finetuning_view'))
        .filter(visible)
        .sort((a,b) => b.getBoundingClientRect().width * b.getBoundingClientRect().height - a.getBoundingClientRect().width * a.getBoundingClientRect().height)[0];
      if (!view) return null;
      const viewRect = view.getBoundingClientRect();
      const nodes = Array.from(view.querySelectorAll('.ft_action_area button, .ft_action_area [role="button"], .ft_action_area div, .btn_combine button, button'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!/^使用$/.test(t)) return null;
        const cls = String(el.className || '');
        const r = el.getBoundingClientRect();
        let score = 100;
        if (el.tagName === 'BUTTON') score += 220;
        if (el.closest('.ft_action_area')) score += 180;
        if (el.closest('.btn_combine')) score += 120;
        if (r.top > viewRect.bottom - 140) score += 120;
        if (r.left > viewRect.left + viewRect.width * 0.45) score += 60;
        if (/weui-desktop-btn/.test(cls)) score += 80;
        if (/disabled/.test(cls) || el.disabled || el.getAttribute('aria-disabled') === 'true') score -= 500;
        return {el, text: t, cls: cls.slice(0, 100), score, x: r.left + r.width / 2, y: r.top + r.height / 2, top: Math.round(r.top), left: Math.round(r.left), w: Math.round(r.width), h: Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      let hit = hits.find(v => v.score >= 450) || hits[0] || null;
      if (!hit) {
        const x = viewRect.left + viewRect.width * 0.562;
        const y = viewRect.bottom - 85;
        return {
          text: '使用',
          cls: 'finetuning-use-coordinate-fallback',
          score: 180,
          x,
          y,
          top: Math.round(y - 16),
          left: Math.round(x - 32),
          w: 64,
          h: 32,
          fallback: true
        };
      }
      const r2 = hit.el.getBoundingClientRect();
      return {text: hit.text, cls: hit.cls, score: hit.score, x: r2.left + r2.width / 2, y: r2.top + r2.height / 2, top: Math.round(r2.top), left: Math.round(r2.left), w: Math.round(r2.width), h: Math.round(r2.height)};
    })()
    """
    use_button = None
    for _ in range(20):
        use_button = _weixin_eval(page, use_expression, timeout=20)
        if use_button:
            break
        time.sleep(0.3)
    if not use_button:
        raise RuntimeError("点击 AI 配图后未找到底部精修视图里的“使用”按钮")
    use_hover = human_chrome_hover(page, use_button["x"], use_button["y"], risk_level)
    human_pause(risk_level, "hover_pause")
    click_result = human_chrome_click_from(page, use_button["x"], use_button["y"], use_button["x"], use_button["y"], risk_level)
    use_button["hover"] = use_hover
    use_button.update(click_result)
    cover_wait = wait_and_confirm_weixin_cover_edit_after_use(page, risk_level=risk_level, timeout=38, use_expression=use_expression)
    retry_clicks = cover_wait.get("retry_clicks") or []
    retry_click = retry_clicks[-1] if retry_clicks else None
    close_state = cover_wait.get("close_state") or {}
    cover_confirm = cover_wait.get("cover_confirm") or {}
    return {"mode": "click-image-hover-bottom-use", "image": image, "image_click": image_click, "use_button": use_button, "retry_click": retry_click, "retry_clicks": retry_clicks, "close_state": close_state, "cover_confirm": cover_confirm, "cover_wait": cover_wait}


def select_weixin_ai_image(article, risk_level="balanced"):
    """
    按用户指定动作选择微信公众号 AI 配图：左侧加号 -> 最后一项 AI配图 -> 输入描述 -> 生成 -> 100% -> 使用。

    参数:
        article: dict，包含 title/content。
        risk_level: 风控等级。

    返回值:
        dict，包含每一步结果。

    异常:
        RuntimeError: 任一关键步骤失败时抛出。
    """
    prompt = build_weixin_image_prompt(article)
    page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    plus = click_weixin_left_plus(page, risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    ai_menu = click_weixin_ai_image_menu(page, risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    prompt_box = locate_and_clear_weixin_ai_image_prompt(page)
    human_chrome_click(page, prompt_box["x"], prompt_box["y"], risk_level)
    human_insert_text(page, prompt, risk_level)
    human_pause(risk_level, "step_pause")
    generate_button = click_weixin_ai_image_generate_button(page, risk_level=risk_level)
    ready = wait_weixin_ai_image_ready(page, timeout=180)
    use_result = hover_and_use_weixin_ai_image(page, risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    return {
        "ok": True,
        "prompt": prompt,
        "plus": plus,
        "ai_menu": ai_menu,
        "prompt_box": prompt_box,
        "generate_button": generate_button,
        "ready": ready,
        "use_result": use_result,
    }


WEIXIN_BODY_EDITOR_EXPR = r"""
(() => {
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const editor = Array.from(document.querySelectorAll('[contenteditable="true"], textarea')).filter(el => {
    if (!visible(el)) return false;
    const desc = [el.id, el.className, el.name, el.getAttribute('placeholder') || '',
                  el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
    if (/标题|作者|摘要|digest|description|js_desc/i.test(desc)) return false;
    const r = el.getBoundingClientRect();
    return r.width > 360 && r.height > 120;
  }).sort((a, b) => {
    const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
    const aScore = /ProseMirror|editor|ueditor|rich/i.test(String(a.className || '')) ? 1000000 : 0;
    const bScore = /ProseMirror|editor|ueditor|rich/i.test(String(b.className || '')) ? 1000000 : 0;
    if (aScore !== bScore) return bScore - aScore;
    return (br.width * br.height) - (ar.width * ar.height);
  })[0];
  if (!editor || !editor.isContentEditable) return null;
  window.__wxBodyEditor = editor;
  const blocks = Array.from(editor.children)
    .filter(el => String(el.textContent || '').trim() && !el.querySelector('img'));
  const r = editor.getBoundingClientRect();
  return {paragraphs: blocks.length, imgCount: editor.querySelectorAll('img').length,
          editor: {top: Math.round(r.top), left: Math.round(r.left),
                   w: Math.round(r.width), h: Math.round(r.height)}};
})()
"""


def _weixin_body_caret_target(page, anchor_index):
    """算出第 anchor_index 个文字段**最后一行行末**的点击坐标（用于把光标放过去）。

    说明:
        坐标必须落在最后一行。折叠(collapsed)的 Range 在这个编辑器里 getClientRects()
        返回空数组，之前退回用 block.getBoundingClientRect() 取中点，段落有四五行时
        点到的是中间那一行，End 键只能把光标带到该行行末——于是图片把句子从中间劈开
        （实测「这个设计比直接」｜图｜「告诉观众答案高明得多」）。
        所以这里取**最后一个字符**的非折叠 Range 矩形，再往右挪几像素点到行尾空白处。
    """
    expr = r"""
    (() => {
      const editor = window.__wxBodyEditor;
      if (!editor) return null;
      const blocks = Array.from(editor.children)
        .filter(el => String(el.textContent || '').trim() && !el.querySelector('img'));
      const block = blocks[__IDX__ - 1];
      if (!block) return {missing: true, paragraphs: blocks.length};
      try { block.scrollIntoView({block: 'center'}); } catch (e) {}
      // 块内最后一个有内容的文本节点
      let lastText = null;
      const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, null);
      let node;
      while ((node = walker.nextNode())) {
        if (String(node.nodeValue || '').length) lastText = node;
      }
      let r = null;
      if (lastText) {
        const rg = document.createRange();
        rg.setStart(lastText, Math.max(0, lastText.nodeValue.length - 1));
        rg.setEnd(lastText, lastText.nodeValue.length);
        const rects = Array.from(rg.getClientRects()).filter(v => v.width || v.height);
        if (rects.length) r = rects[rects.length - 1];
      }
      const br = block.getBoundingClientRect();
      const fellBack = !r;
      if (!r) r = {top: br.bottom - 22, height: 20, right: br.right - 6};
      const x = Math.min(r.right + 6, br.right - 1);
      const y = r.top + (r.height || 20) / 2;
      return {x, y, paragraphs: blocks.length, fellBack,
              lineTop: Math.round(r.top), blockTop: Math.round(br.top),
              blockBottom: Math.round(br.bottom),
              textLength: String(block.textContent || '').length,
              preview: String(block.textContent || '').trim().slice(0, 18)};
    })()
    """.replace("__IDX__", str(int(anchor_index)))
    return _weixin_eval(page, expr, timeout=20)


def _weixin_caret_state(page):
    """看当前光标是不是落在所在段落的末尾，用来确认点击有没有点到行尾。"""
    expr = r"""
    (() => {
      const editor = window.__wxBodyEditor;
      if (!editor) return {ok: false, reason: 'editor_lost'};
      const sel = window.getSelection();
      if (!sel || !sel.rangeCount || !sel.anchorNode) return {ok: false, reason: 'no_selection'};
      if (!editor.contains(sel.anchorNode)) return {ok: false, reason: 'outside_editor'};
      let block = sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement;
      while (block && block.parentElement !== editor) block = block.parentElement;
      if (!block) return {ok: false, reason: 'block_not_found'};
      const rg = document.createRange();
      rg.selectNodeContents(block);
      rg.setEnd(sel.anchorNode, sel.anchorOffset);
      const offset = rg.toString().length;
      const total = String(block.textContent || '').length;
      return {ok: true, offset, total, atEnd: offset >= total,
              index: Array.from(editor.children).indexOf(block)};
    })()
    """
    return _weixin_eval(page, expr, timeout=20)


def _weixin_paste_image_html(page, html):
    """在当前光标处用 paste 事件插入一段 HTML，返回前后 img 数量。"""
    expr = r"""
    (() => {
      const editor = window.__wxBodyEditor;
      if (!editor) return {ok: false, reason: 'editor_lost'};
      const before = editor.querySelectorAll('img').length;
      const dt = new DataTransfer();
      dt.setData('text/html', __HTML__);
      dt.setData('text/plain', '');
      const ev = new ClipboardEvent('paste', {bubbles: true, cancelable: true, clipboardData: dt});
      const target = document.activeElement && editor.contains(document.activeElement)
        ? document.activeElement : editor;
      let dispatched = false;
      try { dispatched = target.dispatchEvent(ev); } catch (e) {}
      return {ok: true, dispatched, before, after: editor.querySelectorAll('img').length};
    })()
    """.replace("__HTML__", json.dumps(html, ensure_ascii=False))
    return _weixin_eval(page, expr, timeout=25)


WEIXIN_BODY_LAYOUT_EXPR = r"""
(() => {
  const editor = window.__wxBodyEditor;
  if (!editor) return null;
  const layout = [];
  let textIdx = 0;
  Array.from(editor.children).forEach(node => {
    const hasImg = node.querySelector && node.querySelector('img');
    const t = String(node.textContent || '').trim();
    if (hasImg) layout.push({type: 'img', afterParagraph: textIdx});
    else if (t) textIdx += 1;
  });
  return {layout, paragraphs: textIdx, imgCount: editor.querySelectorAll('img').length};
})()
"""


def _weixin_image_anchors(total, count, min_gap=2):
    """算出每张图插在第几段之后，保证两张图之间至少隔 min_gap 段。

    说明:
        只按 round(N*(i+1)/(k+1)) 平分会出现相邻锚点。7 段 3 张图算出来是 2/4/5，
        第 2、3 张图中间只隔第 5 段一段正文，看起来就是「后两张图放一块了」。
        这里按最小间隔往后推，7 段 3 张图变成 2/4/6。推不下去（超过 total-1）就少插一张，
        宁可少一张也不要两张挤在一起。

    参数:
        total: 正文文字段落数。
        count: 待插入图片数。
        min_gap: 相邻两张图之间至少隔几段正文。

    返回值:
        list[int]，升序的段落序号（1 基），长度可能小于 count。
    """
    anchors = []
    for index in range(count):
        anchor = int(total * (index + 1) / (count + 1) + 0.5)
        anchor = max(1, anchor)
        if anchors and anchor < anchors[-1] + min_gap:
            anchor = anchors[-1] + min_gap
        if anchor > total - 1:
            break
        anchors.append(anchor)
    return anchors


def insert_weixin_body_material_images(page, article, risk_level="balanced"):
    """把绑定素材作为正文插图插入，按段落均匀分布。

    说明:
        位置控制踩了两轮才对，两个坑都记在这儿：

        1. 不能用 insertAdjacentHTML 直接改 DOM。ProseMirror 的 doc state 里没有这些节点，
           它下一次 reconcile 会按自己的 state 重画，外来节点全被挤到文末——代码写的是
           「插在第 1 段之后」，实测三张图都落在第 7 段（最后一段）之后。
        2. 改走 paste 事件后位置还是不对，因为「设 DOM selection」和「dispatch paste」
           在同一个同步 JS 里跑完了，PM 还没来得及从 DOM 同步自己的内部 selection，
           于是仍然插在它以为的光标处（正文打完后光标在文末）。
           所以光标必须用**真实鼠标点击**放过去（CDP 事件，独立的 CDP 往返 = 独立的任务，
           PM 有机会同步），再单独发一次 paste。

    参数:
        page: 页面句柄。
        article: dict，需要 body_materials。
        risk_level: 风控等级。

    返回值:
        dict，含 inserted/expected、steps（每张图的锚点段和结果）、layout（复查每张图落在第几段之后）。
    """
    materials = article.get("body_materials") or []
    if not materials:
        return {"ok": True, "skipped": True, "reason": "no_body_materials", "count": 0}
    images = []
    for asset in materials[:3]:
        try:
            images.append({
                "id": asset.get("id"),
                "title": asset.get("title") or "正文插图",
                "src": material_asset_to_data_url(asset),
            })
        except Exception as exc:
            app_log("warn", "weixin.body_material_prepare_failed", asset_id=asset.get("id"), error=str(exc))
    if not images:
        return {"ok": False, "skipped": True, "reason": "no_readable_body_materials", "count": 0}

    base = _weixin_eval(page, WEIXIN_BODY_EDITOR_EXPR, timeout=25)
    if not base:
        return {"ok": False, "reason": "editor_not_found", "count": 0}
    total = int(base.get("paragraphs") or 0)
    if total < 2:
        return {"ok": False, "reason": "too_few_paragraphs", "paragraphs": total, "count": 0}

    anchors = _weixin_image_anchors(total, len(images))
    if not anchors:
        return {"ok": False, "reason": "too_few_paragraphs", "paragraphs": total, "count": 0}
    if len(anchors) < len(images):
        app_log("info", "weixin.body_material_trimmed", paragraphs=total,
                requested=len(images), placed=len(anchors))
        images = images[:len(anchors)]

    steps = []
    for index, img in enumerate(images):
        anchor = anchors[index]
        caret = None
        target = None
        # 点两次的机会：第一次点完如果光标不在段末（说明点到了中间某一行），
        # 重新量一次坐标再点。光标不在段末就贴图，段落会被从中间劈开。
        for attempt in range(2):
            target = _weixin_body_caret_target(page, anchor)
            if not target or target.get("missing") or target.get("x") is None:
                break
            human_chrome_click(page, target["x"], target["y"], risk_level)
            for key_type in ("keyDown", "keyUp"):
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                    "type": key_type, "key": "End", "code": "End",
                    "windowsVirtualKeyCode": 35, "nativeVirtualKeyCode": 35,
                }, timeout=10)
            human_pause(risk_level, "hover_pause")
            caret = _weixin_caret_state(page) or {}
            if caret.get("atEnd"):
                break
        if not target or target.get("missing") or target.get("x") is None:
            steps.append({"index": index, "anchor": anchor, "error": "找不到锚点段落", "state": target})
            continue
        alt = re.sub(r"[<>\"']", "", str(img.get("title") or "正文插图"))
        html = '<p style="text-align:center;"><img src="%s" alt="%s"></p>' % (img["src"], alt)
        pasted = _weixin_paste_image_html(page, html) or {}
        step = {"index": index, "anchor": anchor, "totalParagraphs": total,
                "preview": target.get("preview"),
                "caretAtEnd": (caret or {}).get("atEnd"),
                "caretOffset": (caret or {}).get("offset"), "caretTotal": (caret or {}).get("total"),
                "before": pasted.get("before"), "after": pasted.get("after"), "via": "paste"}
        if (pasted.get("after") or 0) <= (pasted.get("before") or 0):
            step["via"] = "paste_no_effect"
        steps.append(step)
        human_pause(risk_level, "step_pause")

    final = _weixin_eval(page, WEIXIN_BODY_LAYOUT_EXPR, timeout=20) or {}
    layout = final.get("layout") or []
    result = {
        "ok": len(layout) >= len(images),
        "inserted": len(layout),
        "expected": len(images),
        "paragraphs": final.get("paragraphs"),
        "steps": steps,
        "layout": layout,
        "editor": base.get("editor"),
    }
    if result["ok"]:
        app_log("info", "weixin.body_material_inserted", result=result,
                asset_ids=[img.get("id") for img in images])
    else:
        app_log("warn", "weixin.body_material_insert_failed", result=result,
                asset_ids=[img.get("id") for img in images])
    return result


def _normalize_weixin_body_text(text):
    """公众号正文文本归一化：去掉空行，段落之间靠段后距撑开而不是靠空段落。

    说明:
        原来正文里的空行会在编辑器里变成一个个空段落（section），每个空段落自带
        一行行高 + 24px 段后距，两段正文之间被撑到 70 多像素，看着就是「间距太大」。
        这里把空行删掉，段间距交给工具栏的「段后距」统一控制。
    """
    lines = [line.strip() for line in str(text or "").replace("\r\n", "\n").split("\n")]
    return "\n".join([line for line in lines if line])


def _weixin_toolbar_control(page, control):
    """定位工具栏某个 edui 控件（下拉箭头优先）的点击坐标。"""
    expr = r"""
    (() => {
      const el = document.querySelector('.__CTL__');
      if (!el) return null;
      const arrow = el.querySelector('.edui-arrow') || el;
      const r = arrow.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2),
              cls: String(el.className || '').slice(0, 80)};
    })()
    """.replace("__CTL__", control)
    return _weixin_eval(page, expr, timeout=20)


def _weixin_toolbar_menu_item(page, pattern):
    """在已展开的 edui 弹层里找文字精确匹配的菜单项。

    说明:
        edui 的菜单项是层层嵌套的 div，同一个文字会在三四层上都命中，
        所以取面积最小的那一层（最里面的真实条目）再点。
    """
    expr = r"""
    (() => {
      const vis = el => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 8 && r.height > 8 && s.display !== 'none' &&
          s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.1;
      };
      const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\s+/g, ' ');
      const re = __PATTERN__;
      let best = null;
      Array.from(document.querySelectorAll('.edui-popup')).filter(vis).forEach(popup => {
        Array.from(popup.querySelectorAll('*')).forEach(el => {
          if (!vis(el)) return;
          const t = txt(el);
          if (!t || t.length > 12 || !re.test(t)) return;
          const r = el.getBoundingClientRect();
          if (r.height > 44 || r.width > 240) return;
          const area = r.width * r.height;
          if (!best || area < best.area) {
            best = {text: t, area, cls: String(el.className || '').slice(0, 60),
                    x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
          }
        });
      });
      return best;
    })()
    """.replace("__PATTERN__", pattern)
    return _weixin_eval(page, expr, timeout=20)


def apply_weixin_toolbar_option(page, control, pattern, label, risk_level="balanced"):
    """展开工具栏控件的下拉菜单并点掉指定选项（行距 / 段后距 / 字间距等）。"""
    ctl = _weixin_toolbar_control(page, control)
    if not ctl:
        return {"ok": False, "label": label, "reason": "control_not_found", "control": control}
    human_chrome_click(page, ctl["x"], ctl["y"], risk_level)
    human_pause(risk_level, "hover_pause")
    item = None
    for _ in range(10):
        item = _weixin_toolbar_menu_item(page, pattern)
        if item:
            break
        time.sleep(0.3)
    if not item:
        send_chrome_key(page, "Escape", code="Escape")
        return {"ok": False, "label": label, "reason": "option_not_found", "control": control}
    human_chrome_click(page, item["x"], item["y"], risk_level)
    human_pause(risk_level, "hover_pause")
    return {"ok": True, "label": label, "control": control, "picked": item.get("text")}


WEIXIN_BODY_STYLE_EXPR = r"""
(() => {
  const editor = document.querySelector('#ueditor_0 .ProseMirror') ||
    document.querySelector('.ProseMirror');
  if (!editor) return null;
  const blocks = Array.from(editor.children);
  const text = blocks.filter(el => String(el.textContent || '').trim() && !el.querySelector('img'));
  const empty = blocks.filter(el => !String(el.textContent || '').trim() && !el.querySelector('img'));
  const probe = text[0];
  if (!probe) return {paragraphs: 0, emptyBlocks: empty.length};
  const cs = getComputedStyle(probe);
  // 字间距是写在最里层的 span[textstyle] 上的，读段落节点只会看到平台基础 CSS 的 0.578px
  const leaf = probe.querySelector('span[textstyle], span span') || probe;
  const leafCs = getComputedStyle(leaf);
  // 点击点必须在视口内：正文很长，editor.top 常常是负值（实测 -1544），
  // 拿它直接点等于没点，全选也就不会发生。所以先把首段滚进视口再取它的中心。
  try { probe.scrollIntoView({block: 'center'}); } catch (e) {}
  const pr = probe.getBoundingClientRect();
  const point = {x: Math.round(pr.left + Math.min(pr.width / 2, 200)),
                 y: Math.round(Math.max(80, Math.min(window.innerHeight - 80, pr.top + pr.height / 2)))};
  return {paragraphs: text.length, emptyBlocks: empty.length,
          fontSize: cs.fontSize, lineHeight: cs.lineHeight,
          marginTop: cs.marginTop, marginBottom: cs.marginBottom,
          letterSpacing: leafCs.letterSpacing, textAlign: cs.textAlign,
          rect: point};
})()
"""


def format_weixin_body(page, risk_level="balanced"):
    """全选正文后用编辑器自带工具栏统一排版：段后距变小、行距放宽、字间距微调。

    说明:
        走工具栏（edui-for-rowspacingbottom / lineheight / letterspacing）而不是直接改 DOM
        style，是因为正文是 ProseMirror，DOM 改动不在它的 state 里，下一次 reconcile 会被抹掉；
        工具栏是平台自己的命令通道，改完的样式才算数。

    返回值:
        dict，含 before/after 的实测样式（computed style）和每一项的点击结果。
    """
    before = _weixin_eval(page, WEIXIN_BODY_STYLE_EXPR, timeout=25)
    if not before or not before.get("rect"):
        return {"ok": False, "reason": "body_not_found", "before": before}
    human_chrome_click(page, before["rect"]["x"], before["rect"]["y"], risk_level)
    human_pause(risk_level, "hover_pause")
    send_chrome_key(page, "a", code="KeyA", modifiers=2)
    human_pause(risk_level, "hover_pause")
    selection = _weixin_eval(page, r"""
    (() => {
      const sel = window.getSelection();
      const editor = document.querySelector('#ueditor_0 .ProseMirror') || document.querySelector('.ProseMirror');
      return {length: sel ? String(sel.toString() || '').length : 0,
              inEditor: !!(sel && sel.anchorNode && editor && editor.contains(sel.anchorNode))};
    })()
    """, timeout=20) or {}
    if not selection.get("inEditor") or (selection.get("length") or 0) < 50:
        return {"ok": False, "reason": "select_all_failed", "selection": selection, "before": before}
    steps = [
        apply_weixin_toolbar_option(page, "edui-for-rowspacingbottom", "/^16$/", "段后距 16", risk_level),
        apply_weixin_toolbar_option(page, "edui-for-lineheight", "/^1\\.75$/", "行距 1.75", risk_level),
        apply_weixin_toolbar_option(page, "edui-for-letterspacing", "/^0\\.5$/", "字间距 0.5", risk_level),
    ]
    after = _weixin_eval(page, WEIXIN_BODY_STYLE_EXPR, timeout=25) or {}
    changed = bool(after) and (after.get("marginBottom") != before.get("marginBottom")
                               or after.get("lineHeight") != before.get("lineHeight"))
    result = {"ok": all(s.get("ok") for s in steps) and changed,
              "changed": changed, "steps": steps, "before": before, "after": after}
    app_log("info" if result["ok"] else "warn", "weixin.body_formatted", result=result)
    return result


WEIXIN_POPUP_LOCATE_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\s+/g, ' ');
  const vis = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' &&
      s.visibility !== 'hidden' && s.opacity !== '0';
  };
  // 只关「新功能引导」这类纯告知弹窗；业务弹窗（发布确认、选择封面、原创声明…）绝不能碰
  const SKIP = /发布|群发|发表|定时|选择封面|封面预览|原创|赞赏|付费|留言|删除|退出|扫码|二维码/;
  const BTN = /^(我知道了|知道了|好的|开始使用|立即体验|下次再说|以后再说|跳过|不再提示|不再显示|收下)$/;
  const dialogs = Array.from(document.querySelectorAll(
    '.weui-desktop-dialog__wrp, .education-dialog, [role="dialog"],' +
    '[class*="guide"], [class*="onboard"], [class*="newbie"], [class*="education"]'
  )).filter(vis);
  for (const dlg of dialogs) {
    const t = txt(dlg);
    if (!t || SKIP.test(t)) continue;
    // 取最内层、真正是按钮的那个节点：外层 wrapper 的文案也一样，点它没用
    const btns = Array.from(dlg.querySelectorAll('button,a,[role="button"],span,div'))
      .filter(vis).filter(b => BTN.test(txt(b)));
    if (!btns.length) continue;
    // 容器文案跟按钮文案基本一样，说明这货本身就是按钮区（如 education-dialog__footer），
    // 不是弹窗容器；当成弹窗会导致弹窗关掉后还反复"命中"、白点几次
    if (btns.some(b => txt(b).length + 4 >= t.length)) continue;
    btns.sort((a, b) => {
      const rank = el => (el.tagName === 'BUTTON' ? 0 : el.getAttribute('role') === 'button' ? 1 : 2);
      return rank(a) - rank(b) || a.getBoundingClientRect().width - b.getBoundingClientRect().width;
    });
    const btn = btns[0];
    try { btn.scrollIntoView({block: 'center', inline: 'center'}); } catch (e) {}
    const r = btn.getBoundingClientRect();
    return {
      text: txt(btn), tag: btn.tagName,
      cls: String(btn.className || '').slice(0, 70),
      dialog: t.slice(0, 80),
      x: r.left + r.width / 2, y: r.top + r.height / 2,
    };
  }
  return null;
})()
"""

WEIXIN_POPUP_SETTLE_EXPR = r"""
(() => {
  const txt = el => String((el.innerText || el.textContent || '') || '').trim().replace(/\s+/g, ' ');
  const SKIP = /发布|群发|发表|定时|选择封面|封面预览|原创|赞赏|付费|留言|删除|退出|扫码|二维码/;
  // 点掉「我知道了」之后，微信这个弹窗要走一段 fade-leave 离场动画：
  // 容器变成 opacity:0 但 display 还是 block，且照样铺满全屏 —— 期间 elementFromPoint
  // 命中的仍然是 .education-dialog__body，所有点击继续被吃掉。
  // 所以对「已经 opacity≈0（=逻辑上已关闭）」的容器直接 display:none，别等动画。
  const forced = [];
  const blocking = [];
  const nodes = Array.from(document.querySelectorAll('.weui-desktop-dialog__wrp, .weui-desktop-mask'));
  for (const el of nodes) {
    const s = getComputedStyle(el);
    if (s.display === 'none') continue;
    const r = el.getBoundingClientRect();
    if (r.width < 200 || r.height < 200) continue;
    const t = txt(el);
    if (t && SKIP.test(t)) continue;
    if (parseFloat(s.opacity || '1') > 0.05) {
      blocking.push({cls: String(el.className || '').slice(0, 60), text: t.slice(0, 50)});
      continue;
    }
    el.style.display = 'none';
    forced.push(String(el.className || '').slice(0, 60));
  }
  return {forcedHidden: forced, stillBlocking: blocking};
})()
"""


def dismiss_weixin_popups(page, risk_level="balanced", passes=4):
    """点掉公众号后台的新功能引导弹窗，并清掉赖着不走的遮罩。

    说明:
        进编辑器时微信经常弹「支持添加话题卡片…我知道了」这类 education-dialog，
        z-index 5000 且带一层全屏 weui-desktop-mask。遮罩会把后面所有点击全部吃掉——
        标题、作者、正文一个都点不进去，但报错却长得像「字段定位到了、内容是空的」，
        很难往弹窗上联想。所以进页面后先无条件清一遍。

        两个实测踩过的点：
        1. 必须用 CDP 真实鼠标点击（human_chrome_click）。JS 里 dispatchEvent 合成的 click
           对 WeUI 这个弹窗完全无效，连点 4 轮弹窗和遮罩都还在原地。所以 JS 只负责定位坐标。
        2. 点完之后弹窗走 fade-leave 离场动画，容器 opacity 归 0 但 display 还是 block、
           照样铺满全屏，这期间点击仍然被吃。所以补一步把这些已经逻辑关闭的容器直接
           display:none，不等动画。

        只点白名单文案（我知道了/知道了/跳过/不再提示…）的纯告知弹窗；文案里带
        发布/群发/选择封面/原创/赞赏/付费/删除/扫码 的业务弹窗一律不碰。

    参数:
        page: 页面句柄。
        risk_level: 风控等级，控制点击节奏。
        passes: 最多清几轮（弹窗可能一个接一个）。

    返回值:
        dict，含 closed（点掉几个）、hits（点掉了什么）、settle（离场残留清理结果）。
    """
    hits = []
    for _ in range(max(1, passes)):
        found = _weixin_eval(page, WEIXIN_POPUP_LOCATE_EXPR, timeout=15)
        if not found:
            break
        human_chrome_click(page, found["x"], found["y"], risk_level)
        hits.append({k: found.get(k) for k in ("text", "tag", "cls", "dialog")})
        human_pause(risk_level, "hover_pause")
    settle = {}
    for _ in range(6):
        settle = _weixin_eval(page, WEIXIN_POPUP_SETTLE_EXPR, timeout=15) or {}
        if not settle.get("stillBlocking"):
            break
        time.sleep(0.5)
    if hits or settle.get("forcedHidden") or settle.get("stillBlocking"):
        app_log("info", "weixin.popup_dismissed", closed=len(hits), hits=hits, settle=settle)
    return {"closed": len(hits), "hits": hits, "settle": settle}




def _weixin_assert_page_clear(page, risk_level="balanced", stage="编辑页"):
    """进编辑页后先清一遍弹窗；若还有关不掉的弹窗遮着，立刻报一句能看懂的错。

    背景（2026-09-25 实测）: 发帖专用 Chrome 里残留着一个 9/8 的旧编辑页，上面还开着
    「AI 配图」弹窗。重试时被驱动到那个页面，标题/作者都点不进去，最后抛出来的却是
    「作者下拉框中未找到选项: 回龙观老六」—— 看着像账号里没有这个作者，其实是被遮罩挡住。
    这里把关不掉的弹窗直接翻成人话，别让它伪装成字段定位/配置问题。

    注意: dismiss_weixin_popups 只会点「我知道了」这类纯告知弹窗，业务弹窗（AI 配图、
    选择封面…）它按设计不碰。所以这里报出来的都是「不该在此时出现的残留弹窗」。
    """
    result = dismiss_weixin_popups(page, risk_level=risk_level)
    still = (result.get("settle") or {}).get("stillBlocking") or []
    if still:
        texts = []
        for item in still:
            text = str((item or {}).get("text") or (item or {}).get("cls") or "").strip()
            if text:
                texts.append(text)
        detail = "；".join(texts)[:200]
        app_log("error", "weixin.page_blocked_by_dialog", stage=stage, blocking=still)
        raise RuntimeError(
            "%s 上还有没关掉的弹窗挡住操作（%s）—— 多半是发帖专用 Chrome 里残留的旧页面，"
            "关掉多余的微信公众号标签页后重试" % (stage, detail or "未知弹窗"))
    return result


def fill_weixin_article(article, risk_level="balanced"):
    """
    以真人节奏写入微信公众号文章：标题、作者、正文、摘要、封面 AI 配图；失败时使用 DOM 兜底写入。

    参数:
        article: dict，包含 title/content。
        risk_level: 风控等级。

    返回值:
        dict，包含定位、输入和校验结果。

    异常:
        RuntimeError: 写入或校验失败时抛出。
    """
    if not article.get("title") or not article.get("content"):
        raise RuntimeError("微信公众号文章标题和正文不能为空")
    publish_config = get_publish_config("weixin")
    paid_mode = publish_config.get("paid_mode") or "paid"
    paid_enabled = paid_mode == "paid"
    article["author"] = (article.get("author") or DEFAULT_WEIXIN_AUTHOR).strip() or DEFAULT_WEIXIN_AUTHOR
    article["content"] = _normalize_weixin_body_text(article.get("content"))
    assert_not_political_content(article, "微信公众号文章发布")
    page = wait_for_weixin_article_editor(timeout=120, risk_level=risk_level)
    _weixin_assert_page_clear(page, risk_level=risk_level, stage="写入编辑页")
    fields = locate_and_clear_weixin_fields(page)
    app_log("info", "weixin.fields_located", fields=fields.get("debug"), title=fields.get("title"), content=fields.get("content"))
    human_chrome_click(page, fields["title"]["x"], fields["title"]["y"], risk_level)
    human_insert_text(page, article["title"], risk_level)
    human_pause(risk_level, "step_pause")
    author_result = select_weixin_author_dropdown(page, article["author"], risk_level=risk_level)
    human_chrome_click(page, fields["content"]["x"], fields["content"]["y"], risk_level)
    human_insert_text(page, article["content"], risk_level)
    human_pause(risk_level, "step_pause")
    verify = verify_weixin_article(page)
    expected_content_len = len(re.sub(r"\s+", "", article.get("content", "")))
    if verify.get("title") != article["title"] or verify.get("contentLength", 0) < min(50, expected_content_len):
        app_log("warn", "weixin.human_input_verify_failed", verify=verify)
        fallback = set_weixin_article_via_dom(page, article)
        human_pause(risk_level, "step_pause")
        verify = verify_weixin_article(page)
        if verify.get("title") != article["title"] or verify.get("contentLength", 0) < min(50, expected_content_len):
            raise RuntimeError("微信公众号文章写入后校验失败: " + json.dumps(verify, ensure_ascii=False))
        body_material_result = insert_weixin_body_material_images(page, article, risk_level=risk_level)
        format_result = format_weixin_body(page, risk_level=risk_level)
        summary_result = fill_weixin_summary_field(page, article, risk_level=risk_level)
        image_result = select_weixin_cover_image(article, risk_level=risk_level)
        original_result = declare_weixin_original(page, risk_level=risk_level)
        reward_result = configure_weixin_reward(page, risk_level=risk_level)
        if paid_enabled:
            paid_result = configure_weixin_paid_gift(page, risk_level=risk_level)
        else:
            paid_result = configure_weixin_paid_disabled(page, risk_level=risk_level)
        claim_source_result = select_weixin_claim_source_ai(page, risk_level=risk_level)
        return {
            "ok": True,
            "mode": "dom_fallback",
            "fields": fields,
            "author_result": author_result,
            "fallback": fallback,
            "verify": verify,
            "body_material_result": body_material_result,
            "format_result": format_result,
            "summary_result": summary_result,
            "image_result": image_result,
            "original_result": original_result,
            "reward_result": reward_result,
            "paid_result": paid_result,
            "paid_mode": paid_mode,
            "claim_source_result": claim_source_result,
        }
    body_material_result = insert_weixin_body_material_images(page, article, risk_level=risk_level)
    format_result = format_weixin_body(page, risk_level=risk_level)
    summary_result = fill_weixin_summary_field(page, article, risk_level=risk_level)
    image_result = select_weixin_cover_image(article, risk_level=risk_level)
    original_result = declare_weixin_original(page, risk_level=risk_level)
    reward_result = configure_weixin_reward(page, risk_level=risk_level)
    if paid_enabled:
        paid_result = configure_weixin_paid_gift(page, risk_level=risk_level)
    else:
        paid_result = configure_weixin_paid_disabled(page, risk_level=risk_level)
    claim_source_result = select_weixin_claim_source_ai(page, risk_level=risk_level)
    return {
        "ok": True,
        "mode": "human_input",
        "fields": fields,
        "author_result": author_result,
        "verify": verify,
        "body_material_result": body_material_result,
        "format_result": format_result,
        "summary_result": summary_result,
        "image_result": image_result,
        "original_result": original_result,
        "reward_result": reward_result,
        "paid_result": paid_result,
        "paid_mode": paid_mode,
        "claim_source_result": claim_source_result,
    }


def click_weixin_submit_button(action="publish", confirm=True, risk_level="balanced"):
    """
    点击微信公众号编辑器的保存草稿或发布按钮。

    参数:
        action: publish 或 draft。
        confirm: 是否尝试点击后续确认按钮。
        risk_level: 风控等级。

    返回值:
        dict，点击结果；若需要人工扫码/确认，会返回 manual_required=True。

    异常:
        RuntimeError: 找不到提交按钮或 CDP 失败时抛出。
    """
    page = wait_for_weixin_article_editor(timeout=30, risk_level=risk_level)
    if action == "draft":
        candidates = ["保存为草稿", "保存草稿", "保存"]
    else:
        candidates = ["发布", "发表", "群发"]
    click = click_weixin_text(candidates, page, risk_level)
    human_pause(risk_level, "step_pause")
    confirm_result = None
    confirm_error = None
    if confirm:
        if action == "publish":
            try:
                confirm_result = click_weixin_publish_confirm_dialog(page, risk_level=risk_level, timeout=30)
            except RuntimeError as exc:
                confirm_error = str(exc)
                app_log("warn", "weixin.publish_confirm_dialog_not_found", error=confirm_error)
        if not confirm_result:
            fallback_groups = (["确定", "确认", "继续"], ["我知道了", "同意"]) if action == "publish" else (["确定", "确认", "继续", "发布"], ["我知道了", "同意"])
            for confirm_candidates in fallback_groups:
                try:
                    confirm_result = click_weixin_text(confirm_candidates, page, risk_level)
                    human_pause(risk_level, "step_pause")
                    break
                except RuntimeError:
                    pass
    state = _probe_weixin_page(page)
    texts = " ".join(state.get("shortTexts") or [])
    manual_required = bool(re.search(r"扫码|二维码|管理员|验证|确认群发|微信扫一扫", texts))
    publish_confirmed = action != "publish" or not confirm or bool(confirm_result)
    return {
        "ok": (not manual_required) and publish_confirmed,
        "action": action,
        "click": click,
        "confirm": confirm_result,
        "confirm_error": confirm_error,
        "manual_required": manual_required,
        "page_url": state.get("url") or page.get("url"),
        "page_texts": (state.get("shortTexts") or [])[:30],
        "qps_limit": POST_QPS_LIMIT,
    }


def publish_weixin_article(article, action="publish", risk_level="balanced"):
    """
    完整执行微信公众号文章发布流程：打开后台、进入图文编辑器、填稿、提交。

    参数:
        article: dict，包含 title/content。
        action: publish 或 draft。
        risk_level: 风控等级。

    返回值:
        dict，包含打开、填稿、提交结果。

    异常:
        RuntimeError: 任一关键步骤失败时抛出。
    """
    article["author"] = (article.get("author") or DEFAULT_WEIXIN_AUTHOR).strip() or DEFAULT_WEIXIN_AUTHOR
    assert_not_political_content(article, "微信公众号文章发布")
    paid_mode = get_publish_config("weixin").get("paid_mode") or "paid"
    app_log("info", "weixin.publish_start", title=article.get("title"), action=action, risk_level=risk_level, paid_mode=paid_mode)
    open_result = open_publish_page("weixin")
    human_pause(risk_level, "step_pause")
    editor_page = wait_for_weixin_article_editor(timeout=150, risk_level=risk_level)
    app_log("info", "weixin.editor_ready", url=editor_page.get("url"))
    _weixin_assert_page_clear(editor_page, risk_level=risk_level, stage="发布编辑页")
    fill_result = fill_weixin_article(article, risk_level=risk_level)
    app_log("info", "weixin.fill_ok", mode=fill_result.get("mode"), verify=fill_result.get("verify"))
    preview_result = None
    if action == "publish" and paid_mode == "paid":
        preview_result = set_weixin_paid_preview_first_paragraph(editor_page, risk_level=risk_level)
        app_log("info", "weixin.preview_percent_ok", result=preview_result)
    submit_result = click_weixin_submit_button(action=action, confirm=True, risk_level=risk_level)
    if submit_result.get("manual_required"):
        app_log("warn", "weixin.manual_required", state=submit_result)
    else:
        app_log("info", "weixin.submit_ok", state=submit_result)

    # 关键一步：只有「发表」才需要回读校验。
    # submit_result.ok 只证明确认弹窗点到了，不能证明文章离开了草稿箱；
    # 核对不上就抛错，让上层退回待发、当天内自动重试（而不是记一条假的 success）。
    # manual_required 的情形已经在等人工扫码/管理员确认，这时去核对必然是「没发出去」，
    # 会把人工介入的稿子反复退回重试 —— 所以那种情况跳过校验。
    verify_result = None
    land_result = None
    if action == "publish" and not submit_result.get("manual_required"):
        # 先等平台把这次提交吃下去（弹窗关掉 / 出现成功信号），再静置几秒。
        # 这一步不能省：点击只是把事件发出去，公众号发表是编辑页里的异步提交，
        # 立刻跳转去核对「发表记录」会把在途提交掐断 —— 稿子就变成草稿了。
        landed, land_detail = wait_weixin_publish_landed(editor_page)
        land_result = {"landed": landed, "detail": land_detail}
        if not landed:
            app_log("error", "weixin.publish_not_landed", detail=land_detail)
            raise RuntimeError("点了发表但平台没接受这次提交（%s）—— 稿子可能还在草稿箱，"
                               "按发布失败处理，稍后自动重试" % land_detail)
        app_log("info", "weixin.publish_landed", detail=land_detail)
        time.sleep(WEIXIN_PUBLISH_GRACE)
        # 回读**另开一个标签页**，绝不导航正在发布的编辑页
        verified, verify_detail = verify_weixin_published(article.get("title"))
        verify_result = {"ok": verified, "detail": verify_detail}
        if not verified:
            app_log("error", "weixin.verify_failed", title=article.get("title"),
                    detail=verify_detail)
            raise RuntimeError(
                "已点击发表，但公众号「发表记录」里没有这篇文章（%s）—— 可能只写进了草稿箱，"
                "按发布失败处理，稍后自动重试" % verify_detail)
        app_log("info", "weixin.verify_ok", detail=verify_detail)

    return {
        "ok": submit_result.get("ok"),
        "open_result": open_result,
        "fill_result": fill_result,
        "preview_result": preview_result,
        "submit_result": submit_result,
        "land_result": land_result,
        "verify_result": verify_result,
    }
