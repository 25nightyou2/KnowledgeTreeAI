'use strict';
(() => {
  const turnSelector = '[data-message-author-role="user"],[data-message-author-role="assistant"]';
  const containerSelector = '[data-turn="user"],[data-turn="assistant"],[data-testid^="conversation-turn-"]';
  const messageSelector = turnSelector + ',' + containerSelector;
  const hiddenSelector = '[hidden],[aria-hidden="true"],[inert]';
  const stopSelector = '[data-testid="stop-button"],[data-testid="composer-stop-button"]';
  const sent = new Map();
  let timer;
  let inFlight = false;
  let lastRoute = '';
  let lastFirst = '';
  let blockedFirst = '';
  let dirty = true;
  let nextAttempt = 0;
  let observerRoot;

  function schedule(delay = 2200) {
    dirty = true;
    clearTimeout(timer);
    timer = setTimeout(clearSettledTimer, delay);
  }

  function visible(node) {
    if (node.closest(hiddenSelector)) return false;
    const style = getComputedStyle(node);
    return style.visibility !== 'hidden' && style.visibility !== 'collapse' &&
      (style.display === 'contents' || node.getClientRects().length > 0);
  }

  function messageFrom(node) {
    if (!visible(node)) return null;
    const author = node.dataset.messageAuthorRole;
    const authors = author ? [node] : [...node.querySelectorAll(turnSelector)].filter(visible);
    let role = author || node.dataset.turn || authors[0]?.dataset.messageAuthorRole;
    if (!role) {
      const accessibleName = node.querySelector('h5.sr-only,h6.sr-only,[role="heading"].sr-only')?.textContent?.trim();
      if (/^(?:You said|你说|用户)\s*[:：]?$/i.test(accessibleName || '')) role = 'user';
      if (/^(?:ChatGPT said|ChatGPT 说|助手)\s*[:：]?$/i.test(accessibleName || '')) role = 'assistant';
    }
    if (role !== 'user' && role !== 'assistant') return null;
    const authorBox = authors.find(box => box.dataset.messageAuthorRole === role);
    const bodySelector = role === 'user' ? '[data-message-content],.user-message-bubble-color,.whitespace-pre-wrap' :
      '[data-message-content],.markdown,.prose';
    const contentRoot = authorBox || node;
    const blocks = [...contentRoot.querySelectorAll(bodySelector)].filter(block => {
      const parentBlock = block.parentElement?.closest(bodySelector);
      return visible(block) && (!parentBlock || !contentRoot.contains(parentBlock));
    });
    const body = blocks.length ? blocks : authorBox ? [authorBox] : [];
    const text = body.map(block => (block.innerText || block.textContent || '').trim()).filter(Boolean)
      .join('\n\n').slice(0, 24_000);
    if (!text) return null;
    const id = (authorBox?.dataset.messageId || node.dataset.messageId || node.dataset.turnId || '').slice(0, 128);
    return {role, text, id};
  }

  function markedMessages(root) {
    const containers = [...root.querySelectorAll(containerSelector)];
    const messages = containers
      .filter(node => !node.parentElement?.closest(containerSelector))
      .map(messageFrom).filter(Boolean);
    if (messages.some(message => message.role === 'assistant')) return messages;
    return [...root.querySelectorAll(turnSelector)].map(messageFrom).filter(Boolean);
  }

  function readTurns(main) {
    let prompt = '';
    let previousPrompt = '';
    const turns = [];
    // The first main landmark is not always where the chat renders. The document
    // fallback still requires message markers and never reads the whole page.
    const primary = main ? markedMessages(main) : [];
    const messages = primary.some(message => message.role === 'assistant') ? primary : markedMessages(document);
    for (const {role, text, id} of messages) {
      if (role === 'user') {
        previousPrompt = prompt.slice(0, 350);
        prompt = text;
      } else {
        // A question above the rendered history can be absent. The explicitly
        // labeled answer still goes through the normal topic filter on its own.
        turns.push({id, prompt, answer: text, previous_prompt: previousPrompt});
      }
    }
    return turns;
  }

  function conversationId() {
    return /(?:^|\/)c\/([A-Za-z0-9-]{8,120})\/?$/.exec(location.pathname)?.[1] || '';
  }

  function conversationRegion() {
    return document.querySelector('main') || document.querySelector('[role="main"]');
  }

  async function scan(manual = false) {
    if (inFlight) return {status: '已有一批问答在同步，请稍等。'};
    if (!manual && (!dirty || Date.now() < nextAttempt)) return;
    const id = conversationId();
    const main = conversationRegion();
    if (!id) return {status: '请打开一条已保存的 ChatGPT 对话。'};
    if ([...document.querySelectorAll(stopSelector)].some(node =>
      node.getClientRects().length && !node.closest('[hidden],[aria-hidden="true"]'))) {
      return {status: '回答正在生成。请等它结束后再同步。'};
    }
    inFlight = true;
    try {
      const {enabled} = (await chrome.runtime.sendMessage({type: 'enabled'})) || {};
      if (id !== conversationId()) return {status: '当前对话已切换，请在新对话里重试。'};
      if (!enabled) {
        sent.clear();
        nextAttempt = Date.now() + 5000;
        return {status: '请保存有效的配对密钥并勾选自动整理。'};
      }
      const turns = readTurns(main);
      if (!turns.length) return {status: '页面识别失败。复制这条回答，再点「粘贴回答」即可保存。'};
      const first = turns[0].id || turns[0].prompt + '\n' + turns[0].answer;
      if (id !== lastRoute) {
        blockedFirst = lastFirst;
        lastRoute = id;
        sent.clear();
      }
      if (blockedFirst && first === blockedFirst) return {status: '当前页面还在切换对话，请稍等。'};
      blockedFirst = '';
      lastFirst = first;
      dirty = false;
      const pending = [];
      for (const [position, turn] of turns.entries()) {
        const mark = turn.id || String(position);
        const bytes = new TextEncoder().encode(JSON.stringify(turn));
        const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)).join(',');
        if (manual || sent.get(mark) !== hash) pending.push({mark, hash, turn});
      }
      const totals = {updated: 0, unchanged: 0, ignored: 0};
      for (let i = 0; i < pending.length; i += 3) {
        if (id !== conversationId()) {
          schedule();
          return {status: '当前对话已切换，请在新对话里重试。'};
        }
        const batch = pending.slice(i, i + 3);
        const result = await chrome.runtime.sendMessage({type: 'capture', id, turns: batch.map(item => item.turn)});
        if (!result?.ok) {
          nextAttempt = Date.now() + (result?.deferred ? 60_000 : 12_000);
          dirty = true;
          return {status: result?.status || '扩展未收到本地服务的处理结果。'};
        }
        for (const key of Object.keys(totals)) totals[key] += result.stats?.[key] || 0;
        for (const {mark, hash} of batch) sent.set(mark, hash);
      }
      return {status: '同步完成 · 新增或更新 ' + totals.updated +
        ' · 已处理 ' + totals.unchanged + ' · 跳过 ' + totals.ignored};
    } catch {
      nextAttempt = Date.now() + 12_000;
      dirty = true;
      return {status: '扩展后台未响应，请在扩展页面重新加载后刷新对话。'};
    } finally {
      inFlight = false;
    }
  }

  const observer = new MutationObserver(records => {
    if (records.some(record => {
      const node = record.target.nodeType === Node.ELEMENT_NODE ? record.target : record.target.parentElement;
      return node?.closest(messageSelector) || [...record.addedNodes, ...record.removedNodes].some(
        child => child.nodeType === Node.ELEMENT_NODE && (child.matches(messageSelector + ',' + stopSelector) || child.querySelector(messageSelector + ',' + stopSelector))
      );
    })) schedule();
  });

  async function savePastedAnswer(answer) {
    const id = conversationId();
    if (!id) return {status: '请先打开回答所在的 ChatGPT 对话。'};
    if (typeof answer !== 'string' || !answer.trim() || answer.length > 24_000) {
      return {status: '请粘贴 1–24000 字符的回答。'};
    }
    const result = await chrome.runtime.sendMessage({type: 'capture', id,
      turns: [{id: '', prompt: '', answer: answer.trim()}]});
    if (!result?.ok) return {status: result?.status || '请确认配对密钥已保存并开启自动整理。'};
    const {updated, unchanged} = result.stats;
    const status = updated ? '已将这条回答保存到知识树。' : unchanged ? '这条回答已处理过。' : '这条回答没有匹配启用的主题。';
    return {ok: true, status};
  }

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id) return;
    let task;
    if (message?.type === 'sync-current-chat') task = scan(true);
    else if (message?.type === 'save-pasted-answer') task = savePastedAnswer(message.answer);
    else return;
    task.then(reply, () => reply({status: '同步中断，请刷新当前对话。'}));
    return true;
  });

  let pathname = location.pathname;
  // The lightweight check also recovers after SPA route changes or a local server restart.
  setInterval(() => {
    const main = conversationRegion();
    const root = main?.querySelector(messageSelector) ? main : document.body;
    if (root !== observerRoot) {
      observer.disconnect();
      observerRoot = root;
      if (root) observer.observe(root, {subtree: true, childList: true, characterData: true});
      schedule();
    }
    if (location.pathname !== pathname) {
      pathname = location.pathname;
      schedule();
    }
    if (dirty && Date.now() >= nextAttempt) {
      // Respect the full settling window after a change.
      if (!timer) scan();
    }
  }, 3000);
  function clearSettledTimer() { timer = undefined; scan(); }
  schedule();
})();
