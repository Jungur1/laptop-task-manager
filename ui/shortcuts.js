/* 앱 내부 작업 실행 단축키 정규화·충돌 검사·포커스/상태 판정 공용 모듈 (브라우저 + Node 테스트 겸용) */

(function (root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  root.LtmShortcuts = api;
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const DEFAULT_START_SHORTCUT = "Ctrl+Enter";
  const DEFAULT_GUI_START_SHORTCUT = "Ctrl+G";
  const DEFAULT_CLI_START_SHORTCUT = "Ctrl+C";
  const CONFIRM_SHORTCUT_KEY = "Enter";
  const PENDING_TIMEOUT_MS = 3000;
  const DEFAULT_SHORTCUT_START_MODE = "last";

  const RESERVED_SHORTCUTS = Object.freeze({
    F5: "요청함 새로고침 (F5)",
    "Ctrl+K": "요청 검색 포커스 (Ctrl+K)",
    ArrowUp: "요청 목록 위로 이동 (↑)",
    ArrowDown: "요청 목록 아래로 이동 (↓)",
    Escape: "모달 닫기 / 키 변경 취소 (Esc)",
  });

  const MODIFIER_KEYS = new Set(["Control", "Shift", "Alt", "Meta", "AltGraph"]);

  const KEY_ALIASES = Object.freeze({
    enter: "Enter",
    return: "Enter",
    esc: "Escape",
    escape: "Escape",
    space: "Space",
    spacebar: "Space",
    " ": "Space",
    tab: "Tab",
    backspace: "Backspace",
    del: "Delete",
    delete: "Delete",
    ins: "Insert",
    insert: "Insert",
    home: "Home",
    end: "End",
    pageup: "PageUp",
    pgup: "PageUp",
    pagedown: "PageDown",
    pgdn: "PageDown",
    up: "ArrowUp",
    arrowup: "ArrowUp",
    down: "ArrowDown",
    arrowdown: "ArrowDown",
    left: "ArrowLeft",
    arrowleft: "ArrowLeft",
    right: "ArrowRight",
    arrowright: "ArrowRight",
  });

  const CODE_TO_KEY = Object.freeze({
    Space: "Space",
    Enter: "Enter",
    NumpadEnter: "Enter",
    Tab: "Tab",
    Backspace: "Backspace",
    Delete: "Delete",
    Insert: "Insert",
    Home: "Home",
    End: "End",
    PageUp: "PageUp",
    PageDown: "PageDown",
    ArrowUp: "ArrowUp",
    ArrowDown: "ArrowDown",
    ArrowLeft: "ArrowLeft",
    ArrowRight: "ArrowRight",
    Escape: "Escape",
    Backquote: "`",
    Minus: "-",
    Equal: "=",
    BracketLeft: "[",
    BracketRight: "]",
    Backslash: "\\",
    Semicolon: ";",
    Quote: "'",
    Comma: ",",
    Period: ".",
    Slash: "/",
  });

  const FUNCTION_KEY_RE = /^f([1-9]|1[0-2])$/i;
  const SINGLE_CHAR_RE = /^[a-z0-9`\-=[\]\\;',./]$/i;
  const SHIFT_ONLY_ALLOWED_KEYS = new Set([
    "Enter",
    "Space",
    "Tab",
    "Insert",
    "Delete",
    "Home",
    "End",
    "PageUp",
    "PageDown",
  ]);
  const NON_TEXT_INPUT_TYPES = new Set([
    "checkbox",
    "radio",
    "button",
    "submit",
    "reset",
    "range",
    "color",
    "file",
    "hidden",
    "image",
  ]);

  function normalizeKeyToken(rawKey) {
    if (rawKey === undefined || rawKey === null) return "";
    const raw = String(rawKey);
    if (raw === " ") return "Space";
    const token = raw.trim();
    if (!token) return "";
    const low = token.toLowerCase();
    if (low === "ctrl" || low === "control" || low === "alt" || low === "shift" || low === "meta" || low === "altgraph") {
      return "";
    }
    if (KEY_ALIASES[low]) return KEY_ALIASES[low];
    const fnMatch = FUNCTION_KEY_RE.exec(low);
    if (fnMatch) return `F${fnMatch[1]}`;
    if (token.length === 1 && SINGLE_CHAR_RE.test(token)) {
      return token.toUpperCase();
    }
    return "";
  }

  function extractKeyFromEvent(e) {
    if (!e) return "";
    const key = e.key || "";
    if (MODIFIER_KEYS.has(key)) return "";
    const fromKey = normalizeKeyToken(key);
    if (fromKey) return fromKey;

    // 한글 IME나 Alt 조합 등에서 e.key가 Process/특수문자로 올 때 e.code로 폴백
    const code = e.code || "";
    if (CODE_TO_KEY[code]) return CODE_TO_KEY[code];
    if (/^Key([A-Z])$/.test(code)) return code.slice(3);
    if (/^Digit([0-9])$/.test(code)) return code.slice(5);
    const fnCode = /^F([1-9]|1[0-2])$/.exec(code);
    if (fnCode) return `F${fnCode[1]}`;
    return "";
  }

  function fromKeyboardEvent(e) {
    if (!e) return { isModifierOnly: false, hasMeta: false, shortcut: "" };
    if (MODIFIER_KEYS.has(e.key || "")) {
      return { isModifierOnly: true, hasMeta: Boolean(e.metaKey), shortcut: "" };
    }
    const mainKey = extractKeyFromEvent(e);
    if (!mainKey) {
      return { isModifierOnly: false, hasMeta: Boolean(e.metaKey), shortcut: "" };
    }
    const mods = [];
    if (e.ctrlKey) mods.push("Ctrl");
    if (e.altKey) mods.push("Alt");
    if (e.shiftKey) mods.push("Shift");
    const shortcut = mods.length ? `${mods.join("+")}+${mainKey}` : mainKey;
    return {
      isModifierOnly: false,
      hasMeta: Boolean(e.metaKey),
      shortcut: e.metaKey ? `Meta+${shortcut}` : shortcut,
    };
  }

  function parseShortcut(raw) {
    const text = String(raw || "").trim();
    if (!text) return { mods: [], mainKey: "", hasMeta: false };
    const parts = text
      .split("+")
      .map((p) => p.trim())
      .filter(Boolean);
    if (!parts.length) return { mods: [], mainKey: "", hasMeta: false };

    const modSet = new Set();
    let hasMeta = false;
    let mainKey = "";
    for (const part of parts) {
      const low = part.toLowerCase();
      if (low === "ctrl" || low === "control") modSet.add("Ctrl");
      else if (low === "alt" || low === "option") modSet.add("Alt");
      else if (low === "shift") modSet.add("Shift");
      else if (low === "meta" || low === "cmd" || low === "command" || low === "win") hasMeta = true;
      else {
        const norm = normalizeKeyToken(part);
        if (!norm || mainKey) return { mods: [], mainKey: "", hasMeta };
        mainKey = norm;
      }
    }
    const mods = ["Ctrl", "Alt", "Shift"].filter((m) => modSet.has(m));
    return { mods, mainKey, hasMeta };
  }

  function normalizeShortcut(raw) {
    const { mods, mainKey, hasMeta } = parseShortcut(raw);
    if (hasMeta || !mainKey) return "";
    return mods.length ? `${mods.join("+")}+${mainKey}` : mainKey;
  }

  function validateShortcut(raw) {
    const { mods, mainKey, hasMeta } = parseShortcut(raw);
    if (hasMeta) {
      return {
        ok: false,
        code: "UNSUPPORTED_MODIFIER",
        normalized: "",
        message: "Windows(Meta) 키는 OS 단축키와 충돌할 수 있어 사용할 수 없습니다. Ctrl·Alt·Shift 조합을 사용하세요.",
      };
    }
    if (!mainKey) {
      return {
        ok: false,
        code: "INVALID_KEY",
        normalized: "",
        message: "유효한 단축키 조합이 아닙니다. 예: Ctrl+Enter, Alt+Enter, Ctrl+Shift+R",
      };
    }

    const normalized = mods.length ? `${mods.join("+")}+${mainKey}` : mainKey;
    if (RESERVED_SHORTCUTS[normalized]) {
      const conflictWith = RESERVED_SHORTCUTS[normalized];
      return {
        ok: false,
        code: "CONFLICT",
        normalized,
        conflictWith,
        message: `기존 단축키 '${conflictWith}'와 겹쳐 등록할 수 없습니다.`,
      };
    }

    const isFnKey = FUNCTION_KEY_RE.test(mainKey);
    const hasShiftOnly = mods.length === 1 && mods[0] === "Shift";
    if (mods.length === 0 && !isFnKey) {
      return {
        ok: false,
        code: "MODIFIER_REQUIRED",
        normalized,
        message: "Ctrl·Alt·Shift 같은 조합 키 없이 단일 키만 등록하면 입력 중 오작동할 수 있습니다. 조합 키와 함께 누르거나 F1~F12 키를 사용하세요.",
      };
    }
    if (hasShiftOnly && !isFnKey && !SHIFT_ONLY_ALLOWED_KEYS.has(mainKey)) {
      return {
        ok: false,
        code: "MODIFIER_REQUIRED",
        normalized,
        message: "Shift와 문자 키 조합은 입력 중 오작동할 수 있습니다. Ctrl 또는 Alt 조합 키와 함께 등록하세요.",
      };
    }

    return {
      ok: true,
      code: "OK",
      normalized,
      message: "",
    };
  }

  function validateShortcutPair(guiRaw, cliRaw) {
    const guiCheck = validateShortcut(guiRaw);
    if (!guiCheck.ok) {
      return {
        ok: false,
        target: "gui",
        code: guiCheck.code || "INVALID_KEY",
        gui: "",
        cli: "",
        message: `GUI 실행 단축키 오류: ${guiCheck.message || "유효하지 않은 단축키입니다."}`,
      };
    }
    const cliCheck = validateShortcut(cliRaw);
    if (!cliCheck.ok) {
      return {
        ok: false,
        target: "cli",
        code: cliCheck.code || "INVALID_KEY",
        gui: guiCheck.normalized,
        cli: "",
        message: `CLI 실행 단축키 오류: ${cliCheck.message || "유효하지 않은 단축키입니다."}`,
      };
    }
    if (guiCheck.normalized === cliCheck.normalized) {
      return {
        ok: false,
        target: "pair",
        code: "DUPLICATE_SHORTCUT",
        gui: guiCheck.normalized,
        cli: cliCheck.normalized,
        message: `GUI 실행 단축키와 CLI 실행 단축키에 같은 조합('${guiCheck.normalized}')을 설정할 수 없습니다. 서로 다른 첫 키 조합을 지정하세요.`,
      };
    }
    return {
      ok: true,
      target: "",
      code: "OK",
      gui: guiCheck.normalized,
      cli: cliCheck.normalized,
      message: "",
    };
  }

  function formatSequentialShortcut(prefixShortcut) {
    const norm = normalizeShortcut(prefixShortcut) || String(prefixShortcut || "").trim();
    return norm ? `${norm} → ${CONFIRM_SHORTCUT_KEY}` : CONFIRM_SHORTCUT_KEY;
  }

  function isModifierOnlyEvent(e) {
    return Boolean(e && MODIFIER_KEYS.has(e.key || ""));
  }

  function isConfirmEnterEvent(e) {
    if (!e) return false;
    if (e.ctrlKey || e.altKey || e.shiftKey || e.metaKey) return false;
    const key = e.key || "";
    const code = e.code || "";
    return key === "Enter" || code === "Enter" || code === "NumpadEnter";
  }

  function hasNonEmptySelection(selectionObj) {
    if (!selectionObj) return false;
    if (selectionObj.isCollapsed === true) return false;
    try {
      const text = typeof selectionObj.toString === "function" ? String(selectionObj.toString()) : String(selectionObj);
      return text.length > 0;
    } catch (_err) {
      return false;
    }
  }

  function shouldBlockCopyShortcut(matchedShortcut, selectionObj) {
    const norm = normalizeShortcut(matchedShortcut);
    if (norm !== "Ctrl+C") return false;
    return hasNonEmptySelection(selectionObj);
  }

  function matchSequentialPrefix(e, opts) {
    if (!e || e.repeat) return null;
    const o = opts || {};
    if (isTextInputElement(o.activeElement)) return null;
    const guiShortcut = normalizeShortcut(o.guiShortcut || DEFAULT_GUI_START_SHORTCUT) || DEFAULT_GUI_START_SHORTCUT;
    const cliShortcut = normalizeShortcut(o.cliShortcut || DEFAULT_CLI_START_SHORTCUT) || DEFAULT_CLI_START_SHORTCUT;

    if (matchesShortcut(e, guiShortcut)) {
      if (shouldBlockCopyShortcut(guiShortcut, o.selection)) return null;
      return "gui";
    }
    if (matchesShortcut(e, cliShortcut)) {
      if (shouldBlockCopyShortcut(cliShortcut, o.selection)) return null;
      return "cli";
    }
    return null;
  }

  function resolvePendingKeyAction(pendingMode, e) {
    if (!pendingMode) return { action: "none" };
    if (!e || e.repeat) return { action: "ignore" };
    if (isModifierOnlyEvent(e)) return { action: "ignore" };
    if (isConfirmEnterEvent(e)) {
      return { action: "confirm", mode: pendingMode };
    }
    if (e.key === "Escape" || e.code === "Escape") {
      return { action: "cancel", reason: "escape", consumeEvent: true };
    }
    return { action: "cancel", reason: "other_key", consumeEvent: false };
  }

  function matchesShortcut(e, configuredShortcut) {
    const target = normalizeShortcut(configuredShortcut || DEFAULT_START_SHORTCUT);
    if (!target) return false;
    const captured = fromKeyboardEvent(e);
    if (captured.isModifierOnly || captured.hasMeta || !captured.shortcut) return false;
    return captured.shortcut === target;
  }

  function isTextInputElement(el) {
    if (!el) return false;
    const tag = String(el.tagName || "").toLowerCase();
    if (tag === "textarea" || tag === "select") return true;
    if (tag === "input") {
      const type = String(el.type || "text").toLowerCase();
      return !NON_TEXT_INPUT_TYPES.has(type);
    }
    if (el.isContentEditable) return true;
    if (typeof el.getAttribute === "function") {
      const ce = el.getAttribute("contenteditable");
      if (ce === "" || String(ce).toLowerCase() === "true") return true;
    }
    return false;
  }

  function resolveEffectiveStartMode(shortcutStartMode, lastStartMode) {
    const mode = String(shortcutStartMode || DEFAULT_SHORTCUT_START_MODE).toLowerCase();
    if (mode === "gui" || mode === "cli") return mode;
    const last = String(lastStartMode || "").toLowerCase();
    return last === "cli" ? "cli" : "gui";
  }

  function getRequestStartState(req, mode) {
    if (!req) {
      return {
        canStart: false,
        reason: mode === "cli" ? "CLI로 시작할 요청을 먼저 선택하세요." : "시작할 요청을 먼저 선택하세요.",
      };
    }
    if (req.status === "완료" || req.status === "취소") {
      return {
        canStart: false,
        reason: `이미 ${req.status}된 요청은 실행할 수 없습니다.`,
      };
    }
    if (req.cliRun && req.cliRun.state === "running") {
      return {
        canStart: false,
        reason: "이미 이 요청을 CLI로 실행 중입니다.",
      };
    }
    if (req.isTracking || req.status === "처리중") {
      return {
        canStart: false,
        reason: "이미 실행 중인 요청입니다.",
      };
    }
    return { canStart: true, reason: "" };
  }

  function formatModeSummary(shortcutStartMode, lastStartMode) {
    const mode = String(shortcutStartMode || DEFAULT_SHORTCUT_START_MODE).toLowerCase();
    if (mode === "gui") return "GUI로 시작";
    if (mode === "cli") return "CLI로 시작";
    const eff = resolveEffectiveStartMode(mode, lastStartMode);
    return `마지막으로 쓴 방식 (현재: ${eff === "cli" ? "CLI로 시작" : "GUI로 시작"})`;
  }

  return {
    DEFAULT_START_SHORTCUT,
    DEFAULT_GUI_START_SHORTCUT,
    DEFAULT_CLI_START_SHORTCUT,
    CONFIRM_SHORTCUT_KEY,
    PENDING_TIMEOUT_MS,
    DEFAULT_SHORTCUT_START_MODE,
    RESERVED_SHORTCUTS,
    normalizeKeyToken,
    extractKeyFromEvent,
    fromKeyboardEvent,
    parseShortcut,
    normalizeShortcut,
    validateShortcut,
    validateShortcutPair,
    formatSequentialShortcut,
    isModifierOnlyEvent,
    isConfirmEnterEvent,
    hasNonEmptySelection,
    shouldBlockCopyShortcut,
    matchSequentialPrefix,
    resolvePendingKeyAction,
    matchesShortcut,
    isTextInputElement,
    resolveEffectiveStartMode,
    getRequestStartState,
    formatModeSummary,
  };
});
