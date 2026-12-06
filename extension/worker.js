'use strict';
const protectedStorage = chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});
const sourceId = pathname => {
  const route = /(?:^|\/)c\/([A-Za-z0-9-]{8,120})\/?$/.exec(pathname);
  return route?.[1];
};

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message?.type === 'save-pasted-answer' && sender.id === chrome.runtime.id &&
      sender.url === chrome.runtime.getURL('popup.html')) {
    savePastedAnswer(message.answer).then(reply, () => reply({ok: false, status: '扩展后台保存失败。'}));
    return true;
  }
  if (!['enabled', 'capture'].includes(message?.type) || !sender.tab || sender.frameId !== 0) return;
  let page;
  try { page = new URL(sender.url); } catch { return; }
  if (page.origin !== 'https://chatgpt.com') return;
  handle(message, page).then(reply, () => reply({ok: false}));
  return true;
});

async function handle(message, page) {
  await protectedStorage;
  const {enabled, token} = await chrome.storage.local.get(['enabled', 'token']);
  if (message.type === 'enabled') return {enabled: Boolean(enabled && token)};
  const turns = message.turns;
  if (!enabled || !validToken(token) ||
      !sourceId(page.pathname) || sourceId(page.pathname) !== message.id ||
      !Array.isArray(turns) || !turns.length || turns.length > 4 ||
      turns.some(turn => !turn || typeof turn.id !== 'string' || turn.id.length > 128 ||
        typeof turn.prompt !== 'string' || turn.prompt.length > 24_000 ||
        typeof turn.answer !== 'string' || turn.answer.length > 24_000 ||
        (turn.previous_prompt !== undefined && (typeof turn.previous_prompt !== 'string' || turn.previous_prompt.length > 350)))) {
    return {ok: false, status: '对话已切换，或同步设置尚未准备好。'};
  }
  return sendCapture('/api/capture', {id: message.id, turns}, token);
}

function validToken(token) { return /^[A-Za-z0-9_-]{43}$/.test(token || ''); }

async function savePastedAnswer(answer) {
  if (typeof answer !== 'string' || !answer.trim() || answer.length > 24_000) {
    return {ok: false, status: '请粘贴 1–24000 字符的回答。'};
  }
  await protectedStorage;
  const {token} = await chrome.storage.local.get('token');
  if (!validToken(token)) return {ok: false, status: '请先保存本地服务配对密钥。'};
  return sendCapture('/api/paste', {answer: answer.trim()}, token, true);
}

async function sendCapture(path, data, token, manual = false) {
  try {
    const response = await fetch('http://127.0.0.1:8765' + path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
      body: JSON.stringify(data),
      credentials: 'omit',
      redirect: 'error',
      signal: AbortSignal.timeout(45_000),
    });
    if (!response.ok) {
      const status = response.status === 403 ? '配对失败，请检查密钥。' : manual && response.status === 404 ?
        '本地服务版本较旧，请更新并重启 KnowledgeTree AI。' :
        '本地服务未接受此次同步（HTTP ' + response.status + '）。';
      await chrome.storage.local.set({status});
      return {ok: false, status};
    }
    const stats = await response.json();
    if (stats.deferred) {
      const status = manual ? '本地 AI 暂时无法完成归类。输入已保留，请稍后再次保存。' :
        '有对话等待本地 AI 归类，将自动重试。';
      await chrome.storage.local.set({status});
      return {ok: false, deferred: true, status};
    }
    const status = manual ? (stats.updated ? '已将这条回答保存到知识树。' :
      stats.unchanged ? '这条回答已处理过。' : '这条回答没有匹配启用的主题。') :
      '最近同步 ' + new Date().toLocaleTimeString() + ' · 新增或更新 ' + stats.updated +
      ' · 已处理 ' + stats.unchanged + ' · 跳过 ' + stats.ignored;
    await chrome.storage.local.set({status});
    return {ok: true, stats, status};
  } catch {
    const status = '无法连接本地服务，请确认 KnowledgeTree AI 正在运行。';
    await chrome.storage.local.set({status});
    return {ok: false, status};
  }
}
