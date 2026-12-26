#!/usr/bin/env python3
"""Dual-mode Chaoxing Co-Pilot (half-auto default + opt-in full-auto with risk gate).

Pure Python 3.10+ stdlib over local Chrome DevTools Protocol (127.0.0.1 only).
Reuses scripts/browser/cdp_client.py and optionally scripts/chaoxing/client.py
to resolve fresh dynamic course module URLs.

Safety policy:
- Default mode is half-auto: `ai-prefill` fills the prompt and STOPS before clicking Send.
- Full-auto `ai-send` refuses to run unless BOTH `--auto-send` and `--ack-risk` are passed,
  and always prints an explicit risk notice to stderr (covering 误发 / 配额消耗 / 不可撤回 / 风控).
- Strictly NO auto-submit for exams, homework final submission, or attendance sign-ins.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import cdp_client  # noqa: E402

RISK_NOTICE = (
    "[风险提示 / RISK NOTICE] 即将以全自动模式向超星学习通 AI 界面发送消息。\n"
    "  1. 误发风险：提示词将直接提交至你的真实课程账号，请确认内容无误且不含隐私/密码；\n"
    "  2. 配额消耗：每次提问会消耗平台当日或课程分配的 AI 调用次数；\n"
    "  3. 不可撤回：消息与会话记录一旦发出，可能留存于教师可见的学习记录中；\n"
    "  4. 风控提醒：高频或异常自动化操作可能触发平台风控（脚本不绕过验证码/登录门禁）。\n"
    "  （如仅需预填草稿并手动点击发送，请改用 `ai-prefill`。）"
)

ALLOWED_MODULES = (
    "homeworks",
    "chapters",
    "materials",
    "ai",
    "ai-practice",
    "ai-search",
    "ai-read",
    "ai-writing",
    "discussions",
    "exams",
    "activities",
)

# JavaScript snippets executed inside the live page context over local CDP.
JS_INSPECT_SURFACE = r"""
(() => {
  const url = location.href;
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const hasText = (el, re) => re.test((el.innerText || el.value || '').trim());

  let surface = 'generic';
  let inputEl = null;
  let inputSelector = '';
  let sendEl = null;
  let sendSelector = '';

  const practiceTa = document.querySelector('#practiceTextarea');
  const practiceBtn = document.querySelector('span.practiceBtn, .practiceBtn');
  const midTa = document.querySelector('#midTextarea');
  const enterBtn = document.querySelector('span.enterBtn, .enterBtn');
  const ueditorFrame = document.querySelector('iframe#ueditor_0');
  const searchInput = document.querySelector('input.l_search_input');

  const ueditorReady = (() => {
    try {
      return !!(window.UE && window.UE.instants && Object.values(window.UE.instants).some(inst => inst && inst.key === 'midTextarea' && inst.isReady));
    } catch (_) {
      return false;
    }
  })();

  if (url.includes('aiPracticeAssistant')) {
    const chatActive = isVisible(enterBtn) || isVisible(ueditorFrame);
    if (chatActive && (ueditorReady || isVisible(ueditorFrame) || isVisible(midTa))) {
      surface = 'ai_practice_chat';
      inputEl = ueditorFrame || midTa;
      inputSelector = ueditorReady ? "UE.getEditor('midTextarea')" : (isVisible(ueditorFrame) ? '#ueditor_0' : '#midTextarea');
      sendEl = enterBtn;
      sendSelector = '.enterBtn';
    } else if (isVisible(practiceTa)) {
      surface = 'ai_practice_init';
      inputEl = practiceTa;
      inputSelector = '#practiceTextarea';
      sendEl = practiceBtn;
      sendSelector = '.practiceBtn';
    } else {
      surface = 'ai_practice';
    }
  } else if (url.includes('aizyk2mooc') && isVisible(searchInput)) {
    surface = 'ai_search';
    inputEl = searchInput;
    inputSelector = 'input.l_search_input';
    sendEl = [...document.querySelectorAll('button, span, div, a')].find(el => isVisible(el) && /^(搜索|发送|提问)$/.test((el.innerText || '').trim())) || null;
    sendSelector = sendEl ? `${sendEl.tagName.toLowerCase()}.${(sendEl.className || '').toString().trim().split(/\s+/).join('.')}` : '';
  } else if (url.includes('stuAiWorkBenchAgent') || url.includes('getStuAiWorkBench')) {
    surface = 'ai_workbench';
  }

  if (!inputEl && surface === 'generic') {
    const candidates = [
      'textarea:not([disabled])',
      '[contenteditable="true"]',
      'input[type="text"]:not([disabled])',
    ];
    for (const sel of candidates) {
      const el = [...document.querySelectorAll(sel)].find(isVisible);
      if (el) {
        inputEl = el;
        inputSelector = sel;
        break;
      }
    }
    sendEl = [...document.querySelectorAll('button, [role="button"], span, a')].find(
      (el) => isVisible(el) && hasText(el, /^(发送|提问|开始练习|提交问题|Send)$/i)
    ) || null;
    if (sendEl) {
      sendSelector = sendEl.id
        ? `#${sendEl.id}`
        : `${sendEl.tagName.toLowerCase()}${sendEl.className ? '.' + sendEl.className.toString().trim().split(/\s+/).slice(0, 2).join('.') : ''}`;
    }
  }

  // Quota hint (best-effort; never invents numbers)
  let quotaHint = '';
  const bodyText = document.body ? document.body.innerText : '';
  const qMatch = bodyText.match(/(?:剩余|可用|今日剩余|次数)[：:\s]*(\d+\s*(?:\/\s*\d+)?)/);
  if (qMatch) {
    quotaHint = qMatch[0].trim();
  } else if (url.includes('aizyk2mooc')) {
    const badge = [...document.querySelectorAll('[class*=num], [class*=count], [class*=quota], [class*=times], [class*=limit], span, div')]
      .find(el => isVisible(el) && /^\d{1,4}$/.test((el.innerText || '').trim()) && el.getBoundingClientRect().top < 120);
    if (badge) quotaHint = `badge:${badge.innerText.trim()}`;
  }

  const sendDisabled = sendEl
    ? Boolean(sendEl.disabled || sendEl.getAttribute('aria-disabled') === 'true' || /\bdisabled(Btn)?\b/i.test((sendEl.className || '').toString()))
    : null;

  return {
    title: document.title,
    url,
    surface,
    has_input: Boolean(inputEl),
    input_selector: inputSelector,
    has_send_button: Boolean(sendEl),
    send_selector: sendSelector,
    send_enabled: sendEl ? !sendDisabled : false,
    send_text: sendEl ? (sendEl.innerText || sendEl.value || '').trim().slice(0, 30) : '',
    quota_hint: quotaHint,
    no_custom_agent: bodyText.includes('教师暂未创建智能体或设置可见范围'),
  };
})()
"""

JS_READ_CONVERSATION = r"""
(() => {
  const url = location.href;
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden';
  };
  const thinkingEl = document.querySelector('.aiThinkingWrap, .loadingDiv');
  const thinkingDom = Boolean(thinkingEl && isVisible(thinkingEl));
  const opInProgress = Boolean(typeof window.isOperationInProgress !== 'undefined' && window.isOperationInProgress);

  const cleanText = (el) => {
    const raw = [];
    const walk = (node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        raw.push(node.nodeValue || '');
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      const tag = node.tagName.toLowerCase();
      if (tag === 'script' || tag === 'style' || tag === 'input') return;
      const cls = (node.className || '').toString();
      if (/\b(aiAnswer_bot|questionTipsBx|commonAnyList|relatedQuestionList)\b/.test(cls)) return;
      const st = window.getComputedStyle(node);
      if (st.display === 'none' || st.visibility === 'hidden') return;
      const isBlock = /^(div|p|li|tr|br|h[1-6])$/.test(tag);
      if (isBlock) raw.push('\n');
      for (const child of node.childNodes) walk(child);
      if (isBlock) raw.push('\n');
    };
    walk(el);
    return raw.join('')
      .replace(/[ \t\u00a0\r]+/g, ' ')
      .replace(/ *\n */g, '\n')
      .replace(/\n{2,}/g, '\n')
      .trim();
  };

  const messages = [];
  const midArea = document.querySelector('.midArea');
  if (midArea) {
    const nodes = [...midArea.children];
    for (const node of nodes) {
      const cls = (node.className || '').toString();
      if (cls.includes('aiThinkingWrap') || cls.includes('loadingDiv')) continue;
      if (cls.includes('userAnswer')) {
        const text = cleanText(node);
        if (text) messages.push({ role: 'user', kind: 'userAnswer', text });
      } else if (cls.includes('questionDiv') || cls.includes('questionWrap')) {
        const text = cleanText(node);
        if (text) {
          messages.push({
            role: 'assistant',
            kind: 'question',
            text,
            streaming_node: false,
          });
        }
      } else if (cls.includes('aiAnswerWrap') || cls.includes('askQuestionWrap')) {
        const contentNode = node.querySelector('.askQuestion, .aiAskWhite, .aiAnswertCon') || node;
        const text = cleanText(contentNode);
        const isStreaming = Boolean(node.querySelector('.asking'));
        if (text || isStreaming) {
          messages.push({
            role: 'assistant',
            kind: cls.includes('askQuestionWrap') ? 'askQuestion' : 'aiAnswer',
            text,
            streaming_node: isStreaming,
          });
        }
      }
    }
  } else {
    // Generic fallback for non-aiPracticeAssistant chat pages
    const bubbles = [...document.querySelectorAll('[class*="message"], [class*="chat-item"], [class*="dialogue"], [class*="answer"], [class*="reply"]')];
    for (const el of bubbles.slice(-30)) {
      if (!isVisible(el)) continue;
      const t = (el.innerText || '').trim();
      if (!t || t.length < 2) continue;
      const cls = (el.className || '').toString().toLowerCase();
      const role = /(user|mine|self|question|prompt)/.test(cls) ? 'user' : 'assistant';
      messages.push({ role, kind: 'generic', text: t });
    }
  }

  let quotaHint = '';
  const bodyText = document.body ? document.body.innerText : '';
  const qMatch = bodyText.match(/(?:剩余|可用|今日剩余|次数)[：:\s]*(\d+\s*(?:\/\s*\d+)?)/);
  if (qMatch) quotaHint = qMatch[0].trim();

  const assistantMsgs = messages.filter(m => m.role === 'assistant');
  const lastAssistant = assistantMsgs.length ? assistantMsgs[assistantMsgs.length - 1] : null;
  const isGenerating = thinkingDom || opInProgress || Boolean(lastAssistant && lastAssistant.streaming_node && !lastAssistant.text);

  return {
    title: document.title,
    url,
    is_generating: isGenerating,
    thinking_dom: thinkingDom,
    op_in_progress: opInProgress,
    message_count: messages.length,
    assistant_count: assistantMsgs.length,
    last_reply: lastAssistant ? lastAssistant.text : '',
    quota_hint: quotaHint,
    messages,
  };
})()
"""


def _build_prefill_js(text: str, surface_hint: str) -> str:
    text_json = json.dumps(text, ensure_ascii=False)
    hint_json = json.dumps(surface_hint, ensure_ascii=False)
    return rf"""
