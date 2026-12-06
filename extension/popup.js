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

async function sendToActiveChat(button) {
  button.disabled = true;
  $('status').textContent = '正在检查当前对话…';
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const outcome = tab?.id === undefined ? null :
      await chrome.tabs.sendMessage(tab.id, {type: 'sync-current-chat'}, {frameId: 0});
    $('status').textContent = outcome?.status || '请在 Chrome 打开一条 ChatGPT 对话。';
    return outcome;
  } catch (error) {
    $('status').textContent = /receiving end does not exist/i.test(error.message) ?
      'Chrome 未在这条对话加载扩展脚本。请刷新这个 ChatGPT 标签页后重试。' :
      '同步中断，Chrome 返回：' + error.message;
  } finally {
    button.disabled = false;
  }
}

$('sync').addEventListener('click', () => sendToActiveChat($('sync')));
$('paste-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('save-answer');
  button.disabled = true;
  $('status').textContent = '正在把粘贴的回答交给本地服务…';
  try {
    const outcome = await chrome.runtime.sendMessage({type: 'save-pasted-answer', answer: $('answer').value});
    $('status').textContent = outcome?.status || '扩展后台未返回保存结果。';
    if (outcome?.ok) $('answer').value = '';
  } catch (error) {
    $('status').textContent = '扩展后台未响应：' + error.message;
  } finally {
    button.disabled = false;
  }
});
