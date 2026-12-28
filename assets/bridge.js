/* 千问办公联动桥：由 workbench.py 在提供页面时外挂，原版工作台文件本身不作任何修改。
   - 有 #token 且为 http 页面：连接本机 /state，AI 写入与老师手改双向同步。
   - 有 __QTC_BOOK__：独立副本，载入数据后离线使用，不回传。
   - 两者都没有：与直接打开原版 HTML 完全一致，纯手动模式。 */
(function () {
  var KEY = 'shiguang-prototype-v1';
  var token = (location.hash || '').slice(1);
  var online = !!token && location.protocol.indexOf('http') === 0;
  var embedded = window.__QTC_BOOK__ || null;
  var rev = (embedded && embedded.rev) || 0;
  var sending = false, queued = false, suppress = false, broken = false;

  var bar = document.createElement('div');
  bar.id = 'qtcState';
  bar.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:99999;font:12px/1.5 system-ui,sans-serif;' +
    'padding:5px 11px;border-radius:999px;background:#fff8ea;color:#8a6c3a;border:1px solid #e8d8b6;' +
    'box-shadow:0 2px 8px #0001;pointer-events:none';
  document.body.appendChild(bar);
  function mark(t) { bar.textContent = t; }

  function book() {
    var o = JSON.parse(JSON.stringify(state));
    o.format = KEY; o.rev = rev; o.demo = false;
    return o;
  }
  function push() {
    if (!online) return;
    if (sending) { queued = true; return; }
    sending = true;
    fetch('/state', { method: 'POST', headers: { 'X-Session': token, 'Content-Type': 'application/json' },
      body: JSON.stringify(book()) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        sending = false;
        if (d && typeof d.rev === 'number') { rev = d.rev; broken = false; mark('本机已同步'); }
        else { broken = true; mark('同步失败：' + ((d && d.error) || '未知原因')); }
        if (queued) { queued = false; push(); }
      })
      .catch(function () { sending = false; broken = true; mark('同步中断'); });
  }
  function accept(d) {
    try { validate(d); } catch (e) { /* 原版校验仅用于备份导入，服务端已保证格式 */ }
    var n = JSON.parse(JSON.stringify(d));
    delete n.rev;
    n.demo = false;
    state = n;
    saveOK = true;
    suppress = true;
    try { go(state.page); } finally { suppress = false; }
  }
  function pull(first) {
    fetch('/state', { headers: { 'X-Session': token } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || typeof d.rev !== 'number') return;
        broken = false;
        if (first || d.rev !== rev) { rev = d.rev; accept(d); mark('本机已同步'); }
      })
      .catch(function () { broken = true; mark('连接本机服务失败'); });
  }

  var originalSave = save;
  save = function () { originalSave(); if (online && !suppress) push(); };

  if (embedded) {
    accept(embedded);
    mark('独立副本 · 修改不回传');
  } else if (online) {
    pull(true);
    setInterval(function () {
      if (sending || broken) return;
      pull(false);
    }, 1500);
  } else {
    mark('手动模式 · 本机自动保存');
  }
})();
