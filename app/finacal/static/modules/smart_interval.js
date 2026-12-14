/**
 * smart-interval.js — 智能轮询垫片（工作台 media / finacal 共用，内容保持一致）
 *
 * 解决什么问题
 *   两个子应用前端都有大量常驻 setInterval 轮询（media 1.5s~60s，finacal 2s~30s）。
 *   运行日志显示：即便深夜无人操作、或工作台窗口已最小化，这些轮询仍在持续打后端，
 *   造成「跨夜空转」——Flask 线程与 CPU 被无意义占用。
 *
 * 怎么解决（业务代码零改动）
 *   1) 页面不可见（document.hidden）→ 立即暂停所有被托管定时器，页面恢复可见时自动重启；
 *   2) 长时间无用户操作 → 自动降频：空闲 > 2 分钟间隔放大 3 倍，> 15 分钟放大 10 倍；
 *      任何鼠标 / 键盘 / 触摸 / 滚动操作立即恢复原速。
 *
 * 退出机制（怕被托管就用这两个）
 *   - window.setIntervalRaw(...)        走原生 setInterval，完全不受影响
 *   - fn.__keepAlive = true             该定时器不参与暂停与降频
 *   - 回调非函数、delay 非数字 → 直接透传原生
 *
 * 自检
 *   控制台执行：window.__smartIntervalStats()
 *   → { managed, running, hidden, idleTier, idleSeconds }
 *
 * 注意：本文件为普通脚本（非 ES module），既可用 <script src> 引入，
 *      也可用 import 引入（IIFE 在模块作用域内同样生效）。
 */
(function (global) {
  'use strict';

  if (global.__SMART_INTERVAL_INSTALLED__) return; // 幂等：重复引入只生效一次
  global.__SMART_INTERVAL_INSTALLED__ = true;

  var rawSI = global.setInterval.bind(global);
  var rawCI = global.clearInterval.bind(global);
  global.setIntervalRaw = rawSI; // 逃生通道

  var IDLE_MS = 2 * 60 * 1000;       // 空闲阈值
  var LONG_IDLE_MS = 15 * 60 * 1000; // 深度空闲阈值
  var IDLE_FACTOR = 3;               // 空闲后间隔放大倍数
  var LONG_IDLE_FACTOR = 10;         // 深度空闲后放大倍数
  var ACTIVITY_EVENTS = ['mousemove', 'mousedown', 'keydown', 'wheel',
                         'touchstart', 'click', 'focus'];

  var timers = new Map();   // syntheticId -> timer
  var nextId = 900000000;   // 起始序号远离原生 id，避免与原生定时器 id 撞车
  var idleTier = 0;         // 0 正常 / 1 空闲 / 2 深度空闲
  var lastActivity = Date.now();

  function factor() {
    return idleTier === 2 ? LONG_IDLE_FACTOR : (idleTier === 1 ? IDLE_FACTOR : 1);
  }

  function effectiveDelay(t) {
    return t.keepAlive ? t.delay : Math.round(t.delay * factor());
  }

  function startTimer(t) {
    if (t.nativeId != null) return;
    if (global.document && global.document.hidden) return; // 不可见时不启动
    var args = [t.fn, effectiveDelay(t)].concat(t.args);
    t.nativeId = rawSI.apply(global, args);
  }

  function stopTimer(t) {
    if (t.nativeId == null) return;
    rawCI(t.nativeId);
    t.nativeId = null;
  }

  // 统一按当前状态（可见性 + 空闲档位）重建所有被托管定时器
  function applyToAll() {
    timers.forEach(function (t) {
      if (t.keepAlive) return;
      if (global.document && global.document.hidden) {
        stopTimer(t);
        return;
      }
      stopTimer(t);
      startTimer(t);
    });
  }

  global.setInterval = function (fn, delay) {
    if (typeof fn !== 'function' || typeof delay !== 'number') {
      return rawSI.apply(global, arguments);
    }
    var t = {
      fn: fn,
      delay: delay,
      args: Array.prototype.slice.call(arguments, 2),
      keepAlive: fn.__keepAlive === true,
      nativeId: null
    };
    var sid = nextId++;
    timers.set(sid, t);
    startTimer(t);
    return sid;
  };

  global.clearInterval = function (id) {
    if (timers.has(id)) {
      var t = timers.get(id);
      stopTimer(t);
      timers.delete(id);
      return;
    }
    return rawCI(id);
  };

  // 空闲自检：用原生定时器，避免被自己托管
  rawSI(function () {
    var idleFor = Date.now() - lastActivity;
    var tier = idleFor > LONG_IDLE_MS ? 2 : (idleFor > IDLE_MS ? 1 : 0);
    if (tier !== idleTier) {
      idleTier = tier;
      applyToAll();
    }
  }, 20000);

  function onActivity() {
    lastActivity = Date.now();
    if (idleTier !== 0) {
      idleTier = 0;
      applyToAll();
    }
  }
  ACTIVITY_EVENTS.forEach(function (ev) {
    global.addEventListener(ev, onActivity, { passive: true, capture: true });
  });

  if (global.document) {
    global.document.addEventListener('visibilitychange', function () {
      if (global.document.hidden) {
        timers.forEach(function (t) {
          if (!t.keepAlive) stopTimer(t);
        });
      } else {
        lastActivity = Date.now();
        idleTier = 0;
        applyToAll();
      }
    });
  }

  global.__smartIntervalStats = function () {
    var running = 0;
    timers.forEach(function (t) { if (t.nativeId != null) running++; });
    return {
      managed: timers.size,
      running: running,
      hidden: global.document ? global.document.hidden : false,
      idleTier: idleTier,
      idleSeconds: Math.round((Date.now() - lastActivity) / 1000)
    };
  };
})(window);
