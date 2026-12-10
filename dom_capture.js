(() => {
  if (!window.__bridgeObserverInstalled && document.body) {
    window.__bridgeRevision = (window.__bridgeRevision || 0) + 1;
    try {
      const obs = new MutationObserver(() => {
        window.__bridgeRevision = (window.__bridgeRevision || 0) + 1;
      });
      obs.observe(document.body, { childList: true, subtree: true, characterData: true });
      window.__bridgeObserverInstalled = true;
    } catch {}
  }

  const isVis = el => {
    if (!el || el.hidden) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  };

  const now = Date.now();
  let scrollEl = window.__bridgeScrollEl;
  if (!scrollEl || !scrollEl.isConnected || scrollEl.scrollHeight <= scrollEl.clientHeight + 60) {
    scrollEl = null;
    if (!window.__bridgeScrollCheckedAt || now - window.__bridgeScrollCheckedAt >= 1000) {
      window.__bridgeScrollCheckedAt = now;
      const preferred = document.querySelector('main [class*="scroll"], [class*="hatch-chat-scroll"], [class*="chat-scroll"]');
      if (preferred && preferred.scrollHeight > preferred.clientHeight + 60) {
        scrollEl = preferred;
      } else {
        const candidates = [...document.querySelectorAll('div, main, section')].filter(el => {
          if (el.scrollHeight <= el.clientHeight + 60) return false;
          const oy = getComputedStyle(el).overflowY;
          return oy === 'auto' || oy === 'scroll';
        });
        candidates.sort((a, b) => b.scrollHeight - a.scrollHeight);
        scrollEl = candidates[0] || null;
      }
      window.__bridgeScrollEl = scrollEl;
    }
  }
  if (scrollEl && scrollEl.scrollHeight - scrollEl.scrollTop - scrollEl.clientHeight > 40) {
    scrollEl.scrollTop = scrollEl.scrollHeight;
  }

  const isIgnoredUiNode = node => {
    if (!node || node.nodeType !== 1) return false;
    const tag = node.tagName.toLowerCase();
    if (tag === 'button' || tag === 'svg' || tag === 'style' || tag === 'script' || tag === 'noscript') return true;
    if (node.hidden || node.getAttribute('aria-hidden') === 'true') return true;
    const role = (node.getAttribute('role') || '').toLowerCase();
    if (role === 'button' || role === 'toolbar' || role === 'menu' || role === 'menuitem') return true;
    const tid = (node.getAttribute('data-testid') || '').toLowerCase();
    if (/(?:suggest|follow[-_]?up|quick[-_]?repl|prompt[-_]?chip|chip|action[-_]?bar|message[-_]?actions|feedback|copy[-_]?button)/.test(tid)) {
      return true;
    }
    const cls = typeof node.className === 'string' ? node.className.toLowerCase() : '';
    if (/(?:suggest|follow[-_]?up|quick[-_]?repl|prompt[-_]?chip|action[-_]?bar|message[-_]?actions)/.test(cls)) {
      return true;
    }
    if (
      tag !== 'a' &&
      tag !== 'pre' &&
      tag !== 'code' &&
      node.getAttribute('tabindex') === '0' &&
      !node.querySelector('pre, code, table, ul, ol, p')
    ) {
      return true;
    }
    return false;
  };

  const nodeToMd = node => {
    if (node.nodeType === 3) return node.nodeValue || '';
    if (node.nodeType !== 1) return '';
    if (isIgnoredUiNode(node)) return '';
    const tag = node.tagName.toLowerCase();
    if (tag === 'br') return '\n';
    if (tag === 'pre') {
      const codeEl = node.querySelector('code');
      if (codeEl) {
        const langM = (codeEl.className || '').match(/language-([A-Za-z0-9_+-]+)/);
        const lang = langM ? langM[1] : '';
        return '\n```' + lang + '\n' + (codeEl.textContent || '').replace(/\n$/, '') + '\n```\n';
      }
      return '\n```\n' + (node.textContent || '').trim() + '\n```\n';
    }
    const inner = [...node.childNodes].map(nodeToMd).join('');
    if (tag === 'code') return '`' + inner + '`';
    if (tag === 'strong' || tag === 'b') return '**' + inner + '**';
    if (tag === 'li') return '- ' + inner.trim() + '\n';
    if (/^h[1-6]$/.test(tag)) return '### ' + inner.trim() + '\n\n';
    if (tag === 'p' || tag === 'ul' || tag === 'ol') return inner.trim() + '\n\n';
    if (tag === 'div') return inner.endsWith('\n') ? inner : inner + '\n';
    return inner;
  };

  const cleanMd = el => nodeToMd(el).replace(/\n{3,}/g, '\n\n').trim();

  const scope = document.querySelector('main,[class*="chat-scroll"],[class*="hatch-chat-scroll"]') || document.body;
  let bs = [...scope.querySelectorAll('[data-message-role="assistant"] [data-hatch-assistant-message-body]')];
  if (!bs.length) {
    bs = [...scope.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]')].filter(
      b => /hatch-agent-bubble-bg/.test(b.className || '')
    );
  }
  const nonEmpty = bs.filter(b => cleanMd(b).length > 0);
  const last = nonEmpty.length ? nonEmpty[nonEmpty.length - 1] : null;

  let ubs = [...scope.querySelectorAll('[data-message-role="user"]')];
  if (!ubs.length) {
    ubs = [...scope.querySelectorAll('div[class*="hatch-chat-groupable-bubble"]')].filter(
      b => !/hatch-agent-bubble-bg/.test(b.className || '')
    );
  }
  const nonEmptyUsers = ubs.filter(b => (b.innerText || '').trim().length > 0);
  const lastUser = nonEmptyUsers.length ? nonEmptyUsers[nonEmptyUsers.length - 1] : null;
  const userWrapper = lastUser ? (lastUser.closest('[data-message-id]') || lastUser.closest('[data-message-role="user"]')) : null;
  const userMsgId = userWrapper ? (userWrapper.getAttribute('data-message-id') || '') : '';
  const userTxtRaw = lastUser ? (lastUser.innerText || '').trim() : '';
  const userSig = userTxtRaw
    ? `${userTxtRaw.length}:${userTxtRaw.slice(0, 80)}:${userTxtRaw.slice(-80)}`
    : '';
  const afterBubbles = !last
    ? []
    : !lastUser
      ? [last]
      : nonEmpty.filter(b => Boolean(lastUser.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING));
  const afterLastUser = afterBubbles.length > 0;
  const targetBubbles = afterBubbles.length ? afterBubbles : (last ? [last] : []);

  const txt = targetBubbles
    .map(b => (b.innerText || '').trim())
    .filter(Boolean)
    .join('\n\n');
  const md = targetBubbles
    .map(cleanMd)
    .filter(Boolean)
    .join('\n\n');
  const wrapper = last ? (last.closest('[data-message-id]') || last.closest('[data-message-role="assistant"]')) : null;
  const msgId = wrapper ? (wrapper.getAttribute('data-message-id') || '') : '';

  const isStopEl = el => Boolean(el && isVis(el));
  const stop = !!(
    document.querySelector('[data-testid="hatch-composer-stop-button"]') ||
    isStopEl(document.querySelector('[data-testid*="stop-button" i]')) ||
    [...document.querySelectorAll('button[aria-label*="Stop" i], button[aria-label*="Abort" i], button[aria-label*="停止"], button[aria-label*="Dừng" i]')].some(isStopEl)
  );

  let pageIssue = '';
  for (const el of document.querySelectorAll('span, div, p, button')) {
    if (el.children.length > 0) continue;
    const t = (el.textContent || '').trim();
    if (!t || t.length > 60) continue;
    const issue = /^still sending\b/i.test(t)
      ? 'still_sending'
      : (t.length <= 40 && /^connecting\.{0,3}$/i.test(t) ? 'connecting' : '');
    if (!issue) continue;
    if (el.closest('pre, code, textarea, [data-hatch-assistant-message-body], [data-message-role="assistant"], [data-message-role="user"]')) continue;
    if (!isVis(el)) continue;
    pageIssue = issue;
    break;
  }

  return JSON.stringify({
    cnt: nonEmpty.length,
    total: bs.length,
    userCnt: nonEmptyUsers.length,
    userMsgId,
    userSig,
    afterLastUser,
    txt,
    md: md || txt,
    msgId,
    stop,
    pageIssue,
    revision: window.__bridgeRevision || 0,
  });
})()
