'use strict';
const $ = id => document.getElementById(id);
const dom = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
let state = { topics: [], nodes: [] };
let selected = '';
let detailRequest = 0;
const opened = new Set();

async function request(url, options) {
  const response = await fetch(url, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || '本地服务请求失败');
  return body;
}

function renderTree() {
  const query = $('search').value.trim().toLowerCase();
  const root = new Map();
  for (const node of state.nodes) {
    if (query && ![node.path, node.label].some(value => value?.toLowerCase().includes(query))) continue;
    const pieces = node.path.split('/');
    let shelf = root;
    for (const part of pieces.slice(0, -1)) {
      if (!shelf.has(part)) shelf.set(part, new Map());
      shelf = shelf.get(part);
    }
    shelf.set(pieces.at(-1), node);
  }
  if (!root.size) {
    $('tree').replaceChildren(dom('p', query ? '没有匹配的节点' : '导入后会在这里显示节点', 'meta'));
    return;
  }
  function render(branches, prefix = '') {
    const section = dom('div');
    for (const [name, child] of branches) {
      if (child instanceof Map) {
        const path = prefix + name;
        const group = dom('details');
        group.open = Boolean(query) || opened.has(path) || selected.startsWith(path + '/');
        group.addEventListener('toggle', () => {
          if (!query && group.isConnected) {
            if (group.open) opened.add(path);
            else opened.delete(path);
          }
        });
        group.append(dom('summary', name), render(child, path + '/'));
        section.append(group);
      } else {
        const button = dom('button');
        button.type = 'button';
        button.append(dom('span', child.label || name), dom('span', child.count, 'count'));
        if (child.path === selected) button.setAttribute('aria-current', 'true');
        button.addEventListener('click', () => {
          $('tree').querySelector('[aria-current]')?.removeAttribute('aria-current');
          button.setAttribute('aria-current', 'true');
          show(child.path).catch(error => { $('status').textContent = error.message; });
        });
        section.append(button);
      }
    }
    return section;
  }
  $('tree').replaceChildren(render(root));
}

function actionButton(label, handler) {
  const button = dom('button', label);
  button.type = 'button';
  button.addEventListener('click', async () => {
    try {
      await handler();
    } catch (error) {
      $('status').textContent = error.message;
    }
  });
  return button;
}

async function saveLeaf(path, action, text, fingerprint) {
  await request('/api/leaf', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({path, action, text, fingerprint})});
  await refresh();
  if (selected === path) await show(path);
}

function editNote(path, note) {
  const editor = $('note-editor');
  const field = $('note-text');
  const form = $('note-form');
  const submit = $('note-save');
  field.value = note.edited_text || note.summary || note.excerpt;
  $('note-error').textContent = '';
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    $('note-cancel').disabled = true;
    try {
      await saveLeaf(path, 'edit-note', field.value, note.fingerprint);
      editor.close();
    } catch (error) {
      $('note-error').textContent = error.message;
    } finally {
      submit.disabled = false;
      $('note-cancel').disabled = false;
    }
  };
  editor.showModal();
}

async function show(path, offset = 0) {
  selected = path;
  const requestId = ++detailRequest;
  const data = await request('/api/detail?' + new URLSearchParams({ path, offset }));
  if (requestId !== detailRequest) return;
  const article = $('detail');
  const leaf = state.nodes.find(node => node.path === path);
  if (offset === 0) {
    const label = leaf?.label || path.split('/').at(-1);
    const actions = dom('div', undefined, 'actions');
    actions.append(actionButton('重命名节点', async () => {
      const name = window.prompt('输入节点的新名称', label)?.trim();
      if (name && name !== label) await saveLeaf(path, 'rename', name);
    }), actionButton('删除节点', async () => {
      if (window.confirm('删除「' + label + '」及这个节点下的全部笔记？后续同步会跳过该节点。')) {
        await saveLeaf(path, 'delete');
      }
    }));
    article.replaceChildren(dom('p', path.split('/').slice(0, -1).join(' / '), 'breadcrumb'),
      dom('h1', label), actions);
  }
  article.querySelector('.more')?.remove();
  for (const note of data.notes) {
    const block = dom('section', undefined, 'note');
    if (note.summary || note.edited_text) {
      block.append(dom('div', note.edited_text ? '已手动编辑' : '本地 AI 笔记', 'meta'),
        dom('p', note.edited_text || note.summary));
      const evidence = dom('details');
      evidence.append(dom('summary', '查看原文摘录'), dom('p', note.excerpt));
      block.append(evidence);
    } else block.append(dom('p', note.excerpt));
    const meta = dom('div', new Date(note.recorded * 1000).toLocaleDateString() + ' · ' + note.sources + ' 个来源', 'meta');
    const source = /^chat:([A-Za-z0-9-]{8,120})$/.exec(note.source);
    if (source) {
      const link = dom('a', '打开原对话');
      link.href = 'https://chatgpt.com/c/' + source[1];
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      meta.append(' · ', link);
    }
    const actions = dom('div', undefined, 'actions');
    actions.append(actionButton('编辑笔记', () => editNote(path, note)), actionButton('删除笔记', async () => {
      if (window.confirm('删除这条笔记？同步同一条摘录时会跳过。')) {
        await saveLeaf(path, 'delete-note', undefined, note.fingerprint);
      }
    }));
    block.append(meta, actions);
    article.append(block);
  }
  if (offset + data.notes.length < (leaf?.count || 0)) {
    const more = dom('button', '加载更多', 'more');
    more.addEventListener('click', () => show(path, offset + data.notes.length).catch(error => { $('status').textContent = error.message; }));
    article.append(more);
  }
}