(() => {{
  const TEXT = {text_json};
  const HINT = {hint_json};
  const url = location.href;

  const isVisible = (el) => {{
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }};

  const setNativeValue = (el, val) => {{
    const proto = el.tagName === 'TEXTAREA'
      ? window.HTMLTextAreaElement.prototype
      : window.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) {{
      desc.set.call(el, val);
    }} else {{
      el.value = val;
    }}
    el.focus();
    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    el.dispatchEvent(new KeyboardEvent('keyup', {{ bubbles: true, key: ' ' }}));
  }};

  const findUeditor = () => {{
    try {{
      if (window.UE && window.UE.instants) {{
        for (const inst of Object.values(window.UE.instants)) {{
          if (inst && inst.key === 'midTextarea' && inst.isReady) return inst;
        }}
        for (const inst of Object.values(window.UE.instants)) {{
          if (inst && inst.isReady) return inst;
        }}
      }}
    }} catch (_) {{}}
    return null;
  }};

  const escapeHtml = (s) => s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/\n/g, '<br/>');

  const btnDisabled = (el) => !el
    || Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\bdisabled(Btn)?\b/i.test((el.className || '').toString()));

  // 1) aiPracticeAssistant: multi-turn chat via UEditor (`midTextarea`)
  const ue = findUeditor();
  const enterBtn = document.querySelector('span.enterBtn, .enterBtn');
  const chatVisible = isVisible(enterBtn) || isVisible(document.querySelector('iframe#ueditor_0'));
  const usePracticeChat = (HINT === 'practice-chat')
    || (HINT === 'auto' && url.includes('aiPracticeAssistant') && chatVisible && (ue || document.querySelector('iframe#ueditor_0')));
  if (usePracticeChat) {{
    const sendEl = document.querySelector('span.enterBtn, .enterBtn');
    if (ue) {{
      ue.setContent(`<p>${{escapeHtml(TEXT)}}</p>`);
      if (typeof ue.fireEvent === 'function') {{
        try {{ ue.fireEvent('contentChange'); }} catch (_) {{}}
      }}
      if (typeof ue.focus === 'function') {{
        try {{ ue.focus(true); }} catch (_) {{}}
      }}
      // Also mirror plain text to underlying textarea if present
      const midTa = document.querySelector('#midTextarea');
      if (midTa) setNativeValue(midTa, TEXT);
      return {{
        ok: true,
        surface: 'ai_practice_chat',
        input_selector: "UE.getEditor('midTextarea')",
        send_selector: '.enterBtn',
        has_send_button: Boolean(sendEl),
        send_enabled: Boolean(sendEl && !btnDisabled(sendEl)),
        value_length: TEXT.length,
        value_preview: TEXT.slice(0, 120),
      }};
    }}
    const frame = document.querySelector('iframe#ueditor_0');
    if (frame && frame.contentDocument && frame.contentDocument.body) {{
      frame.contentDocument.body.innerHTML = `<p>${{escapeHtml(TEXT)}}</p>`;
      frame.contentDocument.body.dispatchEvent(new Event('input', {{ bubbles: true }}));
      return {{
        ok: true,
        surface: 'ai_practice_chat_iframe',
        input_selector: '#ueditor_0 body',
        send_selector: '.enterBtn',
        has_send_button: Boolean(sendEl),
        send_enabled: Boolean(sendEl && !btnDisabled(sendEl)),
        value_length: TEXT.length,
        value_preview: TEXT.slice(0, 120),
      }};
    }}
  }}

  // 2) aiPracticeAssistant: initial topic screen (`#practiceTextarea` + `.practiceBtn`)
  const practiceTa = document.querySelector('#practiceTextarea');
  const usePracticeInit = (HINT === 'practice')
    || (HINT === 'auto' && url.includes('aiPracticeAssistant') && isVisible(practiceTa));
  if (usePracticeInit && practiceTa) {{
    setNativeValue(practiceTa, TEXT);
    const sendEl = document.querySelector('span.practiceBtn, .practiceBtn');
    return {{
      ok: true,
      surface: 'ai_practice_init',
      input_selector: '#practiceTextarea',
      send_selector: '.practiceBtn',
      has_send_button: Boolean(sendEl),
      send_enabled: Boolean(sendEl && !btnDisabled(sendEl)),
      value_length: (practiceTa.value || '').length,
      value_preview: (practiceTa.value || '').slice(0, 120),
    }};
  }}

  // 3) 资料助手 (`aizyk2mooc`) search bar
  const searchInput = document.querySelector('input.l_search_input');
  if ((HINT === 'search' || (HINT === 'auto' && url.includes('aizyk2mooc'))) && isVisible(searchInput)) {{
    setNativeValue(searchInput, TEXT);
    const sendEl = [...document.querySelectorAll('button, span, div, a')].find(
      el => isVisible(el) && /^(搜索|提问|发送)$/.test((el.innerText || '').trim())
    ) || null;
    return {{
      ok: true,
      surface: 'ai_search',
      input_selector: 'input.l_search_input',
      send_selector: sendEl ? sendEl.tagName.toLowerCase() : '',
      has_send_button: Boolean(sendEl),
      send_enabled: Boolean(sendEl && !btnDisabled(sendEl)),
      value_length: (searchInput.value || '').length,
      value_preview: (searchInput.value || '').slice(0, 120),
    }};
  }}

  // 4) Generic fallback (textarea -> contenteditable -> text input)
  const genericSelectors = [
    'textarea:not([disabled])',
    '[contenteditable="true"]',
    'input[type="text"]:not([disabled])',
  ];
  for (const sel of genericSelectors) {{
    const el = [...document.querySelectorAll(sel)].find(isVisible);
    if (!el) continue;
    if (el.getAttribute('contenteditable') === 'true') {{
      el.focus();
      el.textContent = TEXT;
      el.dispatchEvent(new Event('input', {{ bubbles: true }}));
      el.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }} else {{
      setNativeValue(el, TEXT);
    }}
    const sendEl = [...document.querySelectorAll('button, [role="button"], span, a')].find(
      b => isVisible(b) && /^(发送|提问|开始练习|提交问题|Send)$/i.test((b.innerText || b.value || '').trim())
    ) || null;
    return {{
      ok: true,
      surface: 'generic',
      input_selector: el.id ? `#${{el.id}}` : sel,
      send_selector: sendEl ? (sendEl.id ? `#${{sendEl.id}}` : sendEl.tagName.toLowerCase()) : '',
      has_send_button: Boolean(sendEl),
      send_enabled: Boolean(sendEl && !btnDisabled(sendEl)),
      value_length: TEXT.length,
      value_preview: TEXT.slice(0, 120),
    }};
  }}

  return {{
    ok: false,
    error: 'No visible prompt input found on this page.',
    url,
    hint: HINT,
  }};
}})()
"""


def _build_click_send_js(surface: str) -> str:
    surf_json = json.dumps(surface, ensure_ascii=False)
    return rf"""
