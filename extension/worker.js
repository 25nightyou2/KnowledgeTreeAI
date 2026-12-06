'use strict';
const protectedStorage = chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});
const PASTE_ALARM = 'paste-jobs';
const PASTE_PREFIX = 'paste-job-';
let polling = false;
let quickPoll;
let quickPollUntil = 0;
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
  return sendCapture({id: message.id, turns}, token);
}

function validToken(token) { return /^[A-Za-z0-9_-]{43}$/.test(token || ''); }

async function savePastedAnswer(answer) {
  if (typeof answer !== 'string' || !answer.trim() || answer.length > 24_000) {
    return {ok: false, status: '请粘贴 1–24000 字符的回答。'};
  }
  await protectedStorage;
  const {token} = await chrome.storage.local.get('token');
  if (!validToken(token)) return {ok: false, status: '请先保存本地服务配对密钥。'};
  const jobId = crypto.randomUUID();
  const key = PASTE_PREFIX + jobId;
  try {
    await pasteRequest('/api/paste/jobs', {job_id: jobId, answer: answer.trim()}, token);
  } catch (error) {
    // If the request timed out after the server accepted it, recover by job ID.
    const accepted = await pasteRequest('/api/paste/status', {job_id: jobId}, token).catch(() => null);
    if (!accepted) {
      const status = error.status === 404 ? '请更新并重启本地服务后再提交。' :
        error.status === 403 ? '配对失败，请检查密钥。' : '本地服务未确认接收。请检查服务后重试。';
      await chrome.storage.local.set({pasteStatus: status});
      return {ok: false, status};
    }
  }
  const status = '已提交，后台正在处理。完成时会发送通知。';
  await chrome.storage.local.set({[key]: jobId, pasteStatus: status});
  quickPollUntil = Date.now() + 24_000;
  await schedulePastePoll();
  return {ok: true, status};
}

async function pasteRequest(path, data, token) {
  const response = await fetch('http://127.0.0.1:8765' + path, {
    method: 'POST', headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
    body: JSON.stringify(data), credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(4_000),
  });
  if (!response.ok) throw Object.assign(new Error('Local request failed'), {status: response.status});
  return response.json();
}

async function pendingPastes() {
  const stored = await chrome.storage.local.get(null);
  return [stored.token, Object.entries(stored).filter(([key]) => key.startsWith(PASTE_PREFIX))];
}

async function schedulePastePoll() {
  await chrome.alarms.create(PASTE_ALARM, {delayInMinutes: 0.5});
  if (!quickPoll && Date.now() < quickPollUntil) {
    quickPoll = setTimeout(() => {
      quickPoll = undefined;
      checkPasteJobs().catch(() => {});
    }, 1600);
  }
}

async function reportPaste(key, status, failed = false) {
  await chrome.storage.local.set({pasteStatus: status});
  try {
    await chrome.notifications.create(key, {type: 'basic', iconUrl: 'notification.png',
      title: failed ? 'KnowledgeTree AI · 导入未完成' : 'KnowledgeTree AI · 导入完成', message: status});
  } catch {
    // The status remains available in the popup if system notifications are disabled.
  }
  await chrome.storage.local.remove(key);
}

async function checkPasteJobs() {
  if (polling) return;
  polling = true;
  try {
    await protectedStorage;
    const [token, jobs] = await pendingPastes();
    for (const [key, jobId] of jobs) {
      if (!validToken(token)) break;
      try {
        const {state, result} = await pasteRequest('/api/paste/status', {job_id: jobId}, token);
        if (state === 'done') {
          const status = result?.updated ? '已保存到知识树。' : result?.unchanged ?
            '这条回答已处理过。' : '已处理，这条回答没有匹配启用的主题。';
          await reportPaste(key, status);
        } else if (state === 'failed') {
          await reportPaste(key, '本地 AI 未完成归类，请确认服务可用后重新提交。', true);
        }
      } catch (error) {
        if (error.status === 404) await reportPaste(key, '本地服务找不到这次任务，请重新提交。', true);
        else if (error.status === 403) await chrome.storage.local.set({pasteStatus: '等待恢复配对，重新保存密钥后会继续检查。'});
        else await chrome.storage.local.set({pasteStatus: '等待本地服务重新连接，稍后会继续检查。'});
      }
    }
  } finally {
    polling = false;
    const [, remaining] = await pendingPastes();
    if (remaining.length) await schedulePastePoll();
  }
}

chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === PASTE_ALARM) checkPasteJobs().catch(() => {});
});
chrome.runtime.onStartup.addListener(() => checkPasteJobs().catch(() => {}));
chrome.notifications.onClicked.addListener(id => {
  if (id.startsWith(PASTE_PREFIX)) chrome.tabs.create({url: 'http://127.0.0.1:8765/'});
});

async function sendCapture(data, token) {
  try {
    const response = await fetch('http://127.0.0.1:8765/api/capture', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
      body: JSON.stringify(data),
      credentials: 'omit',
      redirect: 'error',
      signal: AbortSignal.timeout(45_000),
    });
    if (!response.ok) {
      const status = response.status === 403 ? '配对失败，请检查密钥。' :
        '本地服务未接受此次同步（HTTP ' + response.status + '）。';
      await chrome.storage.local.set({status});
      return {ok: false, status};
    }
    const stats = await response.json();
    if (stats.deferred) {
      const status = '有对话等待本地 AI 归类，将自动重试。';
      await chrome.storage.local.set({status});
      return {ok: false, deferred: true, status};
    }
    const status = '最近同步 ' + new Date().toLocaleTimeString() + ' · 新增或更新 ' + stats.updated +
      ' · 已处理 ' + stats.unchanged + ' · 跳过 ' + stats.ignored;
    await chrome.storage.local.set({status});
    return {ok: true, stats, status};
  } catch {
    const status = '无法连接本地服务，请确认 KnowledgeTree AI 正在运行。';
    await chrome.storage.local.set({status});
    return {ok: false, status};
  }
}
