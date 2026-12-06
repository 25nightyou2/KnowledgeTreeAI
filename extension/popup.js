'use strict';
const $ = id => document.getElementById(id);
async function readSettings() {
  await chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});
  const {enabled, token, status} = await chrome.storage.local.get(['enabled', 'token', 'status']);
  $('enabled').checked = Boolean(enabled);
  $('token').placeholder = token ? '已保存，留空则沿用' : '粘贴终端显示的密钥';
  $('status').textContent = status || '请先保存配对设置。';
}
$('pair').addEventListener('submit', async event => {
  event.preventDefault();
  const {token: saved} = await chrome.storage.local.get('token');
  const token = $('token').value.trim() || saved || '';
  const enabled = $('enabled').checked;
  if ((enabled || token) && !/^[A-Za-z0-9_-]{43}$/.test(token)) {
    $('status').textContent = '请输入终端显示的完整密钥。';
    return;
  }
  const status = enabled ? '自动整理已开启' : '自动整理已暂停';
  await chrome.storage.local.set({token, enabled, status});
  $('token').value = '';
  await readSettings();
});
chrome.storage.onChanged.addListener(changes => {
  if (changes.status) $('status').textContent = changes.status.newValue || '';
});
readSettings();

async function sendToActiveChat(button, message) {
  button.disabled = true;
  $('status').textContent = '正在检查当前对话…';
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const outcome = tab?.id === undefined ? null : await chrome.tabs.sendMessage(tab.id, message);
    $('status').textContent = outcome?.status || '请在 Chrome 打开一条 ChatGPT 对话。';
    return outcome;
  } catch {
    $('status').textContent = '当前页面未连接扩展。请刷新 ChatGPT 对话后重试。';
  } finally {
    button.disabled = false;
  }
}

$('sync').addEventListener('click', () => sendToActiveChat($('sync'), {type: 'sync-current-chat'}));
$('paste-form').addEventListener('submit', async event => {
  event.preventDefault();
  const outcome = await sendToActiveChat($('save-answer'), {type: 'save-pasted-answer', answer: $('answer').value});
  if (outcome?.ok) $('answer').value = '';
});
