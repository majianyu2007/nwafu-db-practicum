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
import mimetypes
import sys
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
CHAOXING_DIR = REPO_ROOT / "scripts" / "chaoxing"
for _p in (SCRIPT_DIR, CHAOXING_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cdp_client  # noqa: E402
from dialogue_style import (  # noqa: E402
    VALID_PHASES,
    check_student_chat_style,
    normalize_cli_text,
    strip_markdown_for_chat,
)
from redact import redact_obj, redact_text  # noqa: E402

DRAFT_NOTICE = (
    "[草稿级操作 / DRAFT ONLY] 仅执行本地输入预填或草稿暂存，绝不发送消息或最终提交。"
)


def _emit_json(payload: Any, *, extra_secrets: list[str] | None = None) -> None:
    print(json.dumps(redact_obj(payload, extra_secrets=extra_secrets), ensure_ascii=False, indent=2))


def _emit_text(text: str, *, extra_secrets: list[str] | None = None) -> None:
    print(redact_text(text, extra_secrets=extra_secrets))


def _require_draft_confirm(args: argparse.Namespace, cmd_name: str, extra_notice: str = "") -> bool:
    if getattr(args, "confirm_draft", False):
        return True
    msg = (
        f"REFUSED: {cmd_name} requires --confirm-draft "
        "(explicit draft-only confirmation; never sends or final submits).\n"
        + DRAFT_NOTICE
    )
    if extra_notice:
        msg += "\n" + extra_notice
    print(msg, file=sys.stderr)
    return False

RISK_NOTICE = (
    "[风险提示 / RISK NOTICE] 即将以全自动模式向超星学习通 AI 界面发送消息。\n"
    "  1. 误发风险：提示词将直接提交至你的真实课程账号，请确认内容无误且不含隐私/密码；\n"
    "  2. 配额消耗：每次提问会消耗平台当日或课程分配的 AI 调用次数；\n"
    "  3. 不可撤回：消息与会话记录一旦发出，可能留存于教师可见的学习记录中；\n"
    "  4. 风控提醒：高频或异常自动化操作可能触发平台风控（脚本不绕过验证码/登录门禁）。\n"
    "  （如仅需预填草稿并手动点击发送，请改用 `ai-prefill` / `dialogue-prefill`。）"
)

WORK_SAVE_RISK_NOTICE = (
    "[风险提示 / RISK NOTICE] 即将触发超星作业页面的「暂时保存」（saveWork()，仅存草稿，绝不提交）。\n"
    "  1. 会覆盖该题在服务器端的已有草稿内容；\n"
    "  2. 提交前请务必在浏览器中目视核对正文与所有附件文件名（如 *.edx/*.eddx 与 *.xlsx）；\n"
    "  3. 本脚本绝不触发「提交」（submitValidate()），最终提交必须由你亲自点击并确认。"
)

ALLOWED_MODULES = (
    "homeworks",
    "chapters",
    "materials",
    "tasks",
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


def _resolve_tasks_module_url(
    client: Any,
    ctx: dict[str, Any],
    course_id: str,
    class_id: str,
    stu_active_url: str,
) -> str:
    """Resolve the course task-engine (`task.chaoxing.com`) URL for `--tab tasks`.

    Note: This points to the task-engine study plan list where scored AI实践
    (`situationalDialogue`, 4%) lives, NOT the non-scored `aiPracticeAssistant`.
    """
    from client import upgrade_chaoxing_https

    if course_id and class_id:
        get_data_url = (
            "https://mobilelearn.chaoxing.com/v2/apis/active/getData?"
            + urllib.parse.urlencode(
                {
                    "DB_STRATEGY": "DEFAULT",
                    "courseId": course_id,
                    "classId": class_id,
                }
            )
        )
        try:
            raw_gd = client._request_json_get_or_post(
                get_data_url, referer="https://mobilelearn.chaoxing.com/"
            )
            entries = raw_gd.get("data") if isinstance(raw_gd.get("data"), list) else []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                task_id = entry.get("id")
                if not task_id:
                    continue
                jump_url = (
                    "https://task.chaoxing.com/api/v1/middlePageApi/jumpStudyPlanList?"
                    + urllib.parse.urlencode(
                        {"taskId": str(task_id), "moocClassId": str(class_id)}
                    )
                )
                try:
                    final_url, _ = client.request_text(
                        jump_url,
                        headers={"Referer": "https://mobilelearn.chaoxing.com/"},
                    )
                except Exception:
                    continue
                if final_url and (
                    "task.chaoxing.com" in final_url or "encryTaskUserId=" in final_url
                ):
                    return upgrade_chaoxing_https(final_url)
        except Exception:
            pass

    nav_urls = ctx.get("nav_urls") if isinstance(ctx.get("nav_urls"), dict) else {}
    for key in ("任务", "tasks"):
        raw_nav = str(nav_urls.get(key) or "").strip()
        if raw_nav:
            joined = urllib.parse.urljoin(str(ctx.get("url") or "https://mooc2-ans.chaoxing.com/"), raw_nav)
            return upgrade_chaoxing_https(joined)

    return stu_active_url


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

    stu_active_url = (
        f"https://mobilelearn.chaoxing.com/page/active/stuActiveList"
        f"?courseid={course_id}&clazzid={class_id}&cpi={cpi}&ut=s&t={t}"
        f"&userId={user_id}&enc2={enc2}&stuenc={stuenc}&fid={fid}"
    )

    if module == "tasks":
        url = _resolve_tasks_module_url(client, ctx, course_id, class_id, stu_active_url)
    elif module == "ai":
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
        url = stu_active_url
    else:
        raise ValueError(f"Unsupported module: {module}")
    return course_meta, url


def _load_prompt_text(args: argparse.Namespace) -> str:
    if getattr(args, "text", None):
        return normalize_cli_text(str(args.text))
    if getattr(args, "file", None):
        return Path(args.file).read_text(encoding="utf-8").strip()
    raise ValueError("Provide either --text or --file.")


def _prepare_chat_text(args: argparse.Namespace) -> tuple[str, list[str], bool, dict[str, Any]]:
    """Load, optionally strip Markdown, and check two-beat natural student chat style."""
    text = _load_prompt_text(args)
    if getattr(args, "strip_markdown", False):
        text = strip_markdown_for_chat(text)
    phase = str(getattr(args, "phase", "middle") or "middle")
    style_res = check_student_chat_style(text, phase=phase)
    warnings = style_res["warnings"]
    for w in warnings:
        print(f"STYLE_WARN: {redact_text(w)}", file=sys.stderr)
    for h in style_res["hints"]:
        print(f"STYLE_HINT: {redact_text(h)}", file=sys.stderr)
    blocked = bool(getattr(args, "strict_style", False) and not style_res["ok"])
    if blocked:
        print(
            "REFUSED: --strict-style rejected message due to style warning(s) above. "
            "Rewrite as a short plain-text two-beat student turn or pass --strip-markdown.",
            file=sys.stderr,
        )
    return text, warnings, blocked, style_res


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
        _emit_json(payload)
    else:
        _emit_text(f"Browser: {payload['browser']} ({payload['cdp_http']})")
        for idx, p in enumerate(payload["pages"], 1):
            _emit_text(f"  [{idx}] {p['id'][:8]}  {p['title']!r} -> {p['url']}")
    return 0


def _module_match_key(tab: str, url: str) -> str:
    if tab == "tasks":
        if "task.chaoxing.com" in url:
            return "task.chaoxing.com"
        if "stuActiveList" in url:
            return "stuActiveList"
        return urllib.parse.urlparse(url).netloc or "tasks"
    return {
        "homeworks": "/work/list",
        "chapters": "studentcourse",
        "materials": "stu-datalist",
        "ai": "getStuAiWorkBench",
        "ai-practice": "aiPracticeAssistant",
        "ai-search": "aizyk2mooc",
        "ai-read": "ai-read",
        "ai-writing": "ai-writing",
        "discussions": "topicList",
        "exams": "exam-list",
        "activities": "stuActiveList",
    }.get(tab, tab)


def cmd_open_module(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    course_meta, url = _resolve_module_url(args.course, args.tab)
    opened = _open_or_navigate(
        port,
        url,
        new_tab=args.new_tab,
        match=None if args.new_tab else _module_match_key(args.tab, url),
    )
    time.sleep(1.5)
    payload: dict[str, Any] = {"ok": True, "course": course_meta, "module": args.tab, **opened}
    if args.tab == "tasks":
        payload["note"] = (
            "已打开课程任务引擎入口（含计分 4% 的 AI实践情景对话 situationalDialogue）；"
            "请在页面点击对应任务进入后，复制地址栏 URL 传给 cli.py ai-practice-info --url。"
            "（区别于非计分的 --tab ai-practice / aiPracticeAssistant。）"
        )
    elif args.tab == "ai-practice":
        payload["note"] = (
            "提示：ai-practice 打开的是非计分的 AI助教陪练（aiPracticeAssistant）；"
            "如需计入总评 4% 的 AI实践情景对话（situationalDialogue），请改用 open-module --tab tasks。"
        )
    _emit_json(payload)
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
    payload: dict[str, Any] = {"ok": True, "course": course_meta, "tab_id": tab["id"], "surface_info": info}
    if args.surface == "practice":
        payload["note"] = (
            "提示：--surface practice 打开的是非计分的 AI助教陪练（aiPracticeAssistant）；"
            "如需计入总评 4% 的 AI实践情景对话（situationalDialogue），请改用 open-module --tab tasks。"
        )
    _emit_json(payload)
    return 0


def cmd_ai_inspect(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    info = _eval_json(tab["webSocketDebuggerUrl"], JS_INSPECT_SURFACE)
    payload = {"tab_id": tab["id"], **(info or {})}
    _emit_json(payload)
    return 0


def cmd_ai_prefill(args: argparse.Namespace) -> int:
    if not _require_draft_confirm(args, "ai-prefill"):
        return 2
    text, style_warnings, blocked, style_check = _prepare_chat_text(args)
    if blocked:
        return 2
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    result = _eval_json(tab["webSocketDebuggerUrl"], _build_prefill_js(text, args.surface)) or {}
    payload = {
        "mode": "half_auto_prefill_only",
        "sent": False,
        "tab_id": tab["id"],
        "style_warnings": style_warnings,
        "style_check": style_check,
        **result,
    }
    _emit_json(payload)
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
        _emit_json({"tab_id": tab["id"], **snap})
    else:
        _emit_text(f"Title: {snap.get('title', '')}")
        _emit_text(f"Generating: {snap.get('is_generating', False)} | Turns: {snap.get('message_count', 0)}")
        if snap.get("quota_hint"):
            _emit_text(f"Quota: {snap['quota_hint']}")
        print("---")
        for m in msgs:
            role = "USER" if m.get("role") == "user" else "AI"
            _emit_text(f"[{role}] {m.get('text', '')}\n")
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
        _emit_json({"tab_id": tab["id"], **res})
    else:
        status = "DONE" if res.get("ok") else "TIMEOUT"
        _emit_text(f"[{status}] elapsed={res.get('elapsed_seconds')}s generating={res.get('is_generating')}")
        _emit_text(res.get("last_reply", ""))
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

    text, style_warnings, blocked, style_check = _prepare_chat_text(args)
    if blocked:
        return 2
    port = cdp_client.resolve_port(args.port)
    tab = _select_ai_tab(port, target_id=args.target, match=args.match)
    ws_url = tab["webSocketDebuggerUrl"]

    before = _eval_json(ws_url, JS_READ_CONVERSATION) or {}
    prev_count = int(before.get("assistant_count", 0))
    prev_text = str(before.get("last_reply", ""))

    prefill = _eval_json(ws_url, _build_prefill_js(text, args.surface)) or {}
    if not prefill.get("ok"):
        _emit_json({"ok": False, "stage": "prefill", "style_warnings": style_warnings, "style_check": style_check, **prefill})
        return 1

    # Give reactive UI bindings a moment to enable the Send button.
    time.sleep(0.35)
    click_res = _eval_json(ws_url, _build_click_send_js(str(prefill.get("surface", "")))) or {}
    if not click_res.get("ok"):
        _emit_json(
            {
                "ok": False,
                "stage": "send",
                "style_warnings": style_warnings,
                "style_check": style_check,
                "prefill": prefill,
                "click": click_res,
            }
        )
        return 1

    payload: dict[str, Any] = {
        "ok": True,
        "mode": "full_auto_sent",
        "sent": True,
        "tab_id": tab["id"],
        "style_warnings": style_warnings,
        "style_check": style_check,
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

    _emit_json(payload)
    return 0 if payload["ok"] else 1


# ==============================================================================
# Live-verified `mooc2/work/dowork` (unsubmitted homework staging) JS helpers
# ==============================================================================

JS_WORK_INSPECT = r"""
(() => {
  const isDowork = location.href.includes('/work/dowork');
  const qs = [...document.querySelectorAll('.questionLi.singleQuesId')].map((el, idx) => {
    const qid = el.getAttribute('data') || (el.id || '').replace(/^question/, '');
    const typeInput = qid ? document.querySelector(`#answertype${qid}`) : null;
    const ta = qid ? document.querySelector(`#answer${qid}`) : null;
    const ueInst = (window.UE && window.UE.instants)
      ? Object.values(window.UE.instants).find(i => i && i.key === `answer${qid}`)
      : null;
    const ueHtml = ueInst && typeof ueInst.getContent === 'function' ? ueInst.getContent() : (ta ? ta.value : '');
    const attachEls = [];
    if (ueHtml) {
      const tmp = document.createElement('div');
      tmp.innerHTML = ueHtml;
      tmp.querySelectorAll('iframe.attach-iframe, [module="insertAttach"]').forEach(ifr => {
        attachEls.push({
          objectid: ifr.getAttribute('objectid') || '',
          filename: ifr.getAttribute('filename') || '',
          filetype: ifr.getAttribute('filetype') || '',
          filesize: ifr.getAttribute('filesize') || '',
        });
      });
    }
    const promptNode = el.querySelector('.mark_name') || el;
    return {
      index: idx + 1,
      qid,
      typename: el.getAttribute('typename') || '',
      answertype: typeInput ? typeInput.value : '',
      prompt_preview: (promptNode.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400),
      ueditor_ready: Boolean(ueInst && ueInst.isReady),
      answer_length: (ueHtml || '').length,
      attachments: attachEls,
    };
  });
  const saveBtn = document.querySelector('a[onclick*="saveWork"]');
  const submitBtn = document.querySelector('a.completeBtn[onclick*="submitValidate"], a[onclick*="submitValidate"]');
  const form = document.querySelector('#submitForm');
  return {
    title: document.title,
    url: location.href,
    is_dowork: isDowork,
    has_form: Boolean(form),
    form_action_path: form ? (form.getAttribute('action') || '').split('?')[0] : '',
    upload_ready: Boolean(
      document.querySelector('#uploadEnc') &&
      document.querySelector('#uploadTimeStamp') &&
      document.querySelector('#userId')
    ),
    has_save_draft_button: Boolean(saveBtn),
    has_submit_button: Boolean(submitBtn),
    question_count: qs.length,
    questions: qs,
  };
})()
"""

JS_DIALOGUE_INSPECT = r"""
(() => {
  const url = location.href;
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const startBtn = document.querySelector('button.start-button');
  const ta = document.querySelector('textarea.input-textarea');
  const sendBtn = document.querySelector('button.send-button');
  const finishBtn = document.querySelector('button.finish-button');
  const msgList = document.querySelector('.message-list');
  const loading = document.querySelector('.message-bubble__loading');
  let stage = 'unknown';
  if (isVisible(ta) || isVisible(sendBtn) || isVisible(msgList)) stage = 'chat';
  else if (isVisible(startBtn)) stage = 'pre_start';
  const bodyText = document.body ? document.body.innerText : '';
  const qMatch = bodyText.match(/已练习\s*(\d+)\s*次[\s\S]{0,20}剩余练习次数\s*(\d+)\s*次/);
  return {
    title: document.title,
    url,
    stage,
    has_start_button: Boolean(startBtn && isVisible(startBtn)),
    has_input: Boolean(ta && isVisible(ta)),
    input_selector: ta && isVisible(ta) ? 'textarea.input-textarea' : '',
    has_send_button: Boolean(sendBtn && isVisible(sendBtn)),
    send_enabled: Boolean(sendBtn && isVisible(sendBtn) && !sendBtn.disabled),
    has_finish_button: Boolean(finishBtn && isVisible(finishBtn)),
    is_loading: Boolean(loading && isVisible(loading)),
    quota_hint: qMatch ? `used=${qMatch[1]}, remain=${qMatch[2]}` : '',
    text_preview: bodyText.replace(/\s+/g, ' ').trim().slice(0, 500),
  };
})()
"""

JS_DIALOGUE_READ = r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    return style.display !== 'none' && style.visibility !== 'hidden';
  };
  const rows = [...document.querySelectorAll('.message-list .message-row')];
  const messages = [];
  for (const row of rows) {
    const aiBubble = row.querySelector('.message-bubble--ai');
    const userBubble = row.querySelector('.message-bubble--user, .message-content--user');
    const loading = row.querySelector('.message-bubble__loading');
    if (aiBubble) {
      const md = aiBubble.querySelector('.message-bubble__markdown') || aiBubble;
      const text = (md.innerText || '').trim();
      messages.push({ role: 'assistant', text, loading: Boolean(loading && isVisible(loading)) });
    } else if (userBubble) {
      const text = (userBubble.innerText || '').trim();
      if (text) messages.push({ role: 'user', text, loading: false });
    }
  }
  const loadingAny = [...document.querySelectorAll('.message-bubble__loading')].some(isVisible);
  const assistantMsgs = messages.filter(m => m.role === 'assistant');
  const lastAi = assistantMsgs.length ? assistantMsgs[assistantMsgs.length - 1] : null;
  const finishBtn = document.querySelector('button.finish-button');
  return {
    title: document.title,
    url: location.href,
    is_generating: loadingAny || Boolean(lastAi && lastAi.loading && !lastAi.text),
    message_count: messages.length,
    assistant_count: assistantMsgs.length,
    last_reply: lastAi ? lastAi.text : '',
    has_finish_button: Boolean(finishBtn && isVisible(finishBtn)),
    messages,
  };
})()
"""


def _format_human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes}B"
    if num_bytes < 1024 ** 2:
        return f"{num_bytes / 1024:.2f}K"
    if num_bytes < 1024 ** 3:
        return f"{num_bytes / (1024 ** 2):.2f}M"
    return f"{num_bytes / (1024 ** 3):.2f}G"


def _multipart_encode(field_name: str, filename: str, content: bytes, content_type: str) -> tuple[bytes, str]:
    boundary = f"----nwafu-{uuid.uuid4().hex}"
    safe_name = filename.replace('"', "_").replace("\r", "").replace("\n", "")
    body = b"".join(
        [
            f"--{boundary}\r\n".encode("utf-8"),
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'.encode("utf-8"),
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
            content,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
    )
    return body, f"multipart/form-data; boundary={boundary}"


def _build_work_prefill_js(qid: str, content: str, is_html: bool) -> str:
    qid_json = json.dumps(qid, ensure_ascii=False)
    content_json = json.dumps(content, ensure_ascii=False)
    is_html_js = "true" if is_html else "false"
    return rf"""
(() => {{
  const QID = {qid_json};
  const CONTENT = {content_json};
  const IS_HTML = {is_html_js};
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\n/g, '<br/>');
  const html = IS_HTML ? CONTENT : `<p>${{esc(CONTENT)}}</p>`;
  const ue = window.UE && typeof window.UE.getEditor === 'function' ? window.UE.getEditor(`answer${{QID}}`) : null;
  if (!ue) return {{ ok: false, error: `UEditor instance answer${{QID}} not found.` }};
  if (!ue.isReady) return {{ ok: false, error: `UEditor answer${{QID}} is not ready yet.` }};
  ue.setContent(html);
  if (typeof ue.sync === 'function') ue.sync();
  if (typeof ue.fireEvent === 'function') {{ try {{ ue.fireEvent('contentChange'); }} catch (_) {{}} }}
  return {{
    ok: true,
    qid: QID,
    editor_id: `answer${{QID}}`,
    content_length: ue.getContent().length,
    preview: ue.getContentTxt().slice(0, 140),
  }};
}})()
"""


def _build_work_insert_attach_js(qid: str, obj_id: str, filename: str, ext: str, size_str: str) -> str:
    payload_json = json.dumps(
        {
            "qid": qid,
            "objectid": obj_id,
            "filename": filename,
            "filetype": ext,
            "filesize": size_str,
        },
        ensure_ascii=False,
    )
    return rf"""
(() => {{
  const P = {payload_json};
  const ue = window.UE && typeof window.UE.getEditor === 'function' ? window.UE.getEditor(`answer${{P.qid}}`) : null;
  if (!ue || !ue.isReady) return {{ ok: false, error: `UEditor answer${{P.qid}} not ready.` }};
  const metaJson = JSON.stringify({{ objectid: P.objectid, name: P.filename, type: P.filetype, size: P.filesize }});
  const encodedName = btoa(encodeURIComponent(metaJson));
  const escAttr = (s) => String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const html = `<p><br></p><div class="editor-iframe" contenteditable="false"><iframe frameborder="0" scrolling="no" src="/ananas/common-modules/attachment/insertCloud.html" class="attach-iframe" module="insertAttach" objectid="${{escAttr(P.objectid)}}" filename="${{escAttr(P.filename)}}" filetype="${{escAttr(P.filetype)}}" filesize="${{escAttr(P.filesize)}}" name="${{encodedName}}" style="display: block; max-width: 620px; width: 100%; height: 74px;"></iframe></div><p><br></p>`;
  ue.execCommand('insertHTML', html, true);
  if (typeof ue.sync === 'function') ue.sync();
  return {{
    ok: true,
    qid: P.qid,
    objectid: P.objectid,
    filename: P.filename,
    filetype: P.filetype,
    filesize: P.filesize,
    editor_html_length: ue.getContent().length,
  }};
}})()
"""


def _select_tab_prefer(port: int, keywords: tuple[str, ...], target_id: str | None = None, match: str | None = None) -> dict[str, Any]:
    if target_id or match:
        return cdp_client.select_tab(port, target_id=target_id, match=match)
    tabs = cdp_client.get_page_tabs(port)
    for kw in keywords:
        for tab in tabs:
            if kw in tab.get("url", "").lower():
                return tab
    if not tabs:
        raise cdp_client.CDPError(f"No open page tabs on 127.0.0.1:{port}")
    return tabs[0]


def cmd_work_inspect(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("/work/dowork", "chaoxing.com"), target_id=args.target, match=args.match)
    info = _eval_json(tab["webSocketDebuggerUrl"], JS_WORK_INSPECT) or {}
    _emit_json({"tab_id": tab["id"], **info})
    return 0


def cmd_work_prefill(args: argparse.Namespace) -> int:
    if not _require_draft_confirm(args, "work-prefill"):
        return 2
    port = cdp_client.resolve_port(args.port)
    text = _load_prompt_text(args)
    tab = _select_tab_prefer(port, ("/work/dowork",), target_id=args.target, match=args.match)
    res = _eval_json(tab["webSocketDebuggerUrl"], _build_work_prefill_js(args.qid, text, args.html)) or {}
    payload = {"mode": "half_auto_prefill_only", "saved": False, "submitted": False, "tab_id": tab["id"], **res}
    _emit_json(payload)
    return 0 if res.get("ok") else 1


def cmd_work_attach(args: argparse.Namespace) -> int:
    if not _require_draft_confirm(args, "work-attach"):
        return 2
    file_path = Path(args.file).expanduser().resolve()
    if not file_path.is_file():
        raise ValueError(f"Attachment file not found: {file_path}")
    file_bytes = file_path.read_bytes()
    if not file_bytes:
        raise ValueError(f"Attachment file is empty: {file_path}")
    ext = file_path.suffix.lstrip(".").lower()
    if ext in ("html", "gif"):
        raise ValueError(f"Chaoxing local attachment upload blocks .{ext} files.")

    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("/work/dowork",), target_id=args.target, match=args.match)
    ws_url = tab["webSocketDebuggerUrl"]

    # Read fresh upload auth tokens from the live dowork DOM
    meta = _eval_json(
        ws_url,
        """(() => ({
          url: location.href,
          uploadEnc: (document.querySelector('#uploadEnc') || {}).value || window.uploadEnc || '',
          uploadTimeStamp: (document.querySelector('#uploadTimeStamp') || {}).value || window.currentTime || '',
          uid: (document.querySelector('#userId') || document.querySelector('#uploadUid') || {}).value || window.uid || '',
          uploadType: (document.querySelector('#uploadtype') || {}).value || window.uploadType || 'work',
          uploadDomain: (window.ServerHost && window.ServerHost.uploadDomain) || 'https://mooc1.chaoxing.com/upload-ans',
        }))()""",
    ) or {}
    if not (meta.get("uploadEnc") and meta.get("uploadTimeStamp") and meta.get("uid")):
        raise RuntimeError("Missing #uploadEnc/#uploadTimeStamp/#userId tokens on the dowork tab.")

    # Export cookies directly from the live managed browser (matches active session)
    ver = cdp_client.get_version(port)
    with cdp_client.CDPSession(ver["webSocketDebuggerUrl"]) as bcdp:
        cookies = (bcdp.call("Storage.getCookies") or {}).get("cookies", [])
    cookie_map: dict[str, str] = {}
    for ck in cookies:
        if "chaoxing.com" in (ck.get("domain") or "").lower():
            cookie_map[ck["name"]] = ck.get("value", "")
    cookie_header = "; ".join(f"{k}={v}" for k, v in cookie_map.items())

    upload_url = (
        f"{meta['uploadDomain'].rstrip('/')}/ueditorupload/attachment?"
        + urllib.parse.urlencode(
            {
                "uploadtype": meta["uploadType"],
                "source": "1",
                "enc2": meta["uploadEnc"],
                "t": meta["uploadTimeStamp"],
                "uid": meta["uid"],
            }
        )
    )
    ctype = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    body, mp_header = _multipart_encode("upfile", file_path.name, file_bytes, ctype)
    req = urllib.request.Request(
        upload_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": mp_header,
            "Cookie": cookie_header,
            "Referer": meta["url"],
            "Origin": "https://mooc1.chaoxing.com",
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        },
    )
    with urllib.request.urlopen(req, timeout=120.0) as resp:
        raw_resp = resp.read().decode("utf-8", errors="replace")
    try:
        up_json = json.loads(raw_resp)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Non-JSON upload response: {raw_resp[:240]}") from exc
    if up_json.get("state") != "SUCCESS":
        raise RuntimeError(f"Upload failed: {up_json}")

    up_url = str(up_json.get("url") or "")
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(up_url).query)
    obj_id = (qs.get("objectId") or qs.get("objectid") or [""])[0]
    if not obj_id:
        raise RuntimeError(f"Upload succeeded without objectId in url: {up_url}")
    orig_name = str(up_json.get("original") or file_path.name)
    up_ext = str(up_json.get("fileType") or ext).lstrip(".").lower() or ext
    size_str = _format_human_size(int(up_json.get("size") or len(file_bytes)))

    ins_res = _eval_json(
        ws_url,
        _build_work_insert_attach_js(args.qid, obj_id, orig_name, up_ext, size_str),
    ) or {}
    payload = {
        "mode": "half_auto_attach_only",
        "saved": False,
        "submitted": False,
        "tab_id": tab["id"],
        "file": str(file_path),
        **ins_res,
    }
    _emit_json(payload)
    return 0 if ins_res.get("ok") else 1


def cmd_work_save_draft(args: argparse.Namespace) -> int:
    if not _require_draft_confirm(args, "work-save-draft", WORK_SAVE_RISK_NOTICE):
        return 2
    print(WORK_SAVE_RISK_NOTICE, file=sys.stderr)
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("/work/dowork",), target_id=args.target, match=args.match)
    res = _eval_json(
        tab["webSocketDebuggerUrl"],
        """(() => {
          if (typeof window.saveWork !== 'function') return { ok: false, error: 'window.saveWork() not found.' };
          const btn = document.querySelector('a[onclick*="saveWork"]');
          window.saveWork();
          return { ok: true, triggered: 'saveWork()', has_button: Boolean(btn), submitted: false };
        })()""",
    ) or {}
    if res.get("ok"):
        time.sleep(1.5)
        toast = _eval_json(
            tab["webSocketDebuggerUrl"],
            "(() => ({ toast: ((document.querySelector('#dialogToast') || {}).innerText || '').replace(/\\s+/g,' ').trim() }))()",
        ) or {}
        res["toast_after_save"] = toast.get("toast", "")
    _emit_json({"tab_id": tab["id"], **res})
    return 0 if res.get("ok") else 1


def _dialogue_insert_text_via_cdp(ws_url: str, text: str) -> dict[str, Any]:
    """Focus `textarea.input-textarea`, clear existing text, and type via CDP `Input.insertText`.

    Works cleanly even when `notAllowPaste=1` blocks DOM paste events, without
    tampering with page event listeners or installing userscripts. Uses
    `execCommand('delete')` (plus native-setter fallback) because raw CDP
    `Backspace` key events are ignored on macOS Chrome without editing commands.
    """
    with cdp_client.CDPSession(ws_url, timeout=15.0) as cdp:
        focus_res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                  const ta = document.querySelector('textarea.input-textarea');
                  if (!ta) return { ok: false, error: 'textarea.input-textarea not found (click 开始对话 first?).' };
                  ta.focus();
                  const prevLen = (ta.value || '').length;
                  if (prevLen > 0) {
                    ta.select();
                    try { document.execCommand('delete', false); } catch (_) {}
                    if ((ta.value || '').length > 0) {
                      const desc = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value');
                      if (desc && desc.set) desc.set.call(ta, '');
                      else ta.value = '';
                      ta.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                  }
                  return { ok: true, prev_len: prevLen, cleared_len: (ta.value || '').length };
                })()""",
                "returnByValue": True,
            },
        )
        fv = focus_res.get("result", {}).get("value") or {}
        if not fv.get("ok"):
            return fv
        if text:
            cdp.call("Input.insertText", {"text": text})
        # Allow Vue reactive disabled binding on button.send-button to flush.
        verify_res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": """new Promise(resolve => setTimeout(() => {
                  const ta = document.querySelector('textarea.input-textarea');
                  const btn = document.querySelector('button.send-button');
                  resolve({
                    ok: true,
                    input_selector: 'textarea.input-textarea',
                    value_length: ta ? (ta.value || '').length : 0,
                    value_preview: ta ? (ta.value || '').slice(0, 120) : '',
                    has_send_button: Boolean(btn),
                    send_enabled: Boolean(btn && !btn.disabled),
                  });
                }, 60))""",
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        return verify_res.get("result", {}).get("value") or {"ok": False, "error": "Failed to verify inserted text."}


def _dialogue_wait_for_reply(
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
    last_seen = ""
    while time.monotonic() < deadline:
        snap = _eval_json(ws_url, JS_DIALOGUE_READ) or {}
        last_snapshot = snap
        reply = str(snap.get("last_reply") or "")
        a_count = int(snap.get("assistant_count") or 0)
        is_gen = bool(snap.get("is_generating"))
        has_new = (
            a_count > prev_count or (reply and reply != (prev_text or ""))
            if prev_count is not None
            else (bool(reply and reply != prev_text) if prev_text is not None else bool(reply))
        )
        if has_new and reply and not is_gen:
            if reply == last_seen:
                stable_ticks += 1
                if stable_ticks >= 2:
                    return {"ok": True, "timed_out": False, "elapsed_seconds": round(time.monotonic() - start, 2), **snap}
            else:
                last_seen = reply
                stable_ticks = 0
        else:
            last_seen = reply
            stable_ticks = 0
        time.sleep(max(0.25, poll))
    return {"ok": False, "timed_out": True, "elapsed_seconds": round(time.monotonic() - start, 2), **last_snapshot}


def cmd_dialogue_info(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("situationaldialogue", "chaoxing.com"), target_id=args.target, match=args.match)
    dom_info = _eval_json(tab["webSocketDebuggerUrl"], JS_DIALOGUE_INSPECT) or {}
    payload: dict[str, Any] = {"tab_id": tab["id"], **dom_info}
    # Best-effort enrich with read-only `load-data` metadata when URL has required params
    url = str(dom_info.get("url") or "")
    if "publishRelationUuid=" in url:
        try:
            chaoxing_dir = REPO_ROOT / "scripts" / "chaoxing"
            if str(chaoxing_dir) not in sys.path:
                sys.path.insert(0, str(chaoxing_dir))
            from client import ChaoxingClient

            c = ChaoxingClient()
            c.load_cookies_from_file()
            meta = c.get_ai_practice_info(url)
            payload["metadata"] = meta
            payload["active_record_uuid"] = meta.get("record_uuid") or ""
            payload["record_status"] = meta.get("record_status")
            payload["started_quota"] = (
                f"used={meta.get('answer_count')}, remain={meta.get('remain_answer_count')}"
            )
            payload["scored_quota"] = (
                f"used={meta.get('score_count')}, remain={meta.get('remain_score_count')}"
            )
        except Exception as exc:
            payload["metadata_error"] = redact_text(str(exc))
    _emit_json(payload)
    return 0


def cmd_dialogue_prefill(args: argparse.Namespace) -> int:
    if not _require_draft_confirm(args, "dialogue-prefill"):
        return 2
    text, style_warnings, blocked, style_check = _prepare_chat_text(args)
    if blocked:
        return 2
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("situationaldialogue",), target_id=args.target, match=args.match)
    res = _dialogue_insert_text_via_cdp(tab["webSocketDebuggerUrl"], text)
    _emit_json(
        {
            "mode": "half_auto_cdp_insert_text",
            "sent": False,
            "tab_id": tab["id"],
            "style_warnings": style_warnings,
            "style_check": style_check,
            **res,
        }
    )
    return 0 if res.get("ok") else 1


def cmd_dialogue_read(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("situationaldialogue",), target_id=args.target, match=args.match)
    snap = _eval_json(tab["webSocketDebuggerUrl"], JS_DIALOGUE_READ) or {}
    msgs = snap.get("messages", [])
    if args.limit > 0:
        msgs = msgs[-args.limit:]
        snap["messages"] = msgs
    if args.json:
        _emit_json({"tab_id": tab["id"], **snap})
    else:
        _emit_text(f"Title: {snap.get('title', '')} | Generating: {snap.get('is_generating', False)} | Turns: {snap.get('message_count', 0)}")
        for m in msgs:
            role = "USER" if m.get("role") == "user" else "AI"
            _emit_text(f"[{role}] {m.get('text', '')}\n")
    return 0


def cmd_dialogue_wait_reply(args: argparse.Namespace) -> int:
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("situationaldialogue",), target_id=args.target, match=args.match)
    res = _dialogue_wait_for_reply(
        tab["webSocketDebuggerUrl"],
        timeout=args.timeout,
        poll=args.poll,
        prev_count=args.prev_count,
        prev_text=args.prev_text,
    )
    if args.json:
        _emit_json({"tab_id": tab["id"], **res})
    else:
        _emit_text(f"[{'DONE' if res.get('ok') else 'TIMEOUT'}] elapsed={res.get('elapsed_seconds')}s")
        _emit_text(res.get("last_reply", ""))
    return 0 if res.get("ok") else 1


def cmd_dialogue_send(args: argparse.Namespace) -> int:
    if not (args.auto_send and args.ack_risk):
        print(
            "REFUSED: Full-auto dialogue-send requires BOTH --auto-send and --ack-risk.\n"
            + RISK_NOTICE,
            file=sys.stderr,
        )
        return 2
    print(RISK_NOTICE, file=sys.stderr)
    text, style_warnings, blocked, style_check = _prepare_chat_text(args)
    if blocked:
        return 2
    port = cdp_client.resolve_port(args.port)
    tab = _select_tab_prefer(port, ("situationaldialogue",), target_id=args.target, match=args.match)
    ws_url = tab["webSocketDebuggerUrl"]

    before = _eval_json(ws_url, JS_DIALOGUE_READ) or {}
    prev_count = int(before.get("assistant_count") or 0)
    prev_text = str(before.get("last_reply") or "")

    prefill = _dialogue_insert_text_via_cdp(ws_url, text)
    if not prefill.get("ok"):
        _emit_json({"ok": False, "stage": "prefill", "style_warnings": style_warnings, "style_check": style_check, **prefill})
        return 1
    time.sleep(0.3)
    click_res = _eval_json(
        ws_url,
        """(() => {
          const btn = document.querySelector('button.send-button');
          if (!btn) return { ok: false, error: 'button.send-button not found.' };
          if (btn.disabled) return { ok: false, error: 'button.send-button is disabled.' };
          btn.click();
          return { ok: true, selector: 'button.send-button', finished: false };
        })()""",
    ) or {}
    if not click_res.get("ok"):
        _emit_json(
            {
                "ok": False,
                "stage": "send",
                "style_warnings": style_warnings,
                "style_check": style_check,
                "prefill": prefill,
                "click": click_res,
            }
        )
        return 1
    payload: dict[str, Any] = {
        "ok": True,
        "mode": "full_auto_sent",
        "sent": True,
        "finished": False,
        "tab_id": tab["id"],
        "style_warnings": style_warnings,
        "style_check": style_check,
        "prefill": prefill,
        "click": click_res,
    }
    if args.wait_reply:
        reply_res = _dialogue_wait_for_reply(ws_url, timeout=args.timeout, poll=args.poll, prev_count=prev_count, prev_text=prev_text)
        payload["reply"] = reply_res
        payload["ok"] = bool(reply_res.get("ok"))
    _emit_json(payload)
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

    p_mod = sub.add_parser(
        "open-module",
        help="Open a Chaoxing course module tab in the managed browser (use --tab tasks for scored situationalDialogue)",
    )
    p_mod.add_argument("--course", required=True, help="Course classId, courseId, or keyword (e.g. 软工2503)")
    p_mod.add_argument(
        "--tab",
        required=True,
        choices=ALLOWED_MODULES,
        help="Module tab: tasks=任务引擎(含计分4%% AI实践 situationalDialogue); ai-practice=非计分 AI助教陪练(aiPracticeAssistant)",
    )
    p_mod.add_argument("--new-tab", action="store_true", help="Always open a new tab instead of reusing matching tab")
    p_mod.set_defaults(func=cmd_open_module)

    p_ai_open = sub.add_parser("ai-open", help="Open or focus a Chaoxing AI surface for a course")
    p_ai_open.add_argument("--course", required=True, help="Course classId, courseId, or keyword")
    p_ai_open.add_argument(
        "--surface",
        choices=("workbench", "practice", "search", "read", "writing"),
        default="practice",
        help="AI surface to open (default: practice=非计分 AI陪练 aiPracticeAssistant; 计分情景对话请用 open-module --tab tasks)",
    )
    p_ai_open.add_argument("--new-tab", action="store_true")
    p_ai_open.set_defaults(func=cmd_ai_open)

    p_ins = sub.add_parser("ai-inspect", help="Inspect current AI tab input/send/quota state (read-only)")
    p_ins.add_argument("--target", help="Target ID prefix")
    p_ins.add_argument("--match", help="Tab title/URL substring")
    p_ins.set_defaults(func=cmd_ai_inspect)

    p_pre = sub.add_parser("ai-prefill", help="[Draft-gated half-auto] Prefill prompt WITHOUT clicking Send (requires --confirm-draft)")
    p_pre.add_argument("--text", help="Prompt text to prefill")
    p_pre.add_argument("--file", help="UTF-8 file containing prompt text")
    p_pre.add_argument("--surface", choices=("auto", "practice", "practice-chat", "search"), default="auto")
    p_pre.add_argument("--target", help="Target ID prefix")
    p_pre.add_argument("--match", help="Tab title/URL substring")
    p_pre.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only prefill (never sends)")
    p_pre.add_argument("--phase", choices=VALID_PHASES, default="middle", help="Dialogue turn phase: opening | middle (default) | closing")
    p_pre.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers (**, `, #, - ) before linting/prefilling")
    p_pre.add_argument("--strict-style", action="store_true", help="Refuse with exit code 2 if student-chat style warnings are triggered")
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
    p_send.add_argument("--phase", choices=VALID_PHASES, default="middle", help="Dialogue turn phase: opening | middle (default) | closing")
    p_send.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers (**, `, #, - ) before linting/sending")
    p_send.add_argument("--strict-style", action="store_true", help="Refuse with exit code 2 if student-chat style warnings are triggered")
    p_send.set_defaults(func=cmd_ai_send)

    # --- Unsubmitted `mooc2/work/dowork` staging (NEVER auto-submits final homework!) ---
    p_wi = sub.add_parser("work-inspect", help="Inspect live mooc2/work/dowork questions, UEditor & attachments (read-only)")
    p_wi.add_argument("--target", help="Target ID prefix")
    p_wi.add_argument("--match", help="Tab title/URL substring (e.g. dowork)")
    p_wi.set_defaults(func=cmd_work_inspect)

    p_wp = sub.add_parser("work-prefill", help="[Draft-gated] Prefill a dowork UEditor answer WITHOUT saving or submitting (requires --confirm-draft)")
    p_wp.add_argument("--qid", required=True, help="Question ID (from work-inspect)")
    p_wp.add_argument("--text", help="Plain text or HTML content")
    p_wp.add_argument("--file", help="UTF-8 file containing answer text or HTML")
    p_wp.add_argument("--html", action="store_true", help="Treat input as raw HTML instead of plain text")
    p_wp.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only prefill (never saves or submits)")
    p_wp.add_argument("--target", help="Target ID prefix")
    p_wp.add_argument("--match", help="Tab title/URL substring")
    p_wp.set_defaults(func=cmd_work_prefill)

    p_wa = sub.add_parser("work-attach", help="[Draft-gated] Upload local file and insert into dowork UEditor (requires --confirm-draft)")
    p_wa.add_argument("--qid", required=True, help="Question ID (from work-inspect)")
    p_wa.add_argument("--file", required=True, help="Path to local file to upload (max 500MB; .html/.gif blocked)")
    p_wa.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only attachment upload (never submits)")
    p_wa.add_argument("--target", help="Target ID prefix")
    p_wa.add_argument("--match", help="Tab title/URL substring")
    p_wa.set_defaults(func=cmd_work_attach)

    p_ws = sub.add_parser("work-save-draft", help="[Draft-gated] Trigger dowork 「暂时保存」 draft save only (requires --confirm-draft; NEVER submits)")
    p_ws.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only save (never final submits)")
    p_ws.add_argument("--ack-risk", action="store_true", help="Optional risk acknowledgment flag (also requires --confirm-draft)")
    p_ws.add_argument("--target", help="Target ID prefix")
    p_ws.add_argument("--match", help="Tab title/URL substring")
    p_ws.set_defaults(func=cmd_work_save_draft)

    # --- Real `AI实践-作答` (`situationalDialogue`) copilot ---
    p_di = sub.add_parser("dialogue-info", help="Inspect live situationalDialogue DOM & read-only load-data metadata")
    p_di.add_argument("--target", help="Target ID prefix")
    p_di.add_argument("--match", help="Tab title/URL substring")
    p_di.set_defaults(func=cmd_dialogue_info)

    p_dp = sub.add_parser("dialogue-prefill", help="[Draft-gated half-auto] Type message via CDP Input.insertText (requires --confirm-draft)")
    p_dp.add_argument("--text", help="Message text to insert")
    p_dp.add_argument("--file", help="UTF-8 file containing message text")
    p_dp.add_argument("--confirm-draft", action="store_true", help="Explicitly confirm draft-only prefill (never sends)")
    p_dp.add_argument("--target", help="Target ID prefix")
    p_dp.add_argument("--match", help="Tab title/URL substring")
    p_dp.add_argument("--phase", choices=VALID_PHASES, default="middle", help="Dialogue turn phase: opening | middle (default) | closing")
    p_dp.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers (**, `, #, - ) before linting/prefilling")
    p_dp.add_argument("--strict-style", action="store_true", help="Refuse with exit code 2 if student-chat style warnings are triggered")
    p_dp.set_defaults(func=cmd_dialogue_prefill)

    p_dr = sub.add_parser("dialogue-read", help="Read situationalDialogue conversation messages (read-only)")
    p_dr.add_argument("--limit", type=int, default=10, help="Last N messages (0 = all)")
    p_dr.add_argument("--target", help="Target ID prefix")
    p_dr.add_argument("--match", help="Tab title/URL substring")
    p_dr.add_argument("--json", action="store_true")
    p_dr.set_defaults(func=cmd_dialogue_read)

    p_dw = sub.add_parser("dialogue-wait-reply", help="Wait for situationalDialogue AI reply to finish")
    p_dw.add_argument("--timeout", type=float, default=90.0)
    p_dw.add_argument("--poll", type=float, default=1.0)
    p_dw.add_argument("--prev-count", type=int, default=None)
    p_dw.add_argument("--prev-text", default=None)
    p_dw.add_argument("--target", help="Target ID prefix")
    p_dw.add_argument("--match", help="Tab title/URL substring")
    p_dw.add_argument("--json", action="store_true")
    p_dw.set_defaults(func=cmd_dialogue_wait_reply)

    p_ds = sub.add_parser("dialogue-send", help="[Full-auto opt-in] Type & send in situationalDialogue (requires --auto-send --ack-risk; never clicks 结束对话)")
    p_ds.add_argument("--text", help="Message text to send")
    p_ds.add_argument("--file", help="UTF-8 file containing message text")
    p_ds.add_argument("--auto-send", action="store_true", help="Opt into clicking button.send-button automatically")
    p_ds.add_argument("--ack-risk", action="store_true", help="Acknowledge 误发/配额消耗/不可撤回/风控 risks")
    p_ds.add_argument("--wait-reply", action="store_true")
    p_ds.add_argument("--timeout", type=float, default=90.0)
    p_ds.add_argument("--poll", type=float, default=1.0)
    p_ds.add_argument("--target", help="Target ID prefix")
    p_ds.add_argument("--match", help="Tab title/URL substring")
    p_ds.add_argument("--phase", choices=VALID_PHASES, default="middle", help="Dialogue turn phase: opening | middle (default) | closing")
    p_ds.add_argument("--strip-markdown", action="store_true", help="Strip common Markdown markers (**, `, #, - ) before linting/sending")
    p_ds.add_argument("--strict-style", action="store_true", help="Refuse with exit code 2 if student-chat style warnings are triggered")
    p_ds.set_defaults(func=cmd_dialogue_send)

    return parser


def main(argv: list[str] | None = None) -> int:
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (cdp_client.CDPError, RuntimeError, ValueError, OSError, Exception) as exc:
        print(f"Error: {redact_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
