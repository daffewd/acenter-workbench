(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const API = '/api/net/status';
  const POLL_MS = 1000;
  const CHART_WINDOW = 120;      // 折线图展示最近 120 秒

  let timer = null;
  let fails = 0;
  let busy = false;
  let last = null;

  const COLORS = {
    gw: getCss('--green', '#34c759'),
    wan: getCss('--blue', '#0a84ff'),
    ovs: getCss('--purple', '#5e5ce6'),
    grid: 'rgba(60,60,67,0.08)',
    text: '#a1a1a6'
  };

  function getCss(name, fallback) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }

  function fmt(v, digits) {
    if (v === null || v === undefined || Number.isNaN(v)) return '--';
    if (digits === 0) return String(Math.round(v));
    return v >= 100 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, '');
  }

  function latencyClass(kind, v) {
    if (v === null || v === undefined) return '';
    if (kind === 'gw') return v <= 10 ? 'ok' : (v <= 40 ? 'warn' : 'bad');
    if (kind === 'ovs') return v <= 150 ? 'ok' : (v <= 400 ? 'warn' : 'bad');
    return v <= 60 ? 'ok' : (v <= 150 ? 'warn' : 'bad');
  }

  function setColor(el, kind, v) {
    const c = latencyClass(kind, v);
    el.style.color = c === 'ok' ? '#248a3d' : c === 'warn' ? '#c93400' : c === 'bad' ? '#d70015' : '';
  }

  /* ── 折线图 ───────────────────────────────────────── */
  function fit(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || canvas.parentElement.clientWidth;
    const h = canvas.clientHeight || 32;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  function drawSpark(canvas, values, color) {
    const { ctx, w, h } = fit(canvas);
    ctx.clearRect(0, 0, w, h);
    const nums = values.filter((v) => v !== null && v !== undefined);
    if (nums.length < 2) return;
    const max = Math.max(...nums) * 1.15 || 1;
    const step = w / Math.max(1, values.length - 1);
    const y = (v) => h - 3 - (v / max) * (h - 6);

    ctx.beginPath();
    let started = false;
    values.forEach((v, i) => {
      if (v === null || v === undefined) { started = false; return; }
      const x = i * step;
      if (!started) { ctx.moveTo(x, y(v)); started = true; } else { ctx.lineTo(x, y(v)); }
    });
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.lineJoin = 'round';
    ctx.stroke();

    // 末端点
    for (let i = values.length - 1; i >= 0; i--) {
      if (values[i] !== null && values[i] !== undefined) {
        ctx.beginPath();
        ctx.arc(i * step, y(values[i]), 2.1, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        break;
      }
    }
  }

  function drawChart(history) {
    const canvas = $('chart');
    const { ctx, w, h } = fit(canvas);
    ctx.clearRect(0, 0, w, h);
    const pts = (history || []).slice(-CHART_WINDOW);
    if (pts.length < 2) {
      ctx.fillStyle = COLORS.text;
      ctx.font = '12px -apple-system, "Microsoft YaHei", sans-serif';
      ctx.fillText('正在采集数据…', 12, h / 2);
      return;
    }

    const padL = 38, padR = 10, padT = 10, padB = 22;
    const iw = w - padL - padR;
    const ih = h - padT - padB;

    let max = 0;
    pts.forEach((p) => { max = Math.max(max, p.gw || 0, p.wan || 0, p.ovs || 0); });
    max = Math.max(50, Math.ceil(max * 1.15 / 50) * 50);

    // 网格与 Y 轴
    ctx.strokeStyle = COLORS.grid;
    ctx.fillStyle = COLORS.text;
    ctx.font = '10.5px -apple-system, "Microsoft YaHei", sans-serif';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const gy = padT + (ih * i) / 4;
      ctx.beginPath();
      ctx.moveTo(padL, gy);
      ctx.lineTo(w - padR, gy);
      ctx.stroke();
      const val = Math.round(max - (max * i) / 4);
      ctx.fillText(String(val), 8, gy + 3.5);
    }

    // X 轴刻度
    const xAt = (i) => padL + (iw * i) / (pts.length - 1);
    ctx.fillText('-' + (pts.length - 1) + 's', padL, h - 6);
    ctx.fillText('现在', w - padR - 22, h - 6);

    const series = [
      { key: 'ovs', color: COLORS.ovs },
      { key: 'wan', color: COLORS.wan },
      { key: 'gw', color: COLORS.gw }
    ];

    series.forEach((s) => {
      // 面积
      ctx.beginPath();
      let started = false;
      let firstX = 0, lastX = 0;
      pts.forEach((p, i) => {
        const v = p[s.key];
        if (v === null || v === undefined) { started = false; return; }
        const x = xAt(i);
        const y = padT + ih - (v / max) * ih;
        if (!started) { ctx.moveTo(x, y); firstX = x; started = true; } else { ctx.lineTo(x, y); }
        lastX = x;
      });
      if (started) {
        ctx.lineTo(lastX, padT + ih);
        ctx.lineTo(firstX, padT + ih);
        ctx.closePath();
        ctx.globalAlpha = 0.08;
        ctx.fillStyle = s.color;
        ctx.fill();
        ctx.globalAlpha = 1;
      }

      // 折线
      ctx.beginPath();
      started = false;
      pts.forEach((p, i) => {
        const v = p[s.key];
        if (v === null || v === undefined) { started = false; return; }
        const x = xAt(i);
        const y = padT + ih - (v / max) * ih;
        if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
      });
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 1.8;
      ctx.lineJoin = 'round';
      ctx.stroke();
    });
  }

  /* ── DOM 渲染 ─────────────────────────────────────── */
  function render(d) {
    last = d;
    const { gateway, wan, stats, wifi, proxy, outbound, history } = d;

    // 顶部
    $('stamp').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    const wifiOk = wifi.state === 'connected';
    $('head-sub').textContent = [
      wifi.ssid || '无 WiFi',
      wifi.band ? wifi.band + ' · 信道 ' + (wifi.channel || '--') : '',
      wifiOk ? '信号 ' + fmt(wifi.signal, 0) + '%' : '未连接'
    ].filter(Boolean).join(' · ');

    const linkPill = $('pill-link');
    linkPill.className = 'pill ' + (wifiOk ? 'ok' : 'bad');
    linkPill.lastElementChild.textContent = wifiOk ? '无线已连接' : '无线断开';

    const proxyOn = proxy.tun || proxy.sys_proxy;
    const proxyPill = $('pill-proxy');
    proxyPill.className = 'pill ' + (proxyOn ? 'warn' : 'ok');
    proxyPill.lastElementChild.textContent = proxy.tun ? 'TUN 代理' : (proxy.sys_proxy ? '系统代理' : '直连');

    // 指标
    $('gw-val').textContent = fmt(gateway.latency, 0);
    setColor($('gw-val'), 'gw', gateway.latency);
    $('gw-sub').textContent = gateway.ip || '未识别到内网网关';

    $('wan-val').textContent = fmt(wan.latency, 0);
    setColor($('wan-val'), 'wan', wan.latency);
    const best = (wan.targets || [])
      .filter((t) => t.group === 'domestic')
      .find((t) => t.latency !== null && t.latency === wan.latency);
    $('wan-sub').textContent = best ? '最快目标 ' + best.host : '国内多目标取最优';

    $('ovs-val').textContent = fmt(wan.overseas, 0);
    setColor($('ovs-val'), 'ovs', wan.overseas);
    const fastestOvs = (wan.targets || [])
      .filter((t) => t.group === 'overseas')
      .find((t) => t.latency !== null && t.latency === wan.overseas);
    $('ovs-sub').textContent = fastestOvs
      ? '最快 ' + fastestOvs.host + (fastestOvs.via === 'proxy' ? '（代理）' : '')
      : (proxy.mixed ? '探测中…' : '代理未启动，外网不可达');

    $('jitter-val').textContent = fmt(stats.jitter, 1);
    setColor($('jitter-val'), 'wan', stats.jitter === null ? null : stats.jitter * 2.5);
    $('loss-val').textContent = fmt(stats.loss, 1);
    $('loss-val').style.color = stats.loss > 5 ? '#d70015' : stats.loss > 1 ? '#c93400' : '#248a3d';
    $('loss-sub').textContent = '近 60 秒 · ' + stats.samples + ' 次采样';

    // 出口 IP
    $('exit-tag').textContent = proxy.tun ? 'TUN 代理' : '直连';
    const direct = outbound.direct, via = outbound.proxy;
    if (direct && direct.ok) {
      $('direct-ip').textContent = direct.ip;
      $('direct-meta').textContent = [direct.country, direct.region, direct.city, direct.isp].filter(Boolean).join(' · ')
        || '归属地未知';
      $('direct-meta').style.color = '';
    } else {
      $('direct-ip').textContent = '--';
      $('direct-meta').textContent = direct ? (direct.error || '查询失败') : '查询中…';
      $('direct-meta').style.color = '#d70015';
    }
    if (via && via.ok) {
      $('proxy-ip').textContent = via.ip;
      $('proxy-meta').textContent = [via.country, via.region, via.city, via.isp].filter(Boolean).join(' · ')
        || '归属地未知';
      $('proxy-meta').style.color = '';
    } else {
      $('proxy-ip').textContent = '--';
      $('proxy-meta').textContent = via ? (via.error || '查询失败') : '查询中…';
      $('proxy-meta').style.color = '#a1a1a6';
    }
    if (proxy.tun && direct && direct.ok && via && via.ok && direct.ip === via.ip) {
      $('direct-meta').textContent += '（已走 TUN，实际为代理出口）';
    }

    // WiFi
    $('wifi-tag').textContent = wifiOk ? '已连接' : (wifi.state === 'unknown' ? '--' : '未连接');
    $('wifi-ssid').textContent = wifi.ssid || '--';
    $('wifi-signal').textContent = wifi.signal !== null ? fmt(wifi.signal, 0) + '%' : '--';
    $('wifi-rate').textContent = (wifi.rx !== null || wifi.tx !== null)
      ? fmt(wifi.rx, 0) + ' / ' + fmt(wifi.tx, 0) + ' Mbps' : '--';
    $('wifi-ch').textContent = (wifi.channel !== null || wifi.band)
      ? (fmt(wifi.channel, 0) + ' / ' + (wifi.band || '--')) : '--';
    $('wifi-radio').textContent = wifi.radio || '--';

    // 代理状态
    $('proxy-tag').textContent = proxy.tun ? 'TUN 已开启' : (proxy.sys_proxy ? '系统代理已开启' : '当前直连');
    const chips = [
      { text: 'TUN', on: proxy.tun },
      { text: '系统代理', on: proxy.sys_proxy },
      { text: '混合端口 :7890', on: proxy.mixed }
    ];
    $('proxy-chips').innerHTML = chips.map((c) =>
      '<span class="chip ' + (c.on ? 'on' : 'off') + '">' + c.text + (c.on ? ' 开' : ' 关') + '</span>'
    ).join('');

    const groups = [
      { key: 'domestic', label: '国内' },
      { key: 'overseas', label: '外网' }
    ];
    let html = '';
    groups.forEach((g) => {
      const list = (wan.targets || []).filter((t) => (t.group || 'domestic') === g.key);
      if (!list.length) return;
      html += '<div class="target-group">' + g.label + '</div>';
      html += list.map((t) => {
        const cls = latencyClass(g.key === 'overseas' ? 'ovs' : 'wan', t.latency);
        const val = t.latency !== null ? fmt(t.latency, 1) + ' ms'
          : (t.via === 'none' ? '未启动代理' : '超时');
        const tag = t.via === 'proxy' ? '<small>代理</small>' : '';
        return '<div class="target"><span>' + t.host + ':' + t.port + tag + '</span><b class="' + cls + '">' + val + '</b></div>';
      }).join('');
    });
    $('targets').innerHTML = html || '<div class="target"><span>等待采样…</span><b>--</b></div>';

    // 曲线
    const hist = history || [];
    drawChart(hist);
    drawSpark($('gw-spark'), hist.slice(-40).map((p) => p.gw), COLORS.gw);
    drawSpark($('wan-spark'), hist.slice(-40).map((p) => p.wan), COLORS.wan);
    drawSpark($('ovs-spark'), hist.slice(-40).map((p) => p.ovs), COLORS.ovs);
    drawSpark($('jitter-spark'), hist.slice(-40).map((p, i, a) =>
      i === 0 ? null : Math.abs((p.wan || 0) - (a[i - 1].wan || 0))), COLORS.wan);
    drawSpark($('loss-spark'), hist.slice(-40).map((p) => p.wan === null ? 100 : 0), '#ff3b30');
  }

  /* ── 轮询 ─────────────────────────────────────────── */
  async function poll() {
    if (busy) return;
    busy = true;
    try {
      const r = await fetch(API, { cache: 'no-store' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      render(await r.json());
      fails = 0;
      $('offline').classList.remove('show');
    } catch (e) {
      fails += 1;
      if (fails >= 3) $('offline').classList.add('show');
    } finally {
      busy = false;
    }
  }

  function start() {
    poll();
    timer = setInterval(poll, POLL_MS);
    window.addEventListener('resize', () => { if (last) render(last); });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { clearInterval(timer); timer = null; }
      else if (!timer) { poll(); timer = setInterval(poll, POLL_MS); }
    });
  }

  start();
})();