(() => {{
  const SURF = {surf_json};
  const isVisible = (el) => {{
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }};
  const isDisabled = (el) => !el
    || Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true' || /\bdisabled(Btn)?\b/i.test((el.className || '').toString()));

  let btn = null;
  let selector = '';
  if (SURF === 'ai_practice_init') {{
    btn = document.querySelector('span.practiceBtn, .practiceBtn');
    selector = '.practiceBtn';
  }} else if (SURF === 'ai_practice_chat' || SURF === 'ai_practice_chat_iframe') {{
    btn = document.querySelector('span.enterBtn, .enterBtn');
    selector = '.enterBtn';
  }} else if (SURF === 'ai_search') {{
    btn = [...document.querySelectorAll('button, span, div, a')].find(
      el => isVisible(el) && /^(搜索|提问|发送)$/.test((el.innerText || '').trim())
    ) || null;
    selector = 'search_btn';
  }} else {{
    btn = [...document.querySelectorAll('button, [role="button"], span, a')].find(
      el => isVisible(el) && /^(发送|提问|开始练习|提交问题|Send)$/i.test((el.innerText || el.value || '').trim())
    ) || null;
    selector = btn ? (btn.id ? `#${{btn.id}}` : btn.tagName.toLowerCase()) : '';
  }}

  if (!btn) return {{ ok: false, error: 'Send button not found.', surface: SURF }};
  if (isDisabled(btn)) return {{ ok: false, error: 'Send button is disabled.', surface: SURF, selector }};
  btn.click();
  return {{
    ok: true,
    surface: SURF,
    selector,
    button_text: (btn.innerText || btn.value || '').trim().slice(0, 30),
  }};
}})()
"""


def _eval_json(ws_url: str, expression: str, timeout: float = 15.0) -> Any:
    with cdp_client.CDPSession(ws_url, timeout=timeout) as cdp:
        res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
    if "exceptionDetails" in res:
        raise cdp_client.CDPError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


def _open_or_navigate(port: int, url: str, new_tab: bool = False, match: str | None = None) -> dict[str, Any]:
    if not new_tab and match:
        tabs = cdp_client.get_page_tabs(port)
        needle = match.lower()
        for tab in tabs:
            hay = f"{tab.get('title', '')} {tab.get('url', '')}".lower()
            if needle in hay:
                with cdp_client.CDPSession(tab["webSocketDebuggerUrl"]) as cdp:
                    cdp.call("Page.navigate", {"url": url})
                return {"id": tab["id"], "url": url, "reused_tab": True}

    ver = cdp_client.get_version(port)
    with cdp_client.CDPSession(ver["webSocketDebuggerUrl"]) as cdp:
        res = cdp.call("Target.createTarget", {"url": url})
    return {"id": res.get("targetId"), "url": url, "reused_tab": False}


def _select_ai_tab(port: int, target_id: str | None = None, match: str | None = None) -> dict[str, Any]:
    if target_id or match:
        return cdp_client.select_tab(port, target_id=target_id, match=match)
    tabs = cdp_client.get_page_tabs(port)
    for kw in ("aipracticeassistant", "stuaiworkbenchagent", "getstuaiworkbench", "ai-writing", "aizyk2mooc", "chaoxing.com"):
        for tab in tabs:
            if kw in tab.get("url", "").lower():
                return tab
    if not tabs:
        raise cdp_client.CDPError(f"No open page tabs on 127.0.0.1:{port}")
    return tabs[0]


def _resolve_module_url(course_query: str, module: str) -> tuple[dict[str, Any], str]:
    """Use scripts/chaoxing/client.py (read-only) to resolve fresh dynamic URLs."""
    chaoxing_dir = REPO_ROOT / "scripts" / "chaoxing"
    if str(chaoxing_dir) not in sys.path:
        sys.path.insert(0, str(chaoxing_dir))
    try:
        from client import ChaoxingClient
    except Exception as exc:
        raise RuntimeError(f"Failed to import scripts/chaoxing client: {exc}") from exc

    import html as html_lib
    import re as re_mod

    client = ChaoxingClient()
    client.load_cookies_from_file()
    course = client.resolve_course(course_query)
    ctx = client.get_course_context(course.url)
    course_meta = {
        "course_id": course.course_id,
        "class_id": course.class_id,
        "name": course.name,
        "class_name": course.class_name,
        "teacher": course.teacher,
    }
    course_id = ctx["course_id"] or course.course_id
    class_id = ctx["class_id"] or course.class_id
    cpi = ctx["cpi"]
    t = ctx["t"]
    stuenc = ctx["enc"]
    enc2 = ctx["enc2"]
    user_id = ctx["user_id"]
    fid = ctx["fid"]

    if module == "ai":
        url = (
            f"https://mooc1.chaoxing.com/course-ans/ai/getStuAiWorkBench"
            f"?courseId={course_id}&clazzId={class_id}&cpi={cpi}&ut=s&t={t}&stuenc={stuenc}"
        )
    elif module == "ai-practice":
        url = (
            f"https://mooc2-ans.chaoxing.com/mooc2-ans/qbank-ai/aiPracticeAssistant"
            f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}"
        )
    elif module == "ai-search":
        url = (
            f"https://fanyazyk2.chaoxing.com/aizyk2mooc/ai/repository/searchForMooc"
            f"?courseId={course_id}&classId={class_id}&ut=s&backGroundType=0"
        )
    elif module == "ai-read":
        url = (
            f"https://mooc1.chaoxing.com/ai-read/home"
            f"?courseId={course_id}&cpi={cpi}&classId={class_id}&ut=s"
        )
    elif module == "ai-writing":
        agent_url = (
            f"https://mooc1.chaoxing.com/course-ans/ai/stuAiWorkBenchAgent"
            f"?courseId={course_id}&clazzId={class_id}&cpi={cpi}&ut=s&dataMode=1"
        )
        _, agent_html = client.request_text(agent_url, headers={"Referer": ctx["url"]})
        m = re_mod.search(r'(https?://mooc1\.chaoxing\.com/mooc-ans/edit/ai-writing/[^"\']+)', agent_html)
        url = html_lib.unescape(m.group(1)) if m else agent_url
    elif module == "homeworks":
        url = (
            f"https://mooc1.chaoxing.com/mooc2/work/list"
            f"?courseId={course_id}&classId={class_id}&cpi={cpi}&ut=s&t={t}&stuenc={stuenc}&enc={ctx['work_enc']}"
        )
    elif module == "chapters":
        url = (
            f"https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse"
            f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}&ut=s&t={t}&userId={user_id}&enc2={enc2}&stuenc={stuenc}"
        )
    elif module == "materials":
        url = (
            f"https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"
            f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}&ut=s&t={t}&userId={user_id}&enc2={enc2}&stuenc={stuenc}"
        )
    elif module == "exams":
        url = (
            f"https://mooc1.chaoxing.com/exam-ans/mooc2/exam/exam-list"
            f"?courseId={course_id}&classId={class_id}&cpi={cpi}&ut=s&t={t}&stuenc={stuenc}&enc={ctx['exam_enc']}&openc={ctx['openc']}"
        )
    elif module == "discussions":
        url = (
            f"https://groupweb.chaoxing.com/course/topic/topicList"
            f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}&ut=s&t={t}&userId={user_id}&enc2={enc2}&stuenc={stuenc}&bbsid={ctx['bbsid']}"
        )
    elif module == "activities":
        url = (
            f"https://mobilelearn.chaoxing.com/page/active/stuActiveList"
            f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}&ut=s&t={t}"
            f"&userId={user_id}&enc2={enc2}&stuenc={stuenc}&fid={fid}"
        )
    else:
        raise ValueError(f"Unsupported module: {module}")
    return course_meta, url


def _load_prompt_text(args: argparse.Namespace) -> str:
    if getattr(args, "text", None):
        return str(args.text)
    if getattr(args, "file", None):
        return Path(args.file).read_text(encoding="utf-8").strip()
    raise ValueError("Provide either --text or --file.")


def _wait_for_reply(
    ws_url: str,
    timeout: float,
    poll: float,
    prev_count: int | None = None,
    prev_text: str | None = None,
) -> dict[str, Any]:
    start = time.monotonic()
    deadline = start + max(1.0, timeout)
    last_snapshot: dict[str, Any] = {}
    stable_ticks = 0
    last_seen_reply = ""

    while time.monotonic() < deadline:
        snap = _eval_json(ws_url, JS_READ_CONVERSATION) or {}
        last_snapshot = snap
        reply = str(snap.get("last_reply", ""))
        assistant_count = int(snap.get("assistant_count", 0))
        is_gen = bool(snap.get("is_generating", False))

        has_new = False
        if prev_count is not None:
            has_new = assistant_count > prev_count or (reply and reply != (prev_text or ""))
        elif prev_text is not None:
            has_new = bool(reply and reply != prev_text)
        else:
            has_new = bool(reply)

        if has_new and reply and not is_gen:
            if reply == last_seen_reply:
                stable_ticks += 1
                if stable_ticks >= 2:
                    return {
                        "ok": True,
                        "timed_out": False,
                        "elapsed_seconds": round(time.monotonic() - start, 2),
                        **snap,
                    }
            else:
                last_seen_reply = reply
                stable_ticks = 0
        else:
            last_seen_reply = reply
            stable_ticks = 0

        time.sleep(max(0.25, poll))

    return {
        "ok": False,
        "timed_out": True,
        "elapsed_seconds": round(time.monotonic() - start, 2),
        **last_snapshot,
    }


def cmd_status(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    ver = cdp_client.get_version(port)
    tabs = cdp_client.get_page_tabs(port)
    payload = {
        "cdp_http": f"http://127.0.0.1:{port}",
        "browser": ver.get("Browser", ""),
        "pages": [{"id": t.get("id"), "title": t.get("title"), "url": t.get("url")} for t in tabs],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Browser: {payload['browser']} ({payload['cdp_http']})")
        for idx, p in enumerate(payload["pages"], 1):
            print(f"  [{idx}] {p['id'][:8]}  {p['title']!r} -> {p['url']}")
    return 0


def cmd_open_module(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    course_meta, url = _resolve_module_url(args.course, args.tab)
    opened = _open_or_navigate(
        port,
        url,
        new_tab=args.new_tab,
        match=None if args.new_tab else args.tab,
    )
    time.sleep(1.5)
    payload = {"ok": True, "course": course_meta, "module": args.tab, **opened}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_ai_open(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    surface_map = {
        "workbench": "ai",
        "practice": "ai-practice",
        "search": "ai-search",
        "read": "ai-read",
        "writing": "ai-writing",
    }
    module = surface_map[args.surface]
    match_map = {
        "workbench": "getStuAiWorkBench",
        "practice": "aiPracticeAssistant",
        "search": "aizyk2mooc",
        "read": "ai-read",
        "writing": "ai-writing",
    }
    course_meta, url = _resolve_module_url(args.course, module)
    opened = _open_or_navigate(
        port,
        url,
        new_tab=args.new_tab,
        match=None if args.new_tab else match_map[args.surface],
    )
    time.sleep(2.5)
    tab = cdp_client.select_tab(port, target_id=opened["id"])
    info = _eval_json(tab["webSocketDebuggerUrl"], JS_INSPECT_SURFACE)
    payload = {"ok": True, "course": course_meta, "tab_id": tab["id"], "surface_info": info}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_ai_inspect(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    info = _eval_json(tab["webSocketDebuggerUrl"], JS_INSPECT_SURFACE)
    payload = {"tab_id": tab["id"], **(info or {})}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_ai_prefill(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    text = _load_prompt_text(args)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    result = _eval_json(tab["webSocketDebuggerUrl"], _build_prefill_js(text, args.surface)) or {}
    payload = {
        "mode": "half_auto_prefill_only",
        "sent": False,
        "tab_id": tab["id"],
        **result,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def cmd_ai_read(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    snap = _eval_json(tab["webSocketDebuggerUrl"], JS_READ_CONVERSATION) or {}
    msgs = snap.get("messages", [])
    if args.limit > 0:
        msgs = msgs[-args.limit:]
        snap["messages"] = msgs
    if args.json:
        print(json.dumps({"tab_id": tab["id"], **snap}, ensure_ascii=False, indent=2))
    else:
        print(f"Title: {snap.get('title', '')}")
        print(f"Generating: {snap.get('is_generating', False)} | Turns: {snap.get('message_count', 0)}")
        if snap.get("quota_hint"):
            print(f"Quota: {snap['quota_hint']}")
        print("---")
        for m in msgs:
            role = "USER" if m.get("role") == "user" else "AI"
            print(f"[{role}] {m.get('text', '')}\n")
    return 0


def cmd_ai_wait_reply(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    res = _wait_for_reply(
        tab["webSocketDebuggerUrl"],
        timeout=args.timeout,
        poll=args.poll,
        prev_count=args.prev_count,
        prev_text=args.prev_text,
    )
    if args.json:
        print(json.dumps({"tab_id": tab["id"], **res}, ensure_ascii=False, indent=2))
    else:
        status = "DONE" if res.get("ok") else "TIMEOUT"
        print(f"[{status}] elapsed={res.get('elapsed_seconds')}s generating={res.get('is_generating')}")
        print(res.get("last_reply", ""))
    return 0 if res.get("ok") else 1


def cmd_ai_send(args: argparse.Namespace) -> int:
    # Hard safety gate: BOTH flags are mandatory for full-auto send.
    if not (args.auto_send and args.ack_risk):
        print(
            "REFUSED: Full-auto send requires BOTH --auto-send and --ack-risk.\n"
            + RISK_NOTICE,
            file=sys.stderr,
        )
        return 2

    print(RISK_NOTICE, file=sys.stderr)

    port = cdp_client.resolve_port(args.port)
    text = _load_prompt_text(args)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    ws_url = tab["webSocketDebuggerUrl"]

    before = _eval_json(ws_url, JS_READ_CONVERSATION) or {}
    prev_count = int(before.get("assistant_count", 0))
    prev_text = str(before.get("last_reply", ""))

    prefill = _eval_json(ws_url, _build_prefill_js(text, args.surface)) or {}
    if not prefill.get("ok"):
        print(json.dumps({"ok": False, "stage": "prefill", **prefill}, ensure_ascii=False, indent=2))
        return 1

    # Give reactive UI bindings a moment to enable the Send button.
    time.sleep(0.35)
    click_res = _eval_json(ws_url, _build_click_send_js(str(prefill.get("surface", "")))) or {}
    if not click_res.get("ok"):
        print(
            json.dumps(
                {"ok": False, "stage": "send", "prefill": prefill, "click": click_res},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    payload: dict[str, Any] = {
        "ok": True,
        "mode": "full_auto_sent",
        "sent": True,
        "tab_id": tab["id"],
        "prefill": prefill,
        "click": click_res,
    }
    if args.wait_reply:
        reply_res = _wait_for_reply(
            ws_url,
            timeout=args.timeout,
            poll=args.poll,
            prev_count=prev_count,
            prev_text=prev_text,
        )
        payload["reply"] = reply_res
        payload["ok"] = bool(reply_res.get("ok"))

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Dual-mode Chaoxing Co-Pilot (half-auto default + opt-in full-auto with explicit risk gate)."
        )
    )
    parser.add_argument("--port", type=int, default=None, help="Local CDP port (auto-read from browser-state.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show managed browser and open tabs")
    p_status.add_argument("--json", action="store_true")
    p_status.set_defaults(func=cmd_status)

    p_mod = sub.add_parser("open-module", help="Open a Chaoxing course module tab in the managed browser")
    p_mod.add_argument("--course", required=True, help="Course classId, courseId, or keyword (e.g. 软工2503)")
    p_mod.add_argument("--tab", required=True, choices=ALLOWED_MODULES)
    p_mod.add_argument("--new-tab", action="store_true", help="Always open a new tab instead of reusing matching tab")
    p_mod.set_defaults(func=cmd_open_module)

    p_ai_open = sub.add_parser("ai-open", help="Open or focus a Chaoxing AI surface for a course")
    p_ai_open.add_argument("--course", required=True, help="Course classId, courseId, or keyword")
    p_ai_open.add_argument(
        "--surface",
        choices=("workbench", "practice", "search", "read", "writing"),
        default="practice",
        help="AI surface to open (default: practice / AI陪练助手)",
    )
    p_ai_open.add_argument("--new-tab", action="store_true")
    p_ai_open.set_defaults(func=cmd_ai_open)

    p_ins = sub.add_parser("ai-inspect", help="Inspect current AI tab input/send/quota state (read-only)")
    p_ins.add_argument("--target", help="Target ID prefix")
    p_ins.add_argument("--match", help="Tab title/URL substring")
    p_ins.set_defaults(func=cmd_ai_inspect)

    p_pre = sub.add_parser("ai-prefill", help="[Half-auto default] Prefill prompt WITHOUT clicking Send")
    p_pre.add_argument("--text", help="Prompt text to prefill")
    p_pre.add_argument("--file", help="UTF-8 file containing prompt text")
    p_pre.add_argument("--surface", choices=("auto", "practice", "practice-chat", "search"), default="auto")
    p_pre.add_argument("--target", help="Target ID prefix")
    p_pre.add_argument("--match", help="Tab title/URL substring")
    p_pre.set_defaults(func=cmd_ai_prefill)

    p_read = sub.add_parser("ai-read", help="Read conversation history and latest AI reply (read-only)")
    p_read.add_argument("--limit", type=int, default=10, help="Last N messages to include (0 = all)")
    p_read.add_argument("--target", help="Target ID prefix")
    p_read.add_argument("--match", help="Tab title/URL substring")
    p_read.add_argument("--json", action="store_true")
    p_read.set_defaults(func=cmd_ai_read)

    p_wait = sub.add_parser("ai-wait-reply", help="Wait for streaming AI reply to complete")
    p_wait.add_argument("--timeout", type=float, default=90.0)
    p_wait.add_argument("--poll", type=float, default=1.0)
    p_wait.add_argument("--prev-count", type=int, default=None, help="Previous assistant message count")
    p_wait.add_argument("--prev-text", default=None, help="Previous assistant reply text")
    p_wait.add_argument("--target", help="Target ID prefix")
    p_wait.add_argument("--match", help="Tab title/URL substring")
    p_wait.add_argument("--json", action="store_true")
    p_wait.set_defaults(func=cmd_ai_wait_reply)

    p_send = sub.add_parser("ai-send", help="[Full-auto opt-in] Prefill AND click Send (requires --auto-send --ack-risk)")
    p_send.add_argument("--text", help="Prompt text to send")
    p_send.add_argument("--file", help="UTF-8 file containing prompt text")
    p_send.add_argument("--surface", choices=("auto", "practice", "practice-chat", "search"), default="auto")
    p_send.add_argument("--auto-send", action="store_true", help="Explicitly opt into clicking Send automatically")
    p_send.add_argument("--ack-risk", action="store_true", help="Acknowledge 误发/配额消耗/不可撤回/风控 risks")
    p_send.add_argument("--wait-reply", action="store_true", help="Wait until streaming AI reply completes")
    p_send.add_argument("--timeout", type=float, default=90.0)
    p_send.add_argument("--poll", type=float, default=1.0)
    p_send.add_argument("--target", help="Target ID prefix")
    p_send.add_argument("--match", help="Tab title/URL substring")
    p_send.set_defaults(func=cmd_ai_send)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (cdp_client.CDPError, RuntimeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
