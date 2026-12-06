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

  async function scan() {
    if (!dirty || inFlight || Date.now() < nextAttempt) return;
    const id = /(?:^|\/)c\/([A-Za-z0-9-]{8,120})\/?$/.exec(location.pathname)?.[1] || '';
    const main = document.querySelector('main');
    if (!id || !main || main.querySelector(stopSelector) || document.querySelector(stopSelector)) return;
    inFlight = true;
    try {
      const {enabled} = await chrome.runtime.sendMessage({type: 'enabled'});
      if (!enabled) {
        sent.clear();
        nextAttempt = Date.now() + 5000;
        return;
      }
      const turns = readTurns(main);
      if (!turns.length) return;
      const first = turns[0].id || turns[0].prompt + '\n' + turns[0].answer;
      if (id !== lastRoute) {
        blockedFirst = lastFirst;
        lastRoute = id;
        sent.clear();
      }
      if (blockedFirst && first === blockedFirst) return;
      blockedFirst = '';
      lastFirst = first;
      dirty = false;
      const pending = [];
      for (const [position, turn] of turns.entries()) {
        const mark = turn.id || String(position);
        const bytes = new TextEncoder().encode(JSON.stringify(turn));
        const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)).join(',');
        if (sent.get(mark) !== hash) pending.push({mark, hash, turn});
      }
      for (let i = 0; i < pending.length; i += 3) {
        if (!location.pathname.endsWith('/c/' + id) && !location.pathname.endsWith('/c/' + id + '/')) {
          schedule();
          return;
        }
        const batch = pending.slice(i, i + 3);
        const result = await chrome.runtime.sendMessage({type: 'capture', id, turns: batch.map(item => item.turn)});
        if (!result?.ok) {
          nextAttempt = Date.now() + (result?.deferred ? 60_000 : 12_000);
          dirty = true;
          return;
        }
        for (const {mark, hash} of batch) sent.set(mark, hash);
      }
    } catch {
      nextAttempt = Date.now() + 12_000;
      dirty = true;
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

  let pathname = location.pathname;
  // The lightweight check also recovers after SPA route changes or a local server restart.
  setInterval(() => {
    const main = document.querySelector('main');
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
