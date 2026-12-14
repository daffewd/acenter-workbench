/* 电视遥控 · 前端
 * 与后端约定：
 *   POST /api/key    {key, repeat, longpress}
 *   POST /api/action {action}
 *   POST /api/launch {pkg}
 *   POST /api/text   {text}
 *   POST /api/shot   （异步，轮询 status.shot）
 *   GET  /api/status /api/apps /api/shot
 */
(function () {
  'use strict';

  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };

  var elLink = $('#pill-link'), elFocus = $('#pill-focus'), elVol = $('#pill-vol');
  var elSub = $('#head-sub'), elOffline = $('#offline'), elToast = $('#toast');
  var elShot = $('#shot'), elEmpty = $('#screen-empty'), elLoading = $('#screen-loading');
  var elElapsed = $('#shot-elapsed'), elFoot = $('#shot-foot');
  var elAppList = $('#app-list');

  var lastShotTs = 0;
  var shotPolling = null;
  var shotStart = 0;
  var powerArmed = 0;

  // ── 请求串行化：按键必须按顺序到达，否则长按连发会乱序 ──────────────
  var chain = Promise.resolve();
  function enqueue(fn) {
    chain = chain.then(fn).catch(function () { });
    return chain;
  }

  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      if (!r.ok && r.status !== 404) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }

  function post(path, body) {
    return api(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
  }

  // ── 提示 ────────────────────────────────────────────────────────────
  var toastTimer = null;
  function toast(msg, isErr) {
    elToast.textContent = msg;
    elToast.className = 'toast show' + (isErr ? ' err' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { elToast.className = 'toast'; }, 1900);
  }

  function hit(btn, cls) {
    if (!btn) return;
    btn.classList.add('hit');
    setTimeout(function () { btn.classList.remove('hit'); }, 140);
  }

  // ── 按键 ────────────────────────────────────────────────────────────
  function press(key, btn, longpress) {
    hit(btn);
    // 音量/静音先在本地算一下，等 4s 轮询回来再以真实值校正，
    // 否则按完 pill 要等一轮才变，会让人以为没生效。
    if (key === 'vol_up' || key === 'vol_down') {
      if (curVol !== null) { curVol = Math.max(0, Math.min(100, curVol + (key === 'vol_up' ? 1 : -1))); paintVol(); }
    } else if (key === 'mute') {
      curMuted = !curMuted; paintVol();
    }
    enqueue(function () {
      return post('/api/key', { key: key, longpress: !!longpress })
        .then(function (res) {
          if (!res.ok) toast(res.error || '按键失败', true);
        })
        .catch(function () { toast('连不上后端', true); });
    });
  }

  var curVol = null, curMuted = false;
  function paintVol() {
    elVol.textContent = curVol === null ? '音量 --'
      : '音量 ' + curVol + (curMuted ? ' · 静音' : '');
  }

  // 长按连发（只对方向键）
  var holdTimer = null, holdDelay = null;
  var HOLDABLE = { up: 1, down: 1, left: 1, right: 1 };

  function startHold(key, btn) {
    if (!HOLDABLE[key]) return;
    clearTimeout(holdDelay); clearInterval(holdTimer);
    holdDelay = setTimeout(function () {
      holdTimer = setInterval(function () { press(key, btn); }, 260);
    }, 520);
  }
  function stopHold() {
    clearTimeout(holdDelay); clearInterval(holdTimer);
    holdDelay = holdTimer = null;
  }

  $$('[data-key]').forEach(function (btn) {
    var key = btn.getAttribute('data-key');

    btn.addEventListener('click', function (e) {
      e.preventDefault();
      if (key === 'power') { onPower(btn); return; }
      press(key, btn, e.shiftKey);
    });

    btn.addEventListener('mousedown', function () { startHold(key, btn); });
    ['mouseup', 'mouseleave', 'blur'].forEach(function (ev) {
      btn.addEventListener(ev, stopHold);
    });
    // 触屏
    btn.addEventListener('touchstart', function (e) {
      e.preventDefault();
      if (key === 'power') { onPower(btn); return; }
      press(key, btn);
      startHold(key, btn);
    }, { passive: false });
    btn.addEventListener('touchend', stopHold);
  });

  // 电源：关机后 ADB 会断，必须二次确认
  function onPower(btn) {
    var now = Date.now();
    if (now - powerArmed < 2600) {
      powerArmed = 0;
      press('power', btn);
      toast('已发送电源键');
      return;
    }
    powerArmed = now;
    toast('再点一次确认 —— 关机后 ADB 会断开，只能用实体遥控器唤醒');
    btn.classList.add('hit');
    setTimeout(function () { btn.classList.remove('hit'); }, 2600);
  }

  // ── 快捷动作 / 应用 ─────────────────────────────────────────────────
  $$('[data-action]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var action = btn.getAttribute('data-action');
      enqueue(function () {
        return post('/api/action', { action: action })
          .then(function (res) {
            if (!res.ok) toast(res.error || '动作失败', true);
          })
          .catch(function () { toast('连不上后端', true); });
      });
    });
  });

  function renderApps(items) {
    if (!items.length) { elAppList.innerHTML = '<div class="muted">没读到应用列表</div>'; return; }
    elAppList.innerHTML = '';
    items.forEach(function (a) {
      var d = document.createElement('div');
      d.className = 'app-item';
      d.innerHTML = '<b></b><i></i>';
      d.querySelector('b').textContent = a.label;
      d.querySelector('i').textContent = a.pkg;
      d.addEventListener('click', function () {
        enqueue(function () {
          return post('/api/launch', { pkg: a.pkg })
            .then(function (res) { if (!res.ok) toast(res.error || '启动失败', true); })
            .catch(function () { toast('连不上后端', true); });
        });
      });
      elAppList.appendChild(d);
    });
  }

  function loadApps() {
    elAppList.innerHTML = '<div class="muted">读取中…</div>';
    api('/api/apps').then(function (r) { renderApps(r.apps || []); })
      .catch(function () { elAppList.innerHTML = '<div class="muted">读取失败</div>'; });
  }

  $('#btn-apps').addEventListener('click', loadApps);

  $('#btn-text').addEventListener('click', function () {
    var box = $('#text-input');
    var v = box.value;
    if (!v) return;
    enqueue(function () {
      return post('/api/text', { text: v })
        .then(function (res) {
          if (res.ok) { box.value = ''; toast('已发送'); }
          else toast(res.error || '发送失败', true);
        })
        .catch(function () { toast('连不上后端', true); });
    });
  });
  $('#text-input').addEventListener('keydown', function (e) {
    if (e.key === 'Enter') $('#btn-text').click();
    e.stopPropagation();
  });

  // ── 截图 ────────────────────────────────────────────────────────────
  function fmt(ms) { return (ms / 1000).toFixed(0) + 's'; }

  function onShotStatus(shot) {
    if (!shot) return;
    if (shot.state === 'running') {
      elEmpty.hidden = true;
      elLoading.hidden = false;
      elElapsed.textContent = '已用 ' + fmt(Date.now() - shotStart);
      $('#btn-shot').disabled = true;
      return;
    }
    $('#btn-shot').disabled = false;

    if (shot.state === 'error') {
      elLoading.hidden = true;
      if (!lastShotTs) elEmpty.hidden = false;
      elFoot.textContent = '截图失败：' + (shot.error || '未知原因');
      clearInterval(shotPolling); shotPolling = null;
      return;
    }
    if (shot.ts && shot.ts !== lastShotTs) {
      lastShotTs = shot.ts;
      elShot.src = '/api/shot?t=' + shot.ts;
      elShot.hidden = false;
      elEmpty.hidden = true;
      elLoading.hidden = true;
      elFoot.textContent = '更新于 ' + new Date(shot.ts * 1000).toLocaleTimeString() +
        (shot.ms ? '，耗时 ' + fmt(shot.ms) : '') +
        '。HDMI 信号源下会是黑屏（硬件叠加层）。';
      if (shotPolling) { clearInterval(shotPolling); shotPolling = null; }
    }
  }

  $('#btn-shot').addEventListener('click', function () {
    shotStart = Date.now();
    elEmpty.hidden = true;
    elLoading.hidden = false;
    $('#btn-shot').disabled = true;
    post('/api/shot', {}).then(function () {
      if (shotPolling) return;
      shotPolling = setInterval(function () {
        api('/api/status').then(function (s) { onShotStatus(s.shot); }).catch(function () { });
      }, 1500);
    }).catch(function () {
      toast('连不上后端', true);
      $('#btn-shot').disabled = false;
      elLoading.hidden = true;
    });
  });

  // ── 状态轮询 ────────────────────────────────────────────────────────
  function renderStatus(s) {
    elOffline.hidden = true;
    var link = elLink;
    if (s.connected) {
      link.className = 'pill ok';
      link.querySelector('span').textContent = '已连接';
      elSub.textContent = (s.model || '电视') + ' · ' + (s.serial || '') +
        (s.wake === 'Awake' ? ' · 屏幕亮' : s.wake ? ' · ' + s.wake : '');
    } else {
      link.className = 'pill bad';
      link.querySelector('span').textContent = '未连接';
      elSub.textContent = s.error || '电视未连接';
    }
    elFocus.textContent = s.focus_label || '未知界面';
    elFocus.title = s.focus || '';
    curVol = (s.volume === null || s.volume === undefined) ? null : s.volume;
    curMuted = !!s.muted;
    paintVol();
    if (s.shot) onShotStatus(s.shot);
  }

  var polling = false;
  function poll() {
    polling = true;
    api('/api/status').then(function (s) {
      renderStatus(s);
    }).catch(function () {
      elOffline.hidden = false;
      elLink.className = 'pill bad';
      elLink.querySelector('span').textContent = '后端离线';
    }).then(function () {
      polling = false;
    });
  }

  poll();
  setTimeout(loadApps, 400);          // 让状态先出来，应用列表稍后补
  setInterval(function () { if (!polling) poll(); }, 4000);

  // ── 键盘 ────────────────────────────────────────────────────────────
  var KEYMAP = {
    ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
    Enter: 'ok', Escape: 'back', Backspace: 'back',
    ' ': 'play_pause', '+': 'vol_up', '=': 'vol_up', '-': 'vol_down',
    h: 'home', H: 'home', m: 'mute', M: 'mute', b: 'back', B: 'back'
  };

  document.addEventListener('keydown', function (e) {
    var tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea') return;
    var key = KEYMAP[e.key];
    if (!key) return;
    e.preventDefault();
    if (e.repeat) return;                       // 系统重复先不管，避免刷屏
    var btn = document.querySelector('[data-key="' + key + '"]');
    press(key, btn, e.shiftKey);
  });
})();
