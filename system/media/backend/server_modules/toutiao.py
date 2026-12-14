# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def _list_toutiao_pages():
    """获取所有今日头条创作平台标签页，编辑页优先。"""
    pages = [p for p in get_chrome_pages() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    pages = [p for p in pages if "mp.toutiao.com" in p.get("url", "")]

    def sort_key(p):
        url = p.get("url", "")
        if "publish" in url or "graphic" in url or "article" in url:
            return 0
        if "profile" in url or "creator" in url:
            return 1
        return 2

    pages.sort(key=sort_key)
    return pages


def _toutiao_eval(page, expression, timeout=30, await_promise=True):
    """执行今日头条创作平台页面 JS，并取 Runtime.evaluate 的 value。"""
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": await_promise,
    }, timeout=timeout)
    return result.get("result", {}).get("result", {}).get("value")


def _probe_toutiao_page(page):
    """探测今日头条创作平台页面状态。"""
    try:
        return _toutiao_eval(page, """
        (() => {
          const visible = el => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
              s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
          };
          const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
          const shortTexts = Array.from(new Set(Array.from(document.querySelectorAll('button,a,span,div,li,p,[role="button"]')).map(el => {
            if (!visible(el)) return '';
            const t = textOf(el);
            if (!t || t.length > 28) return '';
            return t;
          }).filter(Boolean))).slice(0, 80);
          const titleInputs = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).filter(el => {
            if (!visible(el)) return false;
            const r = el.getBoundingClientRect();
            const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || ''].join(' ');
            return /标题|title/i.test(desc) || (r.top > 80 && r.top < 300 && r.width > 260 && r.height < 120);
          });
          const editableCount = Array.from(document.querySelectorAll('[contenteditable="true"],textarea')).filter(visible).length;
          const iframeCount = document.querySelectorAll('iframe').length;
          const pageText = shortTexts.join(' ');
          const publishEditorByUrl = /profile_v4\\/graphic\\/publish|publish|graphic|article/.test(location.href) &&
            /展示封面|发文设置|作品声明|预览并发布|保存草稿|请输入正文|请输入文章标题/.test(pageText);
          return {
            ready: document.readyState,
            url: location.href,
            title: document.title,
            needsLogin: /扫码登录|手机号登录|验证码登录|短信登录|账号登录|请先登录|立即登录|登录后可|登录后查看/.test(pageText) || /(passport|\\/login|auth\\/login)/.test(location.href),
            hasEditor: (titleInputs.length > 0 && (editableCount > 0 || iframeCount > 0 || /publish|graphic|article/.test(location.href))) || publishEditorByUrl,
            hasPublishEntry: shortTexts.some(t => /^(发布文章|发文章|写文章|文章|图文)$/.test(t)),
            shortTexts,
            titleInputCount: titleInputs.length,
            editableCount,
            iframeCount,
          };
        })()
        """, timeout=20) or {}
    except Exception as exc:
        return {"error": str(exc), "url": page.get("url")}


def click_toutiao_text(texts, page=None, risk_level="balanced"):
    """在今日头条创作平台点击一组候选文本中的最佳匹配项。"""
    if page is None:
        pages = _list_toutiao_pages()
        if not pages:
            raise RuntimeError("没有可控制的今日头条创作平台页面")
        page = pages[0]
    expression = """
    (() => {
      const targets = __TARGETS__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,li,p,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!t || t.length > 36) return null;
        let score = 0;
        let exact = false;
        for (const target of targets) {
          if (t === target) exact = true;
          if (t === target) score = Math.max(score, 180);
          else if (t.indexOf(target) !== -1) score = Math.max(score, 90);
        }
        if (!score) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        if (exact) score += 80;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || getComputedStyle(el).cursor === 'pointer') score += 45;
        if (/primary|button|btn|publish|submit/i.test(cls)) score += 35;
        if (/文章|图文|发布/.test(t)) score += 25;
        if (/草稿|取消|删除/.test(t) && !targets.includes(t)) score -= 120;
        if (r.top < 60) score -= 15;
        return {el, text:t, cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.top - b.top);
      const hit = hits[0];
      if (!hit) return null;
      try {
        const r = hit.el.getBoundingClientRect();
        if (r.top < 80 || r.bottom > window.innerHeight - 80 || r.left < 0 || r.right > window.innerWidth) {
          hit.el.scrollIntoView({block:'center', inline:'center'});
        }
      } catch (_) {}
      const r = hit.el.getBoundingClientRect();
      return {text:hit.text, cls:hit.cls, score:hit.score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
    })()
    """.replace("__TARGETS__", json.dumps(texts, ensure_ascii=False))
    value = _toutiao_eval(page, expression, timeout=20)
    if not value:
        raise RuntimeError("未找到今日头条页面文本入口: " + " / ".join(texts))
    click_result = human_chrome_click(page, value["x"], value["y"], risk_level)
    value.update(click_result)
    return value


def wait_for_toutiao_article_editor(timeout=90, risk_level="balanced"):
    """等待今日头条文章编辑器，必要时点击“文章/发布文章”入口。"""
    deadline = time.time() + timeout
    last_states = []
    clicked_entry = False
    while time.time() < deadline:
        pages = _list_toutiao_pages()
        if not pages:
            time.sleep(0.5)
            continue
        last_states = []
        for page in pages:
            state = _probe_toutiao_page(page)
            state["url"] = state.get("url") or page.get("url")
            last_states.append(state)
            if state.get("hasEditor") and not state.get("needsLogin"):
                time.sleep(1.5)
                return page
            if state.get("needsLogin"):
                continue
            if state.get("hasPublishEntry") and not clicked_entry:
                try:
                    clicked_entry = True
                    click_toutiao_text(["发布文章", "写文章", "发文章", "图文", "文章"], page, risk_level)
                    human_pause(risk_level, "step_pause")
                    break
                except RuntimeError as exc:
                    app_log("warn", "toutiao.entry_click_failed", error=str(exc), state=state)
        time.sleep(0.8)
    raise RuntimeError("等待今日头条文章编辑器超时；请确认已登录并可进入发布文章页。最近状态: " + json.dumps(last_states, ensure_ascii=False)[:700])


def reset_toutiao_editor_scroll(page):
    """复位今日头条编辑页滚动。"""
    return _toutiao_eval(page, """
    (() => {
      try { window.scrollTo(0, 0); } catch (_) {}
      try { document.documentElement.scrollTop = 0; document.body.scrollTop = 0; } catch (_) {}
      const scrollers = Array.from(document.querySelectorAll('main,section,article,div')).filter(el => {
        try {
          const s = getComputedStyle(el);
          return (/(auto|scroll)/.test(s.overflowY) || el.scrollHeight > el.clientHeight + 80) && el.scrollTop > 0;
        } catch (_) { return false; }
      });
      scrollers.forEach(el => { try { el.scrollTop = 0; } catch (_) {} });
      return {ok:true, scrollerCount:scrollers.length, url:location.href};
    })()
    """, timeout=20) or {"ok": False}


