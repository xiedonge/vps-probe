'use strict';
const el = id => document.getElementById(id);
const set = (id, value) => { el(id).textContent = value; };
const pct = n => Number.isFinite(n) ? n.toFixed(1) + '%' : '—';
function bytes(n) {
  if (!Number.isFinite(n)) return '—';
  const u = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i > 0 && n < 100 ? 1 : 0) + ' ' + u[i];
}
const rate = n => Number.isFinite(n) ? bytes(n) + '/s' : '—';
const ratio = (used, total) => total > 0 ? 100 * used / total : null;
const stateLabel = {
  active: '运行中', inactive: '未运行', failed: '失败', activating: '启动中',
  deactivating: '停止中', reloading: '重载中', 'not-found': '服务不存在',
  present: '已绑定', absent: '未发现', unknown: '无法读取'
};
function uptime(s) {
  if (!Number.isFinite(s)) return '—';
  return Math.floor(s / 86400) + ' 天 ' + Math.floor(s % 86400 / 3600) + ' 小时 ' + Math.floor(s % 3600 / 60) + ' 分钟';
}
function line(rows, key) {
  if (rows.length < 2) return '';
  let path = '', prev = false;
  rows.forEach((r, i) => {
    const v = r[key];
    if (!Number.isFinite(v)) { prev = false; return; }
    const x = 1 + 518 * i / (rows.length - 1);
    const y = 118 - 1.16 * Math.max(0, Math.min(100, v));
    path += (prev ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1) + ' ';
    prev = true;
  });
  return path;
}
function renderTraffic(t) {
  const elRows = el('trafficRows');
  elRows.replaceChildren();
  if (!t || t.state === 'disabled') {
    el('clients').hidden = true;
    return;
  }
  el('clients').hidden = false;
  set('trafficTotals', '');
  set('trafficAlert', '');
  if (t.state !== 'ok' && t.state !== 'stale') {
    set('trafficMeta', t.state === 'missing' ? '等待采集器写出数据，请检查采集服务。' :
      '未能读取流量快照，请检查文件和面板权限。');
    return;
  }
  const stamp = n => new Date(n * 1000).toLocaleString('zh-CN', {hour12:false});
  set('trafficMeta', t.iface + ' · ' + t.ports.join(' / ') + ' · 自 ' + stamp(t.started) +
    ' 累计 · 刷新于 ' + stamp(t.timestamp));
  set('trafficTotals', t.tracked + ' 个已记录 IP · ↑ ' + bytes(t.total_up) + ' · ↓ ' +
    bytes(t.total_down) + ' · 合计 ' + bytes(t.total_up + t.total_down));
  const warnings = [];
  if (t.state === 'stale') warnings.push('采集快照已过期，以下不是最新数据。');
  if (t.kernel_drops > 0) warnings.push('采集队列累计漏收 ' + t.kernel_drops + ' 个包，流量可能偏低。');
  if (t.overflow) warnings.push('已达 IP 记录上限，新增来源计入「其他」。');
  set('trafficAlert', warnings.join(' '));
  const items = t.rows.slice();
  if (t.other_up || t.other_down) items.push({ip:'其他', up:t.other_up, down:t.other_down});
  for (const x of items) {
    const tr = document.createElement('tr');
    for (const v of [x.ip, bytes(x.up), bytes(x.down), bytes(x.up + x.down)]) {
      const td = document.createElement('td');
      td.textContent = v;
      tr.append(td);
    }
    elRows.append(tr);
  }
  if (!items.length && !warnings.length) set('trafficAlert', '暂未观察到匹配这些端口的公网客户端流量。');
}
function render(row) {
  renderTraffic(row.traffic);
  const ts = new Date(row.timestamp);
  const stale = Date.now() - ts.getTime() > Math.max(row.interval * 3, 25) * 1000;
  set('status', stale ? '采样过期' : '采样正常');
  el('status').className = stale ? 'badge bad' : 'badge good';
  set('host', row.host);
  set('meta', '已运行 ' + uptime(row.uptime) + ' · 上次采样 ' + ts.toLocaleTimeString('zh-CN', {hour12:false}));
  set('cpu', pct(row.cpu));
  set('load', '负载（1/5/15 分钟） ' + (row.load ? row.load.map(n => n.toFixed(2)).join(' / ') : '—'));
  const m = row.memory, d = row.disk, n = row.net;
  set('mem', pct(m ? ratio(m.used, m.total) : null));
  set('memDetail', m ? bytes(m.used) + ' / ' + bytes(m.total) + ' · Swap ' +
      (m.swap_total ? bytes(m.swap_used) + ' / ' + bytes(m.swap_total) : '未启用') : '无法读取');
  set('disk', pct(d ? ratio(d.used, d.used + d.available) : null));
  set('diskDetail', d ? d.path + ' · 可用 ' + bytes(d.available) + ' / 容量 ' + bytes(d.total) : '无法读取');
  set('net', n ? '↓ ' + rate(n.rx_rate) + '\n↑ ' + rate(n.tx_rate) : '—');
  set('netDetail', n ? n.iface + ' · 累计 ↓ ' + bytes(n.rx) + ' / ↑ ' + bytes(n.tx) : '未识别网卡，可指定 --iface');
  const rows = row.history;
  const minutes = rows.length > 1 ? (ts - new Date(rows[0].timestamp)) / 60000 : 0;
  set('range', rows.length > 1 ? rows.length + ' 个样本 · 近 ' + minutes.toFixed(1) + ' 分钟' : '正在积累样本…');
  el('cpuLine').setAttribute('d', line(rows, 'cpu'));
  el('memLine').setAttribute('d', line(rows, 'mem'));
  const checks = el('checks');
  const items = Object.entries(row.services).concat(Object.entries(row.ports));
  checks.replaceChildren();
  if (!items.length) {
    const li = document.createElement('li');
    li.textContent = '未配置检查项';
    checks.append(li);
  }
  for (const [name, state] of items) {
    const li = document.createElement('li'), label = document.createElement('span'), value = document.createElement('span');
    label.textContent = name;
    value.textContent = stateLabel[state] || '未知状态';
    value.className = ['active', 'present'].includes(state) ? 'good' :
      ['failed', 'inactive', 'absent', 'not-found'].includes(state) ? 'bad' : 'sub';
    li.append(label, value);
    checks.append(li);
  }
}
async function poll() {
  let delay = 3000;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch('/api/status', {cache:'no-store', signal:controller.signal});
    if (response.status === 503) {
      set('status', '等待首次采样');
    } else if (response.ok) {
      const row = await response.json();
      render(row);
      delay = Math.min(10000, row.interval * 1000);
    } else {
      throw new Error('HTTP ' + response.status);
    }
  } catch {
    set('status', '连接中断 · 重试中');
    el('status').className = 'badge bad';
  } finally {
    clearTimeout(timeout);
    setTimeout(poll, delay);
  }
}
poll();