async function refresh(updateDetail = true) {
  const next = await request('/api/tree');
  const changed = JSON.stringify(state.nodes) !== JSON.stringify(next.nodes);
  state = next;
  $('mode').textContent = state.model ? '本地 AI 语义归类 · ' + state.model : '关键词模式 · 零模型 Token';
  if (changed || !$('tree').hasChildNodes()) renderTree();
  if (!updateDetail || !selected) return;
  if (state.nodes.some(node => node.path === selected)) {
    // Preserve pagination and visible read position during polling.
    if (changed) await show(selected);
  } else {
    selected = '';
    ++detailRequest;
    $('detail').replaceChildren(dom('h1', '你的技术知识树'), dom('p', '在左侧选择一个知识节点。'));
  }
}

const keys = value => value.split(/[,，]/).map(key => key.trim()).filter(Boolean);
async function saveTopic(topic) {
  await request('/api/topic', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(topic)});
  await refresh();
}

function renderTopics() {
  const list = $('topic-list');
  list.replaceChildren();
  for (const topic of state.topics) {
    const row = dom('form', undefined, 'topic-row');
    const label = dom('label');
    const enabled = dom('input');
    enabled.type = 'checkbox';
    enabled.checked = topic.enabled;
    label.append(enabled, topic.name);
    const keywords = dom('input');
    keywords.value = topic.keywords.join(', ');
    keywords.setAttribute('aria-label', topic.name + ' 的自定义关键词');
    keywords.placeholder = '自定义关键词';
    const button = dom('button', '保存');
    async function update() {
      button.disabled = true;
      try {
        await saveTopic({...topic, enabled: enabled.checked, keywords: keys(keywords.value)});
        $('topic-status').textContent = '已保存 ' + topic.name;
      } catch (error) {
        $('topic-status').textContent = error.message;
      } finally {
        button.disabled = false;
      }
    }
    row.addEventListener('submit', event => { event.preventDefault(); update(); });
    enabled.addEventListener('change', update);
    row.append(label, keywords, button);
    list.append(row);
  }
}

$('search').addEventListener('input', renderTree);
$('note-cancel').addEventListener('click', () => $('note-editor').close());
$('settings').addEventListener('click', () => {
  renderTopics();
  $('topic-status').textContent = '';
  $('topic-dialog').showModal();
});
$('add-topic').addEventListener('submit', async event => {
  event.preventDefault();
  const name = $('new-topic').value.trim();
  if (state.topics.some(topic => topic.name.toLowerCase() === name.toLowerCase())) {
    $('topic-status').textContent = '该主题已经存在';
    return;
  }
  try {
    await saveTopic({name, enabled: true, keywords: keys($('new-keywords').value)});
    event.target.reset();
    renderTopics();
    $('topic-status').textContent = '已添加 ' + name;
  } catch (error) {
    $('topic-status').textContent = error.message;
  }
});
$('upload').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', async () => {
  const file = $('file').files[0];
  if (!file) return;
  $('upload').disabled = true;
  $('status').textContent = '正在本地读取 ' + file.name;
  try {
    const totals = await request('/api/import', {
      method: 'POST', headers: {'X-Knowledge-File': '?' + new URLSearchParams({name: file.name})},
      body: file,
    });
    $('status').textContent = `导入完成。更新 ${totals.updated}，重复 ${totals.unchanged}，忽略 ${totals.ignored}，无法处理 ${totals.failed}。` +
      (totals.deferred ? ` ${totals.deferred} 条待 AI 归类。请确认本地模型可用或额度已恢复后再次导入。` : '');
    await refresh();
    if (selected) await show(selected);
  } catch (error) {
    $('status').textContent = error.message;
  } finally {
    $('upload').disabled = false;
    $('file').value = '';
  }
});
refresh().catch(error => { $('status').textContent = error.message; });
setInterval(() => {
  if (!document.hidden && !$('upload').disabled) refresh().catch(() => {});
}, 5000);