def dismiss_toutiao_popups(page, risk_level="balanced", timeout=4):
    """关闭今日头条编辑页里的提示气泡，避免挡住底部控件。"""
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
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        if (!/^(我知道了|知道了|关闭|稍后再说)$/.test(t)) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        let score = 200;
        if (t === '我知道了' || t === '知道了') score += 80;
        if (getComputedStyle(el).cursor === 'pointer' || el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 60;
        if (/dismiss|close|button|btn/i.test(cls)) score += 40;
        return {text:t, cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits[0] || null;
    })()
    """
    deadline = time.time() + timeout
    last_hit = None
    while time.time() < deadline:
        hit = _toutiao_eval(page, expression, timeout=10)
        last_hit = hit
        if not hit:
            time.sleep(0.25)
            continue
        click = human_chrome_click(page, hit["x"], hit["y"], risk_level)
        return {"ok": True, "button": hit, "click": click}
    return {"ok": False, "skipped": True, "button": last_hit}


def select_toutiao_ai_statement(page, risk_level="balanced", timeout=12):
    """滚到设置区并勾选“作品声明”里的“引用AI”。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const checkedOf = el => {
        if (!el) return false;
        const input = el.querySelector && el.querySelector('input[type="checkbox"],input[type="radio"]');
        const cls = String(el.className || '') + ' ' + String((el.querySelector && el.querySelector('[class*="checked"]') || {}).className || '');
        return !!(input && input.checked) || /checked|is-checked|selected|active/.test(cls);
      };
      const labels = Array.from(document.querySelectorAll('label')).filter(el => visible(el) && textOf(el) === '引用AI');
      let exact = labels.find(el => /checkbox|radio|checkbot/i.test(String(el.className || ''))) || labels[0];
      if (!exact) {
        const source = Array.from(document.querySelectorAll('div,section,span')).find(el => visible(el) && /作品声明/.test(textOf(el)) && /引用AI/.test(textOf(el)));
        const nestedLabels = source ? Array.from(source.querySelectorAll('label')).filter(el => visible(el) && textOf(el) === '引用AI') : [];
        exact = nestedLabels.find(el => /checkbox|radio|checkbot/i.test(String(el.className || ''))) || nestedLabels[0];
      }
      if (!exact) return {found:false};
      try { exact.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r = exact.getBoundingClientRect();
      const input = exact.querySelector && exact.querySelector('input[type="checkbox"],input[type="radio"]');
      const mask = exact.querySelector && (exact.querySelector('.byte-checkbox-mask') || exact.querySelector('.byte-radio-mask') || exact.querySelector('[class*="mask"]'));
      const mr = mask ? mask.getBoundingClientRect() : null;
      return {
        found:true,
        alreadySelected: checkedOf(exact),
        text:textOf(exact),
        cls:String(exact.className || '').slice(0,120),
        tag:exact.tagName,
        inputChecked: !!(input && input.checked),
        inputValue: input ? input.value : '',
        x: mr ? mr.left + mr.width / 2 : r.left + Math.min(12, Math.max(8, r.width * 0.22)),
        y: mr ? mr.top + mr.height / 2 : r.top + r.height / 2,
        top:Math.round(r.top),
        left:Math.round(r.left),
        w:Math.round(r.width),
        h:Math.round(r.height)
      };
    })()
    """
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        state = _toutiao_eval(page, expression, timeout=15) or {}
        last_state = state
        if not state.get("found"):
            try:
                _toutiao_eval(page, "(() => { window.scrollTo(0, document.body.scrollHeight); return true; })()", timeout=10)
            except Exception:
                pass
            time.sleep(0.35)
            continue
        if state.get("alreadySelected"):
            return {"ok": True, "selected": True, "already_selected": True, "target": state}
        click = human_chrome_click(page, state["x"], state["y"], risk_level)
        human_pause(risk_level, "step_pause")
        verify = _toutiao_eval(page, expression, timeout=15) or {}
        fallback = None
        if not verify.get("alreadySelected"):
            fallback = _toutiao_eval(page, """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
                  s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
              const labels = Array.from(document.querySelectorAll('label')).filter(el => visible(el) && textOf(el) === '引用AI');
              const label = labels.find(el => /checkbox|radio|checkbot/i.test(String(el.className || ''))) || labels[0];
              if (!label) return {ok:false, reason:'not_found'};
              const input = label.querySelector('input[type="checkbox"],input[type="radio"]');
              if (input && input.checked) return {ok:true, already:true, checked:true};
              try { label.click(); } catch (_) {}
              try {
                if (input && !input.checked) {
                  input.click();
                  input.dispatchEvent(new Event('input', {bubbles:true}));
                  input.dispatchEvent(new Event('change', {bubbles:true}));
                }
              } catch (_) {}
              return {ok:!!(input && input.checked), checked:!!(input && input.checked), cls:String(label.className || ''), inputValue:input ? input.value : ''};
            })()
            """, timeout=15) or {}
            human_pause(risk_level, "step_pause")
            verify = _toutiao_eval(page, expression, timeout=15) or {}
        return {
            "ok": bool(verify.get("alreadySelected")),
            "selected": bool(verify.get("alreadySelected")),
            "already_selected": False,
            "target": state,
            "click": click,
            "fallback": fallback,
            "verify": verify,
        }
    return {"ok": False, "skipped": True, "state": last_state}


def select_toutiao_first_publish(page, risk_level="balanced", timeout=12):
    """滚到设置区并勾选“声明首发”右侧的“头条首发”。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const checkedOf = el => {
        if (!el) return false;
        const input = el.querySelector && el.querySelector('input[type="checkbox"],input[type="radio"]');
        const checkedNode = el.querySelector && el.querySelector('[class*="checked"],[class*="selected"],[class*="active"]');
        const cls = String(el.className || '') + ' ' + String((checkedNode && checkedNode.className) || '');
        return !!(input && input.checked) || /checked|is-checked|selected|active/.test(cls);
      };
      const cells = Array.from(document.querySelectorAll('.pgc-edit-cell,.edit-cell,div,section')).filter(el => {
        if (!visible(el)) return false;
        const t = textOf(el);
        return /声明首发/.test(t) && /头条首发/.test(t);
      }).map(el => {
        const r = el.getBoundingClientRect();
        let score = 0;
        if (/pgc-edit-cell|edit-cell/.test(String(el.className || ''))) score += 160;
        if (textOf(el).length < 180) score += 80;
        if (r.width > 300 && r.height > 20) score += 30;
        return {el, score, area:r.width * r.height};
      }).filter(v => v.score >= 100).sort((a,b) => b.score - a.score || a.area - b.area);
      const source = cells[0] && cells[0].el;
      let label = null;
      if (source) {
        label = Array.from(source.querySelectorAll('label,span,div,[role="checkbox"],[role="button"]')).filter(el => visible(el) && textOf(el) === '头条首发')
          .sort((a,b) => {
            const ac = /checkbox|checkbot/i.test(String(a.className || '')) ? 0 : 1;
            const bc = /checkbox|checkbot/i.test(String(b.className || '')) ? 0 : 1;
            return ac - bc;
          })[0] || null;
      }
      if (!label) {
        const labels = Array.from(document.querySelectorAll('label')).filter(el => visible(el) && textOf(el) === '头条首发');
        label = labels.find(el => /checkbox|checkbot/i.test(String(el.className || ''))) || labels[0] || null;
      }
      if (!label) return {found:false, sourceText: source ? textOf(source).slice(0, 240) : ''};
      try { label.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r = label.getBoundingClientRect();
      const input = label.querySelector && label.querySelector('input[type="checkbox"],input[type="radio"]');
      const mask = label.querySelector && (label.querySelector('.byte-checkbox-mask') || label.querySelector('.byte-radio-mask') || label.querySelector('[class*="mask"]') || label.querySelector('[class*="wrapper"]'));
      const mr = mask ? mask.getBoundingClientRect() : null;
      const sr = source ? source.getBoundingClientRect() : null;
      return {
        found:true,
        alreadySelected: checkedOf(label),
        text:textOf(label),
        sourceText: source ? textOf(source).slice(0, 240) : '',
        cls:String(label.className || '').slice(0,120),
        tag:label.tagName,
        inputChecked: !!(input && input.checked),
        inputValue: input ? input.value : '',
        x: mr ? mr.left + mr.width / 2 : r.left + Math.min(12, Math.max(8, r.width * 0.18)),
        y: mr ? mr.top + mr.height / 2 : r.top + r.height / 2,
        top:Math.round(r.top),
        left:Math.round(r.left),
        w:Math.round(r.width),
        h:Math.round(r.height),
        sourceTop: sr ? Math.round(sr.top) : null,
        sourceLeft: sr ? Math.round(sr.left) : null
      };
    })()
    """
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        state = _toutiao_eval(page, expression, timeout=15) or {}
        last_state = state
        if not state.get("found"):
            try:
                _toutiao_eval(page, "(() => { window.scrollTo(0, document.body.scrollHeight); document.documentElement.scrollTop = document.body.scrollHeight; document.body.scrollTop = document.body.scrollHeight; return true; })()", timeout=10)
            except Exception:
                pass
            time.sleep(0.35)
            continue
        if state.get("alreadySelected"):
            return {"ok": True, "selected": True, "already_selected": True, "target": state}
        click = human_chrome_click(page, state["x"], state["y"], risk_level)
        human_pause(risk_level, "step_pause")
        verify = _toutiao_eval(page, expression, timeout=15) or {}
        fallback = None
        if not verify.get("alreadySelected"):
            fallback = _toutiao_eval(page, """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
                  s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
              const labels = Array.from(document.querySelectorAll('label')).filter(el => visible(el) && textOf(el) === '头条首发');
              const label = labels.find(el => /checkbox|checkbot/i.test(String(el.className || ''))) || labels[0];
              if (!label) return {ok:false, reason:'not_found'};
              const input = label.querySelector('input[type="checkbox"],input[type="radio"]');
              if (input && input.checked) return {ok:true, already:true, checked:true};
              try { label.click(); } catch (_) {}
              try {
                if (input && !input.checked) {
                  input.click();
                  input.dispatchEvent(new Event('input', {bubbles:true}));
                  input.dispatchEvent(new Event('change', {bubbles:true}));
                }
              } catch (_) {}
              return {ok:!!(input && input.checked), checked:!!(input && input.checked), cls:String(label.className || ''), inputValue:input ? input.value : ''};
            })()
            """, timeout=15) or {}
            human_pause(risk_level, "step_pause")
            verify = _toutiao_eval(page, expression, timeout=15) or {}
        return {
            "ok": bool(verify.get("alreadySelected")),
            "selected": bool(verify.get("alreadySelected")),
            "already_selected": False,
            "target": state,
            "click": click,
            "fallback": fallback,
            "verify": verify,
        }
    return {"ok": False, "skipped": True, "state": last_state}


def fill_toutiao_article(article, risk_level="balanced"):
    """写入今日头条文章标题和正文。"""
    if not article.get("title") or not article.get("content"):
        raise RuntimeError("今日头条文章标题和正文不能为空")
    assert_not_political_content(article, "今日头条文章发布")
    page = wait_for_toutiao_article_editor(timeout=90, risk_level=risk_level)
    dismiss_toutiao_popups(page, risk_level=risk_level, timeout=2)
    reset_state = reset_toutiao_editor_scroll(page)
    locate_expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim().replace(/\\s+/g, ' ');
      const fireInput = (el, value) => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:value})); } catch (_) { el.dispatchEvent(new Event('input', {bubbles:true})); }
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const setText = (el, value) => {
        if (!el) return false;
        try { el.focus(); } catch (_) {}
        if (/^(INPUT|TEXTAREA)$/.test(el.tagName)) {
          const proto = Object.getPrototypeOf(el);
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          if (setter) setter.call(el, value); else el.value = value;
        } else if (el.isContentEditable) {
          try {
            const range = document.createRange();
            range.selectNodeContents(el);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            document.execCommand('delete', false, null);
            document.execCommand('insertText', false, value);
          } catch (_) {
            el.innerText = value;
          }
        } else {
          el.textContent = value;
        }
        fireInput(el, value);
        return true;
      };
      const describe = el => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return {
          tag:el.tagName,
          cls:String(el.className || '').slice(0,120),
          id:el.id || '',
          placeholder:el.getAttribute('placeholder') || '',
          aria:el.getAttribute('aria-label') || '',
          dataPlaceholder:el.getAttribute('data-placeholder') || '',
          text:textOf(el).slice(0,80),
          top:Math.round(r.top),
          left:Math.round(r.left),
          w:Math.round(r.width),
          h:Math.round(r.height),
          x:r.left + r.width / 2,
          y:r.top + Math.min(Math.max(18, r.height / 2), Math.max(18, r.height - 18))
        };
      };
      const candidates = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).filter(visible);
      const titleHits = candidates.map(el => {
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/标题|title/i.test(desc)) score += 180;
        if (r.top > 60 && r.top < 300) score += 70;
        if (r.width > 260 && r.height >= 20 && r.height < 140) score += 50;
        if (/正文|内容|content|editor|写文章|请输入正文/i.test(desc)) score -= 120;
        if (r.height > 180) score -= 90;
        return {el, score, info:describe(el)};
      }).filter(v => v.score >= 90).sort((a,b) => b.score - a.score || a.info.top - b.info.top);
      const titleEl = titleHits[0] && titleHits[0].el;

      const contentHits = candidates.map(el => {
        if (el === titleEl) return null;
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/正文|内容|请输入正文|写正文|content|editor|article|rich/i.test(desc)) score += 160;
        if (el.isContentEditable) score += 70;
        if (r.height >= 140 || r.width > 420) score += 70;
        if (r.top > 180) score += 35;
        if (/标题|title/i.test(desc)) score -= 180;
        return {el, score, info:describe(el)};
      }).filter(Boolean).filter(v => v.score >= 100).sort((a,b) => b.score - a.score || b.info.h - a.info.h);
      const contentEl = contentHits[0] && contentHits[0].el;
      return {
        titleOk: !!titleEl,
        contentOk: !!contentEl,
        titleField: describe(titleEl),
        contentField: describe(contentEl),
        debug: {
          url: location.href,
          titleCandidates: titleHits.slice(0,6).map(v => v.info),
          contentCandidates: contentHits.slice(0,6).map(v => v.info),
          inputCount: candidates.length
        }
      };
    })()
    """
    located = _toutiao_eval(page, locate_expression, timeout=30) or {}
    if not located.get("titleOk") or not located.get("contentOk"):
        raise RuntimeError("未定位到今日头条标题或正文输入区: " + json.dumps(located, ensure_ascii=False)[:900])
    title_field = located.get("titleField") or {}
    content_field = located.get("contentField") or {}
    title_input = human_clear_and_insert_text(page, title_field["x"], title_field["y"], article["title"], risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    content_input = human_clear_and_insert_text(page, content_field["x"], content_field["y"], article["content"], risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    sync_expression = """
    (() => {
      const title = __TITLE__;
      const content = __CONTENT__;
      const textOf = el => String((el && (el.value || el.innerText || el.textContent || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim().replace(/\\s+/g, ' ');
      const escapeHtml = s => String(s || '').replace(/[&<>]/g, ch => ({'&':'&amp;', '<':'&lt;', '>':'&gt;'}[ch]));
      const fire = (el, value) => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, cancelable:true, inputType:'insertText', data:value})); } catch (_) { el.dispatchEvent(new Event('input', {bubbles:true})); }
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const setNativeValue = (el, value) => {
        if (!el) return {ok:false, reason:'missing'};
        try { el.focus(); } catch (_) {}
        try {
          const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
          const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
          const tracker = el._valueTracker;
          if (tracker) tracker.setValue('');
          if (setter) setter.call(el, value); else el.value = value;
        } catch (_) {
          el.value = value;
        }
        fire(el, value);
        return {ok:true, value:String(el.value || ''), text:textOf(el)};
      };
      const setEditorText = (el, value) => {
        if (!el) return {ok:false, reason:'missing'};
        try { el.focus(); } catch (_) {}
        let execOk = false;
        try {
          const range = document.createRange();
          range.selectNodeContents(el);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          document.execCommand('delete', false, null);
          execOk = document.execCommand('insertText', false, value);
        } catch (_) {}
        let actual = String(el.innerText || el.textContent || '').trim();
        if (!actual || actual.replace(/\\s+/g, '').length < Math.min(50, String(value || '').replace(/\\s+/g, '').length)) {
          const html = String(value || '').split(/\\n+/).filter(line => line.trim()).map(line => '<p>' + escapeHtml(line) + '</p>').join('');
          try { el.innerHTML = html; } catch (_) { el.textContent = value; }
          actual = String(el.innerText || el.textContent || '').trim();
        }
        fire(el, value);
        return {ok:true, execOk, text:actual.slice(0,200), length:actual.length};
      };
      const titleEl = Array.from(document.querySelectorAll('textarea,input')).map(el => {
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/文章标题|标题|title/i.test(desc)) score += 220;
        if (r.width > 240 && r.height < 140) score += 50;
        if (/正文|内容|AI|创作主题/.test(desc)) score -= 180;
        return {el, score};
      }).filter(v => v.score >= 120).sort((a,b) => b.score - a.score)[0]?.el;
      const contentEl = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).map(el => {
        if (el === titleEl) return null;
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/ProseMirror|正文|内容|请输入正文|editor|article|rich/i.test(desc)) score += 180;
        if (el.isContentEditable) score += 80;
        if (r.width > 420 || r.height >= 140) score += 60;
        if (/标题|title|创作主题/.test(desc)) score -= 180;
        return {el, score};
      }).filter(Boolean).filter(v => v.score >= 130).sort((a,b) => b.score - a.score)[0]?.el;
      const titleSync = setNativeValue(titleEl, title);
      const contentSync = setEditorText(contentEl, content);
      return {titleSync, contentSync, activeTag:document.activeElement ? document.activeElement.tagName : '', activeClass:String((document.activeElement && document.activeElement.className) || '').slice(0,80)};
    })()
    """.replace("__TITLE__", json.dumps(article["title"], ensure_ascii=False)).replace("__CONTENT__", json.dumps(article["content"], ensure_ascii=False))
    sync_result = _toutiao_eval(page, sync_expression, timeout=30) or {}
    human_pause(risk_level, "step_pause")
    verify_expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.value || el.innerText || el.textContent || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim().replace(/\\s+/g, ' ');
      const titleEl = Array.from(document.querySelectorAll('textarea,input,[contenteditable="true"]')).map(el => {
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/文章标题|标题|title/i.test(desc)) score += 180;
        if (r.top > 40 && r.top < 320 && r.width > 240 && r.height < 140) score += 80;
        if (visible(el)) score += 30;
        if (/正文|内容|请输入正文|ProseMirror/i.test(desc)) score -= 150;
        return {el, score};
      }).filter(v => v.score >= 100).sort((a,b) => b.score - a.score)[0]?.el;
      const contentEl = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).map(el => {
        if (el === titleEl) return null;
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('data-placeholder') || '', textOf(el)].join(' ');
        let score = 0;
        if (/ProseMirror|正文|内容|请输入正文|editor|article|rich/i.test(desc)) score += 170;
        if (el.isContentEditable) score += 70;
        if (r.height >= 140 || r.width > 420) score += 70;
        if (visible(el)) score += 20;
        if (/标题|title/i.test(desc)) score -= 180;
        return {el, score};
      }).filter(Boolean).filter(v => v.score >= 120).sort((a,b) => b.score - a.score)[0]?.el;
      const bodyText = String(document.body.innerText || '').replace(/\\s+/g, ' ');
      const wordMatch = bodyText.match(/共\\s*(\\d+)\\s*字/);
      const actualTitle = titleEl ? String((/^(INPUT|TEXTAREA)$/.test(titleEl.tagName) ? titleEl.value : (titleEl.innerText || titleEl.textContent)) || '').trim() : '';
      const actualContent = contentEl ? String((/^(INPUT|TEXTAREA)$/.test(contentEl.tagName) ? contentEl.value : (contentEl.innerText || contentEl.textContent)) || '').trim() : '';
      return {
        actualTitle,
        actualTitleLength: actualTitle.length,
        actualContent,
        actualContentLength: actualContent.length,
        wordCount: wordMatch ? parseInt(wordMatch[1], 10) : null,
        bodyPreview: bodyText.slice(0, 600),
        titleFound: !!titleEl,
        contentFound: !!contentEl,
      };
    })()
    """
    verify = _toutiao_eval(page, verify_expression, timeout=30) or {}
    if verify.get("actualTitle") != article["title"]:
        raise RuntimeError("今日头条标题写入异常: " + json.dumps({"located": located, "sync": sync_result, "verify": verify}, ensure_ascii=False)[:900])
    expected_len = len(re.sub(r"\s+", "", article.get("content", "")))
    actual_len = len(re.sub(r"\s+", "", verify.get("actualContent") or ""))
    if actual_len < min(50, expected_len):
        raise RuntimeError("今日头条正文写入后长度异常: " + json.dumps({"located": located, "sync": sync_result, "verify": verify}, ensure_ascii=False)[:900])
    return {
        "ok": True,
        "page_url": page.get("url"),
        "reset": reset_state,
        "locate_result": located,
        "title_input": title_input,
        "content_input": content_input,
        "sync_result": sync_result,
        "fill_result": verify,
    }


def collapse_toutiao_ai_suggestions(page, risk_level="balanced", timeout=6):
    """收起今日头条编辑器右侧 AI 建议面板；若已收起则直接返回。"""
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
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const descOf = el => [textOf(el), String(el.className || ''), el.id || '', el.title || '', el.getAttribute('aria-label') || ''].join(' ');
      const describe = el => {
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return {
          tag: el.tagName,
          cls: String(el.className || '').slice(0, 140),
          id: el.id || '',
          text: textOf(el).slice(0, 120),
          x: r.left + r.width / 2,
          y: r.top + r.height / 2,
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height)
        };
      };
      const aiLike = text => /(头条创作助手|AI|ai|AIGC|智能|建议|助手|润色|改写|优化|创作灵感|assistant|suggest|aigc)/.test(text);
      const nodes = Array.from(document.querySelectorAll('aside,section,div,[role="dialog"],[class*="ai"],[class*="AI"],[class*="aigc"],[class*="assistant"],[class*="suggest"],[class*="float-bar"]'))
        .filter(visible);
      const panels = nodes.map(el => {
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        const text = textOf(el);
        const desc = descOf(el);
        const rightSide = r.left > window.innerWidth * 0.55 || (r.right > window.innerWidth - 24 && r.width < 470);
        const collapsedFloat = /float-bar/.test(cls) && /头条创作助手/.test(text) && r.width < 180 && r.height < 80;
        let score = 0;
        if (rightSide && aiLike(desc) && !collapsedFloat) score += 120;
        if (r.width >= 180 && r.width <= 470) score += 50;
        if (r.height >= 110) score += 45;
        if (/建议|助手|智能|AI|ai/.test(text)) score += 45;
        if (/sidebar|side|assistant|suggest|aigc|panel|float/i.test(cls)) score += 35;
        if (r.left < window.innerWidth * 0.45 || r.width > 520) score -= 220;
        if (/发布文章|发文设置|展示封面|添加合集|预览并发布/.test(text)) score -= 260;
        return {el, score, info: describe(el)};
      }).filter(v => v.score >= 130).sort((a, b) => b.score - a.score || b.info.left - a.info.left);
      const panel = panels[0] && panels[0].el;
      const collapsedEntry = nodes.some(el => {
        const r = el.getBoundingClientRect();
        return /float-bar/.test(String(el.className || '')) && /头条创作助手/.test(textOf(el)) && r.width < 180 && r.height < 80;
      });
      if (!panel) {
        return {open: false, collapsedEntry, panel: null, button: null, buttons: []};
      }
      const panelRect = panel.getBoundingClientRect();
      const clickables = Array.from(document.querySelectorAll('button,a,span,div,svg,[role="button"],[aria-label],[title]')).filter(visible);
      const buttons = clickables.map(el => {
        const r = el.getBoundingClientRect();
        if (r.left < window.innerWidth * 0.48) return null;
        const t = textOf(el);
        const cls = String(el.className || '');
        const desc = descOf(el);
        const insidePanel = panel.contains(el) ||
          (r.left >= panelRect.left - 12 && r.right <= panelRect.right + 12 && r.top >= panelRect.top - 12 && r.bottom <= panelRect.bottom + 12);
        let score = 0;
        if (/^(收起|关闭|关闭助手|折叠)$/.test(t)) score += 270;
        if (/收起|关闭|折叠|collapse|close|fold|hide|packup|pack-up|chevron|arrow/i.test(desc)) score += 150;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || getComputedStyle(el).cursor === 'pointer') score += 80;
        if (insidePanel) score += 90;
        if (r.width <= 42 && r.height <= 42) score += 45;
        if (r.top <= panelRect.top + 96) score += 35;
        if (r.left <= panelRect.left + 54 || r.right >= panelRect.right - 54) score += 25;
        if (/头条创作助手/.test(t) && r.width < 180 && r.height < 80) score -= 360;
        if (/常见问题|问题咨询|发布|预览|定时|保存草稿|封面|添加合集|确定|取消/.test(t)) score -= 260;
        if (/draft-tip|草稿/.test(desc)) score -= 500;
        if (!/收起|关闭|折叠|collapse|close|fold|hide|chevron|arrow/i.test(desc) && !/^(收起|关闭|关闭助手|折叠)$/.test(t)) score -= 260;
        if (!insidePanel && !/收起|关闭|折叠|collapse|close|fold|hide|chevron|arrow/i.test(desc)) score -= 120;
        if (score < 150) return null;
        const info = describe(el);
        info.score = score;
        return info;
      }).filter(Boolean).sort((a, b) => b.score - a.score || b.left - a.left || a.top - b.top);
      return {
        open: true,
        collapsedEntry,
        panel: describe(panel),
        panels: panels.slice(0, 4).map(v => v.info),
        button: buttons[0] || null,
        buttons: buttons.slice(0, 6),
      };
    })()
    """
    deadline = time.time() + timeout
    last_state = None
    escape_sent = False
    while time.time() < deadline:
        state = _toutiao_eval(page, expression, timeout=15) or {}
        last_state = state
        if not state.get("open"):
            return {"ok": True, "skipped": True, "reason": "already_collapsed", "state": state}
        button = state.get("button")
        if button:
            hover = human_chrome_hover(page, button["x"], button["y"], risk_level)
            human_pause(risk_level, "hover_pause")
            click = human_chrome_click_from(page, button["x"], button["y"], button["x"], button["y"], risk_level)
            human_pause(risk_level, "step_pause")
            verify = _toutiao_eval(page, expression, timeout=15) or {}
            if not verify.get("open"):
                return {"ok": True, "skipped": False, "button": button, "hover": hover, "click": click, "verify": verify}
            last_state = verify
        elif not escape_sent:
            escape_sent = True
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                    "type": "keyDown",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                }, timeout=10)
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                    "type": "keyUp",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                }, timeout=10)
                human_pause(risk_level, "step_pause")
            except Exception as exc:
                last_state = {"open": True, "escape_error": str(exc), "state": state}
        time.sleep(0.35)
    return {"ok": False, "skipped": False, "reason": "collapse_timeout", "state": last_state}


