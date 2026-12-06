'use strict';
(() => {
  const turnSelector = '[data-message-author-role="user"],[data-message-author-role="assistant"]';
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

  function readTurns(main) {
    let prompt = '';
    let previousPrompt = '';
    const turns = [];
    for (const node of main.querySelectorAll(turnSelector)) {
      if (node.closest('[hidden],[aria-hidden="true"]') || !node.getClientRects().length) continue;
      const text = node.innerText?.trim().slice(0, 24_000) || '';
      if (node.dataset.messageAuthorRole === 'user') {
        previousPrompt = prompt.slice(0, 350);
        prompt = text;
      } else if (text && prompt) {
        turns.push({id: (node.dataset.messageId || '').slice(0, 128), prompt, answer: text, previous_prompt: previousPrompt});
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
    if (!main) return {status: '当前页面还未显示对话区域，请刷新后重试。'};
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
      if (!turns.length) return {status: '当前页面没有读到完整问答，请展开对话或刷新页面。'};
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
      return node?.closest(turnSelector) || [...record.addedNodes, ...record.removedNodes].some(
        child => child.nodeType === Node.ELEMENT_NODE && (child.matches(turnSelector + ',' + stopSelector) || child.querySelector(turnSelector + ',' + stopSelector))
      );
    })) schedule();
  });

  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id || message?.type !== 'sync-current-chat') return;
    scan(true).then(reply, () => reply({status: '同步中断，请刷新当前对话。'}));
    return true;
  });

  let pathname = location.pathname;
  // The lightweight check also recovers after SPA route changes or a local server restart.
  setInterval(() => {
    const main = conversationRegion();
    if (main !== observerRoot) {
      observer.disconnect();
      observerRoot = main;
      if (main) observer.observe(main, {subtree: true, childList: true, characterData: true});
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