def select_toutiao_cover_image(article, page=None, risk_level="balanced", timeout=45):
    """点击今日头条“展示封面”区域加号，从免费正版图片中选择一张封面。"""
    if page is None:
        page = wait_for_toutiao_article_editor(timeout=30, risk_level=risk_level)
    assert_not_political_content(article, "今日头条封面选择")
    keywords = _article_cover_keywords(article)
    keyword_queries = _toutiao_cover_keyword_queries(article)
    keyword_text = keyword_queries[0] if keyword_queries else (" ".join(keywords[:3]).strip() or (article.get("title") or "")[:12])
    steps = []

    close_collection_expr = """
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
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"],.semi-modal,.byte-modal,.arco-modal,.ant-modal,[class*="modal"],[class*="dialog"]')).filter(visible);
      const dialog = dialogs.find(el => /添加合集|暂无合集|创作一个合集/.test(textOf(el)));
      if (!dialog) return {open:false};
      const btn = Array.from(dialog.querySelectorAll('button,a,span,div,[role="button"]')).filter(visible).map(el => {
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        let score = 0;
        if (/^(取消|关闭)$/.test(t)) score += 240;
        if (/close|cancel/i.test(String(el.className || '') + ' ' + (el.getAttribute('aria-label') || ''))) score += 120;
        if (r.top > dialog.getBoundingClientRect().top + dialog.getBoundingClientRect().height * 0.45) score += 40;
        return {text:t, x:r.left+r.width/2, y:r.top+r.height/2, score, cls:String(el.className || '').slice(0,100)};
      }).filter(v => v.score >= 120).sort((a,b) => b.score - a.score)[0];
      return {open:true, button:btn || null, text:textOf(dialog).slice(0,300)};
    })()
    """

    locate_plus_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' &&
          s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const describe = el => {
        const r = el.getBoundingClientRect();
        return {
          tag: el.tagName,
          cls: String(el.className || '').slice(0, 140),
          text: textOf(el).slice(0, 160),
          x: r.left + r.width / 2,
          y: r.top + r.height / 2,
          top: Math.round(r.top),
          left: Math.round(r.left),
          w: Math.round(r.width),
          h: Math.round(r.height)
        };
      };
      const findCoverRoot = () => {
        const direct = document.querySelector('.article-cover');
        if (direct) return direct;
        const nodes = Array.from(document.querySelectorAll('div,section,fieldset')).filter(visible);
        return nodes.map(el => {
          const t = textOf(el);
          const r = el.getBoundingClientRect();
          let score = 0;
          if (/展示封面/.test(t)) score += 160;
          if (/单图/.test(t) && /三图/.test(t) && /无封面/.test(t)) score += 120;
          if (/优质的封面/.test(t)) score += 120;
          if (/添加至合集|合集/.test(t)) score -= 240;
          if (r.width > 250 && r.height > 100) score += 30;
          return {el, score};
        }).filter(v => v.score >= 160).sort((a,b) => b.score - a.score)[0]?.el || null;
      };
      const root = findCoverRoot();
      if (root) {
        try { root.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      } else {
        const nodes = Array.from(document.querySelectorAll('div,span,section')).filter(visible);
        const anchor = nodes.find(el => /展示封面/.test(textOf(el)));
        if (anchor) {
          try { anchor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
        } else {
          window.scrollBy(0, Math.max(280, window.innerHeight * 0.65));
        }
      }
      const coverRoot = findCoverRoot();
      const scope = coverRoot || document;
      const pluses = Array.from(scope.querySelectorAll('.article-cover-add')).filter(visible).map(el => {
        const info = describe(el);
        let score = 260;
        if (coverRoot && coverRoot.contains(el)) score += 160;
        const t = textOf(coverRoot || el);
        if (/展示封面/.test(t)) score += 120;
        if (/优质的封面/.test(t)) score += 80;
        if (/添加至合集|合集/.test(t)) score -= 400;
        if (info.top < 50 || info.left < 120) score -= 60;
        info.score = score;
        return info;
      }).filter(v => v.score >= 240).sort((a,b) => b.score - a.score || a.top - b.top);
      return {
        ok: !!pluses[0],
        plus: pluses[0] || null,
        candidates: pluses.slice(0, 4),
        coverRoot: coverRoot ? describe(coverRoot) : null,
        scrollY: window.scrollY,
        bodyText: String(document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 500)
      };
    })()
    """

    modal_state_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"],.semi-modal,.byte-modal,.arco-modal,.ant-modal,[class*="modal"],[class*="dialog"],[class*="drawer"]')).filter(visible);
      const dialog = dialogs.find(el => /免费正版|图库|本地上传|封面|选择图片|添加合集|暂无合集/.test(textOf(el)));
      if (!dialog) return {open:false};
      const t = textOf(dialog);
      return {open:true, isCollection:/添加合集|暂无合集|创作一个合集/.test(t), isCover:/免费正版|图库|本地上传|封面|选择图片/.test(t), text:t.slice(0,700)};
    })()
    """

    close_state = _toutiao_eval(page, close_collection_expr, timeout=10) or {}
    if close_state.get("open") and close_state.get("button"):
        steps.append({"action": "close_existing_collection_dialog", "state": close_state})
        human_chrome_click(page, close_state["button"]["x"], close_state["button"]["y"], risk_level)
        human_pause(risk_level, "step_pause")

    plus = None
    for _ in range(8):
        locate = _toutiao_eval(page, locate_plus_expr, timeout=20) or {}
        steps.append({"action": "locate_cover_plus", "state": locate})
        if locate.get("ok") and locate.get("plus"):
            plus = locate["plus"]
            break
        time.sleep(0.35)
    if not plus:
        raise RuntimeError("未找到今日头条“展示封面”区域的加号: " + json.dumps(steps[-3:], ensure_ascii=False)[:900])

    click = human_chrome_click(page, plus["x"], plus["y"], risk_level)
    steps.append({"action": "click_cover_plus", "plus": plus, "click": click})
    human_pause(risk_level, "step_pause")

    modal = {}
    for _ in range(10):
        modal = _toutiao_eval(page, modal_state_expr, timeout=15) or {}
        if modal.get("open"):
            break
        time.sleep(0.4)
    steps.append({"action": "cover_modal_state", "state": modal})
    if modal.get("isCollection"):
        close_state = _toutiao_eval(page, close_collection_expr, timeout=10) or {}
        if close_state.get("button"):
            human_chrome_click(page, close_state["button"]["x"], close_state["button"]["y"], risk_level)
        raise RuntimeError("点击到“添加合集”弹窗，已停止封面流程以避免误操作: " + json.dumps({"plus": plus, "modal": modal}, ensure_ascii=False)[:700])
    if not modal.get("isCover"):
        raise RuntimeError("点击封面加号后未打开封面图片窗口: " + json.dumps({"plus": plus, "modal": modal}, ensure_ascii=False)[:900])

    tab_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const nodes = Array.from(document.querySelectorAll('button,a,span,div,[role="tab"],[role="button"]')).filter(visible);
      const hits = nodes.map(el => {
        const t = textOf(el);
        if (!/免费正版图片|免费正版图库|免费正版|正版图库|图库/.test(t)) return null;
        const r = el.getBoundingClientRect();
        let score = 200;
        if (/^免费正版图片$|^免费正版图库$|^免费正版$/.test(t)) score += 120;
        if (el.getAttribute('role') === 'tab' || /tab|nav|menu/i.test(String(el.className || ''))) score += 80;
        if (/本地上传|正文|AI/.test(t)) score -= 80;
        return {text:t, cls:String(el.className || '').slice(0,120), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || a.left - b.left);
      return hits[0] || null;
    })()
    """
    tab = _toutiao_eval(page, tab_expr, timeout=15)
    if tab:
        tab_click = human_chrome_click(page, tab["x"], tab["y"], risk_level)
        tab.update(tab_click)
        human_pause(risk_level, "step_pause")
    steps.append({"action": "free_image_tab", "hit": tab})

    search_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const fields = Array.from(document.querySelectorAll('input,textarea,[contenteditable="true"]')).filter(visible).map(el => {
        const r = el.getBoundingClientRect();
        const desc = [el.id || '', String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('aria-label') || '', textOf(el)].join(' ');
        let score = 0;
        if (/搜索|关键词|图片|请输入|图库|免费正版/.test(desc)) score += 160;
        if (r.width > 160 && r.height < 80) score += 60;
        if (r.top < 120) score += 30;
        if (/标题|正文|内容/.test(desc)) score -= 200;
        return {tag:el.tagName, cls:String(el.className || '').slice(0,120), placeholder:el.getAttribute('placeholder') || '', text:textOf(el).slice(0,80), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(v => v.score >= 120).sort((a,b) => b.score - a.score || a.top - b.top);
      return fields[0] || null;
    })()
    """
    search = None
    for _ in range(8):
        search = _toutiao_eval(page, search_expr, timeout=15)
        if search:
            break
        time.sleep(0.4)
    steps.append({"action": "locate_free_image_search", "hit": search, "keywords": keyword_queries})

    image_expr = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.alt || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const roots = Array.from(document.querySelectorAll('.mp-ic-img-drawer,.primary-drawer,[class*="img-drawer"],[class*="image-tab"],[class*="drawer"],[role="dialog"],[class*="modal"],[class*="dialog"]')).filter(visible).map(el => {
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        let score = 0;
        if (/免费正版|图库|本地上传|封面|选择图片|已选择|最多可选择/.test(t)) score += 220;
        if (/mp-ic-img-drawer|primary-drawer|drawer/i.test(String(el.className || ''))) score += 120;
        if (r.width > 500 && r.height > 350) score += 50;
        return {el, score, area: r.width * r.height};
      }).filter(v => v.score >= 180).sort((a, b) => b.score - a.score || b.area - a.area);
      const root = roots[0] ? roots[0].el : document.body;
      const pane = root.querySelector('.byte-tabs-content-item-active,.byte-tabs-pane.ic-search,.ic-ui-search') || root;
      const rootRect = root.getBoundingClientRect();
      const clickableOf = el => {
        let node = el;
        for (let i = 0; node && i < 5; i++, node = node.parentElement) {
          if (!visible(node)) continue;
          const r = node.getBoundingClientRect();
          const cls = String(node.className || '');
          const bg = getComputedStyle(node).backgroundImage || '';
          if (r.width >= 120 && r.height >= 80 && (/url\\(/.test(bg) || /(^|\\s)item(\\s|$)|image|img|pic|photo|material|gallery|card|cover/i.test(cls))) {
            return node;
          }
        }
        return el;
      };
      const seen = new Set();
      const nodes = Array.from(pane.querySelectorAll('li,[class*="item"],[class*="card"],[style*="background-image"],img,canvas')).map(clickableOf);
        const imgs = nodes.map(el => {
          if (!visible(el) || seen.has(el)) return null;
          seen.add(el);
          const r = el.getBoundingClientRect();
          const cls = String(el.className || '');
          const bg = getComputedStyle(el).backgroundImage || '';
          const visual = el.matches('img,canvas,[style*="background-image"]') ? el : el.querySelector('img,canvas,[style*="background-image"]');
          const visualBg = visual ? (getComputedStyle(visual).backgroundImage || '') : '';
          const hasVisual = /url\\(/.test(bg) || (!!visual && (/url\\(/.test(visualBg) || visual.tagName === 'IMG' || visual.tagName === 'CANVAS'));
          const t = textOf(el);
          let score = 0;
          if (r.width < 120 || r.height < 80) return null;
          if (!hasVisual) return null;
          if (!/url\\(/.test(bg) && el.tagName !== 'IMG' && el.tagName !== 'CANVAS' && !/(^|\\s)item(\\s|$)|image|img|pic|photo|material|gallery|card|cover/i.test(cls)) return null;
          if (/url\\(/.test(bg) || /url\\(/.test(visualBg)) score += 280;
        if (el.tagName === 'LI' && /(^|\\s)item(\\s|$)/i.test(cls)) score += 240;
        if (el.tagName === 'IMG' || el.tagName === 'CANVAS') score += 130;
        if (/selected|checked|active|current/i.test(cls)) score += 40;
        if (r.width >= 160 && r.height >= 100) score += 120;
        if (r.top > 120 && r.left > rootRect.left + 20) score += 70;
        if ((r.top + r.height / 2) > 0 && (r.top + r.height / 2) < window.innerHeight - 8) score += 35;
        if (/exclusive-detail-image|logo|avatar|icon|close|button|btn|tab|search|upload/i.test(cls)) score -= 500;
        if (/确定|取消|本地上传|免费正版|热点图库|我的素材|扫码上传|全部|最新|最多可选择|已选择/.test(t)) score -= 260;
        const x = Math.min(window.innerWidth - 8, Math.max(8, r.left + r.width / 2));
        const y = Math.min(window.innerHeight - 8, Math.max(8, r.top + Math.min(r.height / 2, Math.max(20, window.innerHeight - r.top - 12))));
        const rawBg = /url\\(/.test(bg) ? bg : (visualBg || '');
        let src = '';
        if (el.tagName === 'IMG') src = el.currentSrc || el.src || '';
        else if (el.tagName === 'CANVAS') { try { src = el.toDataURL ? el.toDataURL('image/png') : ''; } catch (_) { src = ''; } }
        else { let s = rawBg.replace(/^\\s*url\\(/i, '').replace(/\\)$/, '').trim(); if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) s = s.slice(1, -1); src = s; }
        return {tag:el.tagName, cls:cls.slice(0,120), text:t.slice(0,80), score, x, y, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), bg:/url\\(/.test(bg), src:String(src).slice(0,3000)};
      }).filter(v => v && v.score >= 220).sort((a,b) => b.score - a.score || a.top - b.top || a.left - b.left);
      return imgs.slice(0, 8);
    })()
    """
    image = None
    used_keyword = keyword_text
    review_note = ""
    candidates = []
    per_keyword_wait = max(4, min(10, int(timeout / max(1, min(len(keyword_queries), 5)))))
    for candidate_keyword in (keyword_queries or [keyword_text]):
        used_keyword = candidate_keyword
        if search:
            input_result = human_clear_and_insert_text(page, search["x"], search["y"], candidate_keyword, risk_level=risk_level)
            steps.append({"action": "type_free_image_keyword", "keyword": candidate_keyword, "input": input_result})
            human_pause(risk_level, "step_pause")
            send_chrome_key(page, "Enter", code="Enter")
            human_pause(risk_level, "step_pause")
        for _ in range(per_keyword_wait):
            cands = _toutiao_eval(page, image_expr, timeout=15)
            if cands:
                candidates = cands
                break
            time.sleep(0.7)
        steps.append({"action": "free_image_search_result", "keyword": candidate_keyword, "found": bool(candidates), "count": len(candidates)})
        if candidates:
            break
    if not candidates:
        raise RuntimeError("免费正版图片未加载出可选图片: " + json.dumps({"keywords": keyword_queries, "steps": steps[-8:]}, ensure_ascii=False)[:900])
    # 逐张视觉审核（切题/涉政/海报），挑第一张过审的；全部未过审则退回第一张（保发布不卡死）
    pick, note = _choose_cover_candidate(candidates, article, used_keyword)
    if pick is not None:
        image = pick
        review_note = note or "selected"
    else:
        image = candidates[0]
        review_note = ("all_rejected_fallback:" + str(note))[:80]
        app_log("warn", "cover.toutiao_all_rejected_fallback", keyword=used_keyword)
    image_click = human_chrome_click(page, image["x"], image["y"], risk_level)
    image.update(image_click)
    steps.append({"action": "select_free_image", "image": image, "review": review_note, "keyword": used_keyword})
    human_pause(risk_level, "step_pause")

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
      const disabled = el => !!el.disabled || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(String(el.className || '')) || getComputedStyle(el).pointerEvents === 'none';
      const roots = Array.from(document.querySelectorAll('.mp-ic-img-drawer,.primary-drawer,[class*="img-drawer"],[class*="image-tab"],[class*="drawer"],[role="dialog"],[class*="modal"],[class*="dialog"]')).filter(visible).map(el => {
        const r = el.getBoundingClientRect();
        const t = textOf(el);
        let score = 0;
        if (/免费正版|图库|本地上传|封面|选择图片|已选择|最多可选择/.test(t)) score += 220;
        if (/mp-ic-img-drawer|primary-drawer|drawer/i.test(String(el.className || ''))) score += 120;
        return {el, score, area: r.width * r.height};
      }).filter(v => v.score >= 180).sort((a, b) => b.score - a.score || b.area - a.area);
      const root = roots[0] ? roots[0].el : document.body;
      const rootRect = root.getBoundingClientRect();
      const footer = root.querySelector('.holder-bar,.byte-drawer-footer,[class*="footer"],[class*="holder-bar"]') || root;
      const nodes = Array.from(footer.querySelectorAll('button,a,span,div,[role="button"]')).filter(visible);
      const hits = nodes.map(el => {
        const t = textOf(el);
        if (!/^(确定|确定\\(\\d+\\)|完成|使用|选用|确认)$/.test(t)) return null;
        if (disabled(el)) return null;
        const r = el.getBoundingClientRect();
        let score = 220;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 120;
        if (/primary|confirm|ok|submit/i.test(String(el.className || ''))) score += 100;
        if (r.top > rootRect.top + rootRect.height * 0.68) score += 120;
        if (r.left > rootRect.left + rootRect.width * 0.65) score += 80;
        if (/holder-bar|footer|btns/i.test(String((el.parentElement && el.parentElement.className) || ''))) score += 60;
        return {text:t, cls:String(el.className || '').slice(0,120), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      return hits[0] || null;
    })()
    """
    confirm = None
    for _ in range(8):
        confirm = _toutiao_eval(page, confirm_expr, timeout=15)
        if confirm:
            break
        time.sleep(0.4)
    if not confirm:
        raise RuntimeError("已选择免费正版图片，但未找到封面弹窗“确定”按钮: " + json.dumps({"image": image, "steps": steps[-6:]}, ensure_ascii=False)[:900])
    confirm_click = human_chrome_click(page, confirm["x"], confirm["y"], risk_level)
    confirm.update(confirm_click)
    steps.append({"action": "confirm_free_image", "confirm": confirm})
    human_pause(risk_level, "step_pause")

    close_state = {}
    for _ in range(10):
        close_state = _toutiao_eval(page, modal_state_expr, timeout=10) or {}
        if not close_state.get("open"):
            break
        time.sleep(0.4)
    steps.append({"action": "cover_modal_closed", "state": close_state})
    if close_state.get("open"):
        raise RuntimeError("点击确定后封面图片窗口未关闭: " + json.dumps(close_state, ensure_ascii=False)[:700])
    return {"ok": True, "keyword": used_keyword, "keywords": keywords, "keyword_queries": keyword_queries, "steps": steps, "plus": plus, "image": image, "confirm": confirm}


def click_toutiao_publish_button(action="publish", confirm=True, risk_level="balanced"):
    """点击今日头条发布/保存按钮，并处理后续确认。"""
    page = wait_for_toutiao_article_editor(timeout=30, risk_level=risk_level)
    dismiss_result = dismiss_toutiao_popups(page, risk_level=risk_level, timeout=2)
    statement_result = None
    first_publish_result = None
    ai_suggestions_results = []
    if action != "draft":
        try:
            ai_suggestions_results.append(collapse_toutiao_ai_suggestions(page, risk_level=risk_level, timeout=5))
        except Exception as exc:
            app_log("warn", "toutiao.ai_suggestions_collapse_failed", phase="before_statement", error=str(exc))
            ai_suggestions_results.append({"ok": False, "phase": "before_statement", "reason": str(exc)})
        first_publish_result = select_toutiao_first_publish(page, risk_level=risk_level, timeout=12)
        if not first_publish_result.get("ok"):
            app_log("warn", "toutiao.first_publish_not_selected", state=first_publish_result)
        statement_result = select_toutiao_ai_statement(page, risk_level=risk_level, timeout=12)
        if not statement_result.get("ok"):
            app_log("warn", "toutiao.ai_statement_not_selected", state=statement_result)
        try:
            ai_suggestions_results.append(collapse_toutiao_ai_suggestions(page, risk_level=risk_level, timeout=5))
        except Exception as exc:
            app_log("warn", "toutiao.ai_suggestions_collapse_failed", phase="before_preview_publish", error=str(exc))
            ai_suggestions_results.append({"ok": False, "phase": "before_preview_publish", "reason": str(exc)})
    if action == "draft":
        click = click_toutiao_text(["保存草稿", "存草稿", "保存"], page, risk_level)
    else:
        try:
            click = click_toutiao_text(["预览并发布"], page, risk_level)
        except RuntimeError:
            click = click_toutiao_text(["预览并发布", "发布", "发表", "提交发布"], page, risk_level)
    human_pause(risk_level, "step_pause")
    confirm_steps = []
    confirm_error = None
    if confirm:
        for targets in (["确认发布", "确定发布", "发布", "发表", "确认", "确定"], ["继续发布", "继续发表", "我知道了", "同意"]):
            try:
                step = click_toutiao_optional_dialog_button(page, targets, risk_level=risk_level, timeout=8)
                if step.get("ok"):
                    confirm_steps.append(step)
                    human_pause(risk_level, "step_pause")
            except RuntimeError as exc:
                confirm_error = str(exc)
                app_log("warn", "toutiao.confirm_step_failed", targets=targets, error=confirm_error)
    state = _probe_toutiao_page(page)
    texts = " ".join(state.get("shortTexts") or [])
    # 「验证」这种裸词不能要：正文里出现「验证」二字会被误判成需要人工，只保留登录/风控特征
    manual_required = bool(re.search(r"扫码登录|二维码|管理员|验证码|手机验证|安全验证|实名验证|确认发布", texts))
    return {
        "ok": not manual_required,
        "action": action,
        "dismiss_result": dismiss_result,
        "first_publish_result": first_publish_result,
        "ai_statement_result": statement_result,
        "ai_suggestions_results": ai_suggestions_results,
        "click": click,
        "confirm_steps": confirm_steps,
        "confirm_error": confirm_error,
        "manual_required": manual_required,
        "page_url": state.get("url") or page.get("url"),
        "page_texts": (state.get("shortTexts") or [])[:40],
        "qps_limit": POST_QPS_LIMIT,
    }


def click_toutiao_optional_dialog_button(page, texts, risk_level="balanced", timeout=8):
    """可选点击头条确认弹窗按钮；没有弹窗时返回 skipped。"""
    expression = """
    (() => {
      const targets = __TARGETS__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          r.top < window.innerHeight && r.left < window.innerWidth &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const disabled = el => !!el.disabled || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(String(el.className || '')) || getComputedStyle(el).pointerEvents === 'none';
      const dialogs = Array.from(document.querySelectorAll('[role="dialog"],.semi-modal,.byte-modal,.arco-modal,.ant-modal,[class*="modal"],[class*="dialog"]'))
        .filter(visible)
        .map(el => {
          const r = el.getBoundingClientRect();
          const t = textOf(el);
          let score = 0;
          if (/发布|发表|确认|确定|继续|声明|原创|审核|同步/.test(t)) score += 130;
          if (/取消|关闭/.test(t)) score += 10;
          return {el, text:t, score, area:r.width*r.height};
        })
        .filter(v => v.score >= 120)
        .sort((a,b) => b.score - a.score || b.area - a.area);
      const pageText = textOf(document.body);
      const root = (dialogs[0] && dialogs[0].el) || (/确认发布|确定发布|返回编辑/.test(pageText) ? document.body : null);
      if (!root) return {open:false, button:null};
      const rr = dialogs[0]
        ? root.getBoundingClientRect()
        : {left:0, top:0, right:window.innerWidth, bottom:window.innerHeight, width:window.innerWidth, height:window.innerHeight};
      const nodes = Array.from(root.querySelectorAll('button,a,span,div,[role="button"]'));
      const hits = nodes.map(el => {
        if (!visible(el)) return null;
        const t = textOf(el);
        const exact = targets.some(target => t === target);
        const contains = targets.some(target => target.length >= 2 && t.indexOf(target) !== -1);
        if (!exact && !contains) return null;
        const r = el.getBoundingClientRect();
        const cls = String(el.className || '');
        let score = 260;
        if (exact) score += 150;
        else if (t.length > 30) score -= 180;
        if (/^(确认发布|确定发布)$/.test(t)) score += 220;
        if (el.tagName === 'BUTTON' || el.getAttribute('role') === 'button') score += 90;
        if (/primary|confirm|ok|submit|button/i.test(cls)) score += 60;
        if (/publish-btn-last/.test(cls)) score += 120;
        if (r.top > rr.top + rr.height * 0.55) score += 80;
        if (r.left > rr.left + rr.width * 0.48) score += 90;
        if (r.width > 260 || r.height > 100) score -= 160;
        if (/取消|关闭|返回编辑|预览/.test(t)) score -= 300;
        if (disabled(el)) score -= 600;
        return {el, text:t, cls:cls.slice(0,100), score, x:r.left+r.width/2, y:r.top+r.height/2, top:Math.round(r.top), left:Math.round(r.left), w:Math.round(r.width), h:Math.round(r.height), dialogText:textOf(root).slice(-400)};
      }).filter(Boolean).sort((a,b) => b.score - a.score || b.left - a.left);
      const best = hits[0];
      if (!best) return {open:true, button:null, buttons:[], dialogText:textOf(root).slice(-500)};
      try {
        const r = best.el.getBoundingClientRect();
        if (r.top < 20 || r.bottom > window.innerHeight - 20 || r.left < 0 || r.right > window.innerWidth) {
          best.el.scrollIntoView({block:'center', inline:'center'});
        }
      } catch (_) {}
      const r2 = best.el.getBoundingClientRect();
      const button = {
        text:best.text,
        cls:best.cls,
        score:best.score,
        x:r2.left+r2.width/2,
        y:r2.top+r2.height/2,
        top:Math.round(r2.top),
        left:Math.round(r2.left),
        w:Math.round(r2.width),
        h:Math.round(r2.height),
        dialogText:best.dialogText
      };
      const buttons = hits.slice(0,5).map(v => ({text:v.text, cls:v.cls, score:v.score, x:v.x, y:v.y, top:v.top, left:v.left, w:v.w, h:v.h}));
      return {open:true, button, buttons, dialogText:textOf(root).slice(-500), rootMode: dialogs[0] ? 'dialog' : 'page-preview'};
    })()
    """.replace("__TARGETS__", json.dumps(texts, ensure_ascii=False))
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        state = _toutiao_eval(page, expression, timeout=20) or {}
        last_state = state
        if not state.get("open"):
            time.sleep(0.35)
            continue
        button = state.get("button")
        if button:
            hover = human_chrome_hover(page, button["x"], button["y"], risk_level)
            human_pause(risk_level, "hover_pause")
            click = human_chrome_click_from(page, button["x"], button["y"], button["x"], button["y"], risk_level)
            return {"ok": True, "targets": texts, "button": button, "hover": hover, "click": click, "state": state}
        time.sleep(0.45)
    return {"ok": False, "skipped": True, "targets": texts, "state": last_state}


def verify_toutiao_published(title, timeout=90, page=None):
    """
    用头条自己的内容管理列表反查这篇标题到底发出去了没有。

    说明:
        「点了发布按钮」不等于「发布成功」。头条的坑是：点了「预览并发布」但确认流程没走完时，
        平台会**自动存一份草稿**，而链路只看「点击有没有成功 + 页面文案里没有扫码/验证字样」，
        于是返回 ok=true 并 mark_article_published——库里标已发布，平台上是草稿。
        实测热点 718 那轮就是这样：链路报成功，平台侧 6 条全是「草稿」。
        这里以平台数据为准：查得到标题，且状态不是草稿，才算发布成功。

    参数:
        title: 文章标题。
        timeout: 轮询秒数，发布后列表有几秒延迟。
        page: 任一头条后台页面句柄，可为空（自动取）。

    返回值:
        dict，含 published(bool)、status、found、titles、tried_seconds。
    """
    keyword = str(title or "").strip()
    if not keyword:
        return {"published": False, "reason": "标题为空，无法反查"}
    expression = """
    (async () => {
      const url = '/mp/agw/article/list?status=all&from_time=0&start_time=0&search='
        + encodeURIComponent(%s)
        + '&page=1&size=20&feature=0&order_by=create_time&aid=1231';
      try {
        const resp = await fetch(url, {credentials: 'include', headers: {'Accept': 'application/json'}});
        const data = await resp.json();
        const list = ((data || {}).data || {}).content || [];
        const want = String(%s || '').replace(/\\s+/g, '');
        const norm = v => String(v || '').replace(/\\s+/g, '');
        // 平台可能改写标题（加后缀、去空格），完全相等 -> 前缀 -> 包含，逐级放宽
        const modes = [['exact', t => t === want], ['prefix', t => t.indexOf(want) === 0], ['contains', t => t.indexOf(want) >= 0]];
        let hit = null, match = null;
        for (const mode of modes) {
          hit = want ? list.find(row => mode[1](norm(row.title))) : null;
          if (hit) { match = mode[0]; break; }
        }
        return {
          code: (data || {}).code,
          total: list.length,
          match: match,
          hit: hit ? {title: hit.title, status: hit.status, status_desc: hit.status_desc,
                      is_draft: hit.is_draft,
                      create_time: hit.create_time, id: hit.item_id || hit.article_id || hit.id} : null,
          titles: list.slice(0, 5).map(row => String(row.title || '').slice(0, 40) + '/' + String(row.status_desc || row.status || '')),
        };
      } catch (error) {
        return {error: String(error && error.message || error)};
      }
    })()
    """ % (json.dumps(keyword[:12]), json.dumps(keyword))
    started = time.time()
    last = None
    while time.time() - started < timeout:
        try:
            target_page = get_target_chrome_page("mp.toutiao.com") if page is None else page
            result = send_chrome_command(target_page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=30)
            last = result.get("result", {}).get("result", {}).get("value") or {}
        except RuntimeError as exc:
            last = {"error": str(exc)}
            page = None
        hit = (last or {}).get("hit")
        if hit:
            status = str(hit.get("status_desc") or hit.get("status") or "")
            # 判定只认 is_draft / status_desc，不认数字 status：
            # 数字是会变的（刚发完那一刻实测 status=6，一两分钟后变成 3「已发布」），
            # 草稿则稳定是 is_draft=true / status=1 / status_desc=「草稿」。
            if hit.get("is_draft") or "草稿" in status:
                app_log("warn", "toutiao.publish_only_draft", title=hit.get("title"), status=status)
                return {"published": False, "reason": "平台侧只查到草稿，说明发布确认没走完",
                        "status": status, "found": hit, "state": last,
                        "tried_seconds": round(time.time() - started, 1)}
            app_log("info", "toutiao.publish_verified", title=hit.get("title"), status=status,
                    match=last.get("match"))
            return {"published": True, "status": status, "found": hit, "match": last.get("match"),
                    "tried_seconds": round(time.time() - started, 1)}
        time.sleep(5.0)
    app_log("warn", "toutiao.publish_not_found", title=keyword[:40], state=last or {})
    return {"published": False, "reason": "头条内容列表里查不到这篇标题", "state": last or {},
            "tried_seconds": round(time.time() - started, 1)}


def publish_toutiao_article(article, action="publish", risk_level="balanced"):
    """完整执行今日头条文章发布流程：打开发布页、填稿、提交、平台侧反查。"""
    assert_not_political_content(article, "今日头条文章发布")
    app_log("info", "toutiao.publish_start", title=article.get("title"), action=action, risk_level=risk_level)
    open_result = open_publish_page("toutiao")
    human_pause(risk_level, "step_pause")
    editor_page = wait_for_toutiao_article_editor(timeout=120, risk_level=risk_level)
    app_log("info", "toutiao.editor_ready", url=editor_page.get("url"))
    fill_result = fill_toutiao_article(article, risk_level=risk_level)
    app_log("info", "toutiao.fill_ok", result=fill_result.get("fill_result"))
    cover_result = select_toutiao_cover_image(article, page=editor_page, risk_level=risk_level)
    app_log("info", "toutiao.cover_ok", result=cover_result)
    submit_result = click_toutiao_publish_button(action=action, confirm=True, risk_level=risk_level)
    close_result = None
    verify_result = None
    if submit_result.get("manual_required"):
        app_log("warn", "toutiao.manual_required", state=submit_result)
    else:
        app_log("info", "toutiao.submit_ok", state=submit_result)
        if action != "draft" and submit_result.get("ok"):
            # 反查必须在关页之前：关掉编辑页后可能没有可用的头条标签页发这个 fetch
            verify_result = verify_toutiao_published(article.get("title"), timeout=90)
            if not verify_result.get("published"):
                raise RuntimeError("点了发布但头条内容列表里查不到已发布的这篇: "
                                   + json.dumps(verify_result, ensure_ascii=False)[:600])
            close_result = close_chrome_page(editor_page, reason="toutiao_publish_complete", delay=2.0)
    return {
        "ok": submit_result.get("ok"),
        "open_result": open_result,
        "fill_result": fill_result,
        "cover_result": cover_result,
        "submit_result": submit_result,
        "verify_result": verify_result,
        "close_result": close_result,
    }


def wait_for_toutiao_micro_editor(timeout=90, risk_level="balanced"):
    """等待今日头条微头条编辑器。"""
    deadline = time.time() + timeout
    last_states = []
    while time.time() < deadline:
        pages = _list_toutiao_pages()
        last_states = []
        for page in pages:
            state = _toutiao_eval(page, """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
                  s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim().replace(/\\s+/g, ' ');
              const editors = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).filter(visible);
              const pageText = String(document.body.innerText || '').replace(/\\s+/g, ' ');
              const hasMicroEditor = /weitoutiao\\/publish/.test(location.href) &&
                (/发布微头条|有什么新鲜事想告诉大家|正文字数|存草稿发布/.test(pageText) || editors.length > 0);
              // 登录判定只认页面外壳：正文里出现「手机号」「验证码」这类词不能算未登录。
              // 之前拿整页 innerText 做宽匹配，正文写进编辑器后必被误判 needsLogin，
              // 点发布前那次 wait 就永远等不到，30 秒后直接超时。
              let shellText = pageText;
              for (const el of editors) {
                const t = String(el.innerText || el.value || '').replace(/\\s+/g, ' ').trim();
                if (t.length > 2) { shellText = shellText.split(t).join(' '); }
              }
              return {
                ready: document.readyState,
                url: location.href,
                title: document.title,
                needsLogin: /扫码登录|手机号登录|验证码登录|短信登录|账号登录|请先登录|立即登录|登录后可|登录后查看/.test(shellText) || /(passport|\\/login|auth\\/login)/.test(location.href),
                hasEditor: hasMicroEditor,
                editorCount: editors.length,
                shortTexts: Array.from(new Set(Array.from(document.querySelectorAll('button,a,span,div,li,[role="button"]')).map(el => {
                  if (!visible(el)) return '';
                  const t = textOf(el);
                  if (!t || t.length > 32) return '';
                  return t;
                }).filter(Boolean))).slice(0, 60),
              };
            })()
            """, timeout=20) or {}
            state["url"] = state.get("url") or page.get("url")
            last_states.append(state)
            if state.get("hasEditor") and not state.get("needsLogin"):
                time.sleep(1.2)
                return page
        time.sleep(0.6)
    raise RuntimeError("等待今日头条微头条编辑器超时；请确认已登录并可进入微头条发布页。最近状态: " + json.dumps(last_states, ensure_ascii=False)[:700])


def fill_toutiao_micro_post(article, risk_level="balanced"):
    """写入今日头条微头条正文。"""
    content = (article.get("content") or "").strip()
    title = (article.get("title") or "").strip()
    if not content and title:
        content = title
    if not content:
        raise RuntimeError("微头条正文不能为空")
    assert_not_political_content({"title": title, "content": content}, "今日头条微头条发布")
    page = wait_for_toutiao_micro_editor(timeout=90, risk_level=risk_level)
    dismiss_toutiao_popups(page, risk_level=risk_level, timeout=2)
    expression = """
    (() => {
      const content = __CONTENT__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim().replace(/\\s+/g, ' ');
      const fireInput = el => {
        try { el.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:content})); } catch (_) {}
        try { el.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        try { el.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      };
      const editors = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).filter(el => {
        if (!visible(el)) return false;
        const r = el.getBoundingClientRect();
        // 只用「这个框自己是什么」来排除标题/搜索/评论框，绝不能把框里的正文算进去：
        // 正文里出现「评论」「标题」这种词（实测「评论区经常有人分享…」）会把唯一的正文编辑器
        // 判成评论框过滤掉，报 editor_not_found —— 这个坑跟关键词无关，纯看文章写了什么。
        const desc = [String(el.className || ''), el.getAttribute('placeholder') || '',
                      el.getAttribute('data-placeholder') || '',
                      el.getAttribute('aria-label') || ''].join(' ');
        if (/标题|title|搜索|评论/.test(desc)) return false;
        return r.width > 260 && r.height > 80;
      }).sort((a,b) => {
        const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
        const as = /ProseMirror/.test(String(a.className || '')) ? 100000 : 0;
        const bs = /ProseMirror/.test(String(b.className || '')) ? 100000 : 0;
        if (as !== bs) return bs - as;
        return (br.width * br.height) - (ar.width * ar.height);
      });
      const editor = editors[0] || null;
      if (!editor) return {ok:false, reason:'editor_not_found', body:textOf(document.body).slice(0,500)};
      try { editor.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      editor.focus();
      if (/^(TEXTAREA|INPUT)$/.test(editor.tagName)) {
        const proto = Object.getPrototypeOf(editor);
        const setter = Object.getOwnPropertyDescriptor(proto, 'value') && Object.getOwnPropertyDescriptor(proto, 'value').set;
        if (setter) setter.call(editor, ''); else editor.value = '';
      } else {
        editor.innerHTML = '';
        editor.innerText = '';
      }
      fireInput(editor);
      const r = editor.getBoundingClientRect();
      return {
        ok:true,
        editor:{
          tag:editor.tagName,
          cls:String(editor.className || '').slice(0,120),
          text:textOf(editor).slice(0,80),
          x:r.left + Math.min(80, Math.max(24, r.width / 4)),
          y:r.top + Math.min(60, Math.max(24, r.height / 5)),
          top:Math.round(r.top),
          left:Math.round(r.left),
          w:Math.round(r.width),
          h:Math.round(r.height)
        }
      };
    })()
    """.replace("__CONTENT__", json.dumps(content, ensure_ascii=False))
    located = _toutiao_eval(page, expression, timeout=30) or {}
    if not located.get("ok") or not located.get("editor"):
        raise RuntimeError("未定位到微头条正文输入区: " + json.dumps(located, ensure_ascii=False)[:900])
    editor = located["editor"]
    human_chrome_click(page, editor["x"], editor["y"], risk_level)
    human_insert_text(page, content, risk_level=risk_level)
    human_pause(risk_level, "step_pause")
    sync = _toutiao_eval(page, """
    (() => {
      const content = __CONTENT__;
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || '')) || '').trim();
      const editors = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).filter(el => {
        if (!visible(el)) return false;
        const r = el.getBoundingClientRect();
        // 只用「身份特征」判断要不要排除：类名 + placeholder。
        // 千万别把 textOf(el)（元素里已有的正文）也拼进来 —— 草稿被平台自动恢复后，
        // 正文里只要出现「评论」「标题」这种词就会自己把自己排除掉，
        // 实测微头条正文含「评论区经常有人分享…」直接导致 editor_not_found。
        const desc = [String(el.className || ''), el.getAttribute('placeholder') || '', el.getAttribute('data-placeholder') || ''].join(' ');
        if (/标题|title|搜索|评论/.test(desc)) return false;
        return r.width > 260 && r.height > 80;
      }).sort((a,b) => {
        const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
        const as = /ProseMirror/.test(String(a.className || '')) ? 100000 : 0;
        const bs = /ProseMirror/.test(String(b.className || '')) ? 100000 : 0;
        if (as !== bs) return bs - as;
        return (br.width * br.height) - (ar.width * ar.height);
      });
      const editor = editors[0] || null;
      if (!editor) return {ok:false, reason:'editor_not_found'};
      editor.focus();
      try {
        const range = document.createRange();
        range.selectNodeContents(editor);
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        document.execCommand('delete', false, null);
        document.execCommand('insertText', false, content);
      } catch (_) {
        if (/^(TEXTAREA|INPUT)$/.test(editor.tagName)) editor.value = content;
        else editor.innerText = content;
      }
      try { editor.dispatchEvent(new InputEvent('input', {bubbles:true, inputType:'insertText', data:content})); } catch (_) {}
      try { editor.dispatchEvent(new Event('change', {bubbles:true})); } catch (_) {}
      return {ok:true, text:textOf(editor), length:textOf(editor).replace(/\\s+/g, '').length};
    })()
    """.replace("__CONTENT__", json.dumps(content, ensure_ascii=False)), timeout=30) or {}
    human_pause(risk_level, "hover_pause")
    verify = _toutiao_eval(page, """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.placeholder || el.title || el.getAttribute('aria-label') || el.getAttribute('data-placeholder'))) || '').trim();
      const editors = Array.from(document.querySelectorAll('.ProseMirror,[contenteditable="true"],textarea')).filter(visible).sort((a,b) => {
        const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
        return (br.width * br.height) - (ar.width * ar.height);
      });
      const editor = editors.find(el => /ProseMirror/.test(String(el.className || ''))) || editors[0] || null;
      const text = editor ? textOf(editor) : '';
      return {text, length:text.replace(/\\s+/g, '').length, body:String(document.body.innerText || '').replace(/\\s+/g, ' ').slice(0,800)};
    })()
    """, timeout=30) or {}
    expected_len = len(re.sub(r"\s+", "", content))
    if verify.get("length", 0) < min(20, expected_len):
        raise RuntimeError("微头条正文写入后长度异常: " + json.dumps({"located": located, "sync": sync, "verify": verify}, ensure_ascii=False)[:900])
    return {"ok": True, "editor": editor, "sync": sync, "verify": verify, "content_length": len(content)}


def select_toutiao_micro_first_publish(page, risk_level="balanced", timeout=10):
    """勾选微头条“声明首发”右侧的“头条首发”。失败不阻断发布。"""
    expression = """
    (() => {
      const visible = el => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
          s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
      };
      const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
      const checkedOf = el => {
        const input = el && el.querySelector && el.querySelector('input[type="checkbox"],input[type="radio"]');
        const cls = String((el && el.className) || '') + ' ' + String((el && el.querySelector && (el.querySelector('[class*="checked"],[class*="selected"],[class*="active"]') || {}).className) || '');
        return !!(input && input.checked) || /checked|is-checked|selected|active/.test(cls);
      };
      const cells = Array.from(document.querySelectorAll('.form-item,.pgc-edit-cell,.edit-cell,div')).filter(el => {
        if (!visible(el)) return false;
        const t = textOf(el);
        return /声明首发/.test(t) && /头条首发/.test(t);
      }).map(el => {
        const r = el.getBoundingClientRect();
        let score = 0;
        if (/form-item|pgc-edit-cell|edit-cell/.test(String(el.className || ''))) score += 180;
        if (textOf(el).length < 220) score += 80;
        return {el, score, area:r.width*r.height};
      }).filter(v => v.score >= 120).sort((a,b) => b.score - a.score || a.area - b.area);
      const source = cells[0] && cells[0].el;
      const labelPool = source ? Array.from(source.querySelectorAll('label.byte-checkbox,label,[class*="checkbox"],[class*="checkbot"],[role="checkbox"],span,div')) : [];
      const labels = labelPool.filter(el => visible(el) && textOf(el) === '头条首发');
      const label = labels.find(el => el.tagName === 'LABEL' && /checkbox|checkbot/i.test(String(el.className || '')))
        || labels.find(el => el.tagName === 'LABEL')
        || labels.find(el => /byte-checkbox|checkbot/i.test(String(el.className || '')))
        || labels.find(el => el.getAttribute('role') === 'checkbox')
        || labels[0]
        || null;
      if (!label) return {found:false, sourceText: source ? textOf(source).slice(0,240) : ''};
      try { label.scrollIntoView({block:'center', inline:'center'}); } catch (_) {}
      const r = label.getBoundingClientRect();
      const input = label.querySelector && label.querySelector('input[type="checkbox"],input[type="radio"]');
      const mask = label.querySelector && (
        label.querySelector('.byte-checkbox-mask') ||
        label.querySelector('[class*="checkbox"][class*="mask"]') ||
        label.querySelector('[class*="mask"]') ||
        label.querySelector('.byte-checkbox-wrapper')
      );
      const mr = mask ? mask.getBoundingClientRect() : null;
      return {
        found:true,
        alreadySelected: checkedOf(label),
        inputChecked: !!(input && input.checked),
        text:textOf(label),
        cls:String(label.className || '').slice(0,120),
        x: mr ? mr.left + mr.width / 2 : r.left + Math.min(14, Math.max(8, r.width * 0.2)),
        y: mr ? mr.top + mr.height / 2 : r.top + r.height / 2,
        top:Math.round(r.top),
        left:Math.round(r.left),
        w:Math.round(r.width),
        h:Math.round(r.height),
        sourceText: source ? textOf(source).slice(0,240) : ''
      };
    })()
    """
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        state = _toutiao_eval(page, expression, timeout=15) or {}
        last_state = state
        if not state.get("found"):
            try:
                _toutiao_eval(page, "(() => { window.scrollTo(0, Math.min(document.body.scrollHeight, 520)); return true; })()", timeout=10)
            except Exception:
                pass
            time.sleep(0.35)
            continue
        if state.get("alreadySelected"):
            return {"ok": True, "selected": True, "already_selected": True, "target": state}
        click = human_chrome_click(page, state["x"], state["y"], risk_level)
        human_pause(risk_level, "step_pause")
        verify = _toutiao_eval(page, expression, timeout=15) or {}
        fallback = None
        if not verify.get("alreadySelected"):
            fallback = _toutiao_eval(page, """
            (() => {
              const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
                  s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
              };
              const textOf = el => String((el && (el.innerText || el.textContent || el.value || el.title || el.getAttribute('aria-label'))) || '').trim().replace(/\\s+/g, ' ');
              const cells = Array.from(document.querySelectorAll('.form-item,.pgc-edit-cell,.edit-cell,div')).filter(el => {
                if (!visible(el)) return false;
                const t = textOf(el);
                return /声明首发/.test(t) && /头条首发/.test(t);
              }).sort((a,b) => textOf(a).length - textOf(b).length);
              const source = cells[0];
              const labels = source ? Array.from(source.querySelectorAll('label.byte-checkbox,label,[class*="checkbox"],[class*="checkbot"],[role="checkbox"]')).filter(el => visible(el) && textOf(el) === '头条首发') : [];
              const label = labels.find(el => el.tagName === 'LABEL') || labels[0] || null;
              if (!label) return {ok:false, reason:'not_found'};
              const input = label.querySelector && label.querySelector('input[type="checkbox"],input[type="radio"]');
              if (input && input.checked) return {ok:true, already:true, checked:true};
              try { label.click(); } catch (_) {}
              try {
                if (input && !input.checked) {
                  input.click();
                  input.dispatchEvent(new Event('input', {bubbles:true}));
                  input.dispatchEvent(new Event('change', {bubbles:true}));
                }
              } catch (_) {}
              const cls = String(label.className || '');
              return {ok:!!(input && input.checked) || /checked|is-checked/.test(cls), checked:!!(input && input.checked), cls, text:textOf(label)};
            })()
            """, timeout=15) or {}
            human_pause(risk_level, "step_pause")
            verify = _toutiao_eval(page, expression, timeout=15) or {}
        return {"ok": bool(verify.get("alreadySelected")), "selected": bool(verify.get("alreadySelected")), "target": state, "click": click, "fallback": fallback, "verify": verify}
    return {"ok": False, "skipped": True, "state": last_state}


def click_toutiao_micro_publish_button(action="publish", confirm=True, risk_level="balanced"):
    """点击微头条底部发布按钮，并处理可能出现的确认。"""
    page = wait_for_toutiao_micro_editor(timeout=30, risk_level=risk_level)
    dismiss_result = dismiss_toutiao_popups(page, risk_level=risk_level, timeout=2)
    first_publish_result = None
    statement_result = None
    if action != "draft":
        first_publish_result = select_toutiao_micro_first_publish(page, risk_level=risk_level, timeout=8)
        if not first_publish_result.get("ok"):
            app_log("warn", "toutiao_micro.first_publish_not_selected", state=first_publish_result)
        statement_result = select_toutiao_ai_statement(page, risk_level=risk_level, timeout=10)
        if not statement_result.get("ok"):
            app_log("warn", "toutiao_micro.ai_statement_not_selected", state=statement_result)
    targets = ["存草稿", "保存草稿", "草稿"] if action == "draft" else ["发布"]
    click = click_toutiao_text(targets, page, risk_level)
    human_pause(risk_level, "step_pause")
    confirm_steps = []
    confirm_error = None
    if confirm and action != "draft":
        for target_group in (["确认发布", "确定发布", "发布", "确认", "确定"], ["继续发布", "继续发表", "我知道了", "同意"]):
            try:
                step = click_toutiao_optional_dialog_button(page, target_group, risk_level=risk_level, timeout=8)
                if step.get("ok"):
                    confirm_steps.append(step)
                    human_pause(risk_level, "step_pause")
            except RuntimeError as exc:
                confirm_error = str(exc)
                app_log("warn", "toutiao_micro.confirm_step_failed", targets=target_group, error=confirm_error)
    state = _probe_toutiao_page(page)
    texts = " ".join(state.get("shortTexts") or [])
    # 「验证」这种裸词不能要：正文里出现「验证」二字会被误判成需要人工，只保留登录/风控特征
    manual_required = bool(re.search(r"扫码登录|二维码|管理员|验证码|手机验证|安全验证|实名验证|确认发布", texts))
    return {
        "ok": not manual_required,
        "action": action,
        "dismiss_result": dismiss_result,
        "first_publish_result": first_publish_result,
        "ai_statement_result": statement_result,
        "click": click,
        "confirm_steps": confirm_steps,
        "confirm_error": confirm_error,
        "manual_required": manual_required,
        "page_url": state.get("url") or page.get("url"),
        "page_texts": (state.get("shortTexts") or [])[:40],
        "qps_limit": POST_QPS_LIMIT,
    }


def publish_toutiao_micro_post(article, action="publish", risk_level="balanced"):
    """完整执行微头条发布流程：打开微头条页、写入正文、发布。"""
    assert_not_political_content(article, "今日头条微头条发布")
    app_log("info", "toutiao_micro.publish_start", title=article.get("title"), action=action, risk_level=risk_level)
    open_result = open_publish_page("toutiao_micro")
    human_pause(risk_level, "step_pause")
    editor_page = wait_for_toutiao_micro_editor(timeout=120, risk_level=risk_level)
    app_log("info", "toutiao_micro.editor_ready", url=editor_page.get("url"))
    fill_result = fill_toutiao_micro_post(article, risk_level=risk_level)
    app_log("info", "toutiao_micro.fill_ok", verify=fill_result.get("verify"))
    submit_result = click_toutiao_micro_publish_button(action=action, confirm=True, risk_level=risk_level)
    close_result = None
    if submit_result.get("manual_required"):
        app_log("warn", "toutiao_micro.manual_required", state=submit_result)
    else:
        app_log("info", "toutiao_micro.submit_ok", state=submit_result)
        if action != "draft" and submit_result.get("ok"):
            close_result = close_chrome_page(editor_page, reason="toutiao_micro_publish_complete", delay=2.0)
    return {
        "ok": submit_result.get("ok"),
        "open_result": open_result,
        "fill_result": fill_result,
        "submit_result": submit_result,
        "close_result": close_result,
    }


