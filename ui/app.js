/* 노트북 작업 관리 (하이브리드) · Apple Liquid Glass 인터랙티브 대시보드 (비동기·저부하 최적화) */

(() => {
  "use strict";

  const LIST_PAGE_SIZE = 60;
  const Shortcuts = window.LtmShortcuts;

  const state = {
    config: {},
    requests: [],
    reqMap: new Map(),
    bodyCache: new Map(),
    queueCards: [],
    watcherStatus: { activeCount: 0, mode: "idle", label: "대기 중 (감지 휴면)", intervalSec: 4.0, tasks: [] },
    cliStatus: { runningCount: 0, running: [] },
    cliNoticeByReq: new Map(),
    history: [],
    logs: [],
    filterMode: "laptop_pending",
    engineFilter: "all", // all | agy | claude
    searchQuery: "",
    listLimit: LIST_PAGE_SIZE,
    selectedReqPath: null,
    lastRenderedReqPath: null,
    workDirOverrides: new Map(),
    toolOverrides: new Map(),
    selectedTool: "agy",
    selectedHistoryIdx: 0,
    watchTimer: null,
    searchDebounceTimer: null,
    pendingConfirmCb: null,
    pendingAltConfirmCb: null,
    isRefreshing: false,
    silentNextRefresh: true,
    manualNextPoll: false,
    lastQueueSig: "",
    lastLogSig: "",
    lastHistorySig: "",
    lastError: "",
    appVersion: "2.8.0",
    updateStatus: null,
    updateBannerDismissed: false,
    updateInstallState: null,
    lastUpdateToastShown: false,
    startupUpdateChecked: false,
    envCheck: null,
    onboardingStep: 0,
    onboardingAutoOpened: false,
    capturingShortcutTarget: null, // null | "gui" | "cli"
    draftGuiStartShortcut: Shortcuts ? Shortcuts.DEFAULT_GUI_START_SHORTCUT : "Ctrl+G",
    draftCliStartShortcut: Shortcuts ? Shortcuts.DEFAULT_CLI_START_SHORTCUT : "Ctrl+C",
    pendingShortcutMode: null, // null | "gui" | "cli"
    pendingShortcutTimer: null,
    pendingShortcutReqPath: null,
  };

  const $ = (id) => document.getElementById(id);

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(message, isError = false) {
    const box = $("toastContainer");
    if (!box) return;
    while (box.children.length >= 4) {
      box.firstElementChild.remove();
    }
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = message;
    box.appendChild(el);
    const durationMs = isError ? 6000 : 3000;
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.22s ease";
      setTimeout(() => el.remove(), 240);
    }, durationMs);
  }

  async function runSafeAction(label, fn) {
    const a = api();
    if (!a) {
      showToast(`${label} 실패: 앱 백엔드에 연결되지 않았습니다.`, true);
      return null;
    }
    try {
      return await fn(a);
    } catch (err) {
      const msg = err && err.message ? err.message : String(err || "알 수 없는 오류");
      showToast(`${label} 실패: ${msg}`, true);
      return null;
    }
  }

  function iconSvg(name, cls = "ico sm") {
    switch (name) {
      case "play":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4" fill="currentColor" stroke="none"/></svg>`;
      case "check":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`;
      case "alert":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9L1.8 18.4A2 2 0 0 0 3.5 21h17a2 2 0 0 0 1.7-2.6L13.7 3.9a2 2 0 0 0-3.4 0z"/><line x1="12" y1="9" x2="12" y2="13"/><circle cx="12" cy="17" r="0.8" fill="currentColor" stroke="none"/></svg>`;
      case "x":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
      case "pause":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>`;
      case "eye":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12z"/><circle cx="12" cy="12" r="2.8"/></svg>`;
      case "inbox":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.4 5.1L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.4-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.8 1.1z"/></svg>`;
      case "search":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/></svg>`;
      case "history":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></svg>`;
      case "terminal":
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>`;
      case "dot":
      default:
        return `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="5" fill="currentColor" stroke="none"/></svg>`;
    }
  }

  function statusMeta(status) {
    switch (status) {
      case "진행중":
      case "처리중":
        return { label: `${iconSvg("dot")}<span>처리중</span>`, text: "처리중", cls: "running" };
      case "완료":
        return { label: `${iconSvg("check")}<span>완료</span>`, text: "완료", cls: "done" };
      case "확인필요":
        return { label: `${iconSvg("alert")}<span>확인필요</span>`, text: "확인필요", cls: "check" };
      case "실패":
        return { label: `${iconSvg("x")}<span>실패</span>`, text: "실패", cls: "fail" };
      case "보류":
        return { label: `${iconSvg("pause")}<span>보류</span>`, text: "보류", cls: "check" };
      default:
        return { label: `${iconSvg("dot")}<span>${escapeHtml(status || "대기")}</span>`, text: status || "대기", cls: "wait" };
    }
  }

  function flashCopied(btn, doneText = "복사됨") {
    if (!btn) return;
    const labelEl = btn.querySelector(".btn-label") || btn;
    const prevText = labelEl.textContent;
    btn.classList.add("copied");
    labelEl.textContent = doneText;
    clearTimeout(btn._copyTimer);
    btn._copyTimer = setTimeout(() => {
      btn.classList.remove("copied");
      labelEl.textContent = prevText;
    }, 1500);
  }

  function engineSvg(id) {
    if (id === "agy") {
      return `<svg viewBox="0 0 24 24" width="18" height="18" fill="none">
        <path d="M12 4L5.5 19M12 4L18.5 19M8.3 14.2H15.7" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
        <circle cx="12" cy="4" r="1.7" fill="currentColor"/>
      </svg>`;
    }
    if (id === "claude") {
      return `<svg viewBox="0 0 24 24" width="18" height="18" fill="none">
        <path d="M12 3.5V20.5M3.5 12H20.5M6.2 6.2L17.8 17.8M17.8 6.2L6.2 17.8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
      </svg>`;
    }
    return `<svg viewBox="0 0 24 24" width="18" height="18" fill="none">
      <circle cx="12" cy="12" r="7.5" stroke="currentColor" stroke-width="2"/>
      <path d="M9.5 12.2L11.3 14L15 9.8" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`;
  }

  function setLoadingUI(loading) {
    state.isRefreshing = loading;
    const btn = $("refreshBtn");
    if (btn) btn.classList.toggle("loading", loading);
    if (loading) {
      $("syncStamp").textContent = "스캔 중...";
    }
  }

  // ---------- 렌더링 (차분·부분 갱신 + 이벤트 위임) ----------

  function renderHeader() {
    const qname = state.config.queueName || "laptop";
    $("queuePill").textContent = `${qname} 큐`;
    $("historyCountBadge").textContent = String(state.history.length);

    const ws = state.watcherStatus;
    const cliCnt = (state.cliStatus && state.cliStatus.runningCount) || 0;
    const pill = $("watcherPill");
    const isActive = ws.mode === "watching" || cliCnt > 0;
    const wantCls = "watcher-pill " + (isActive ? "watching" : "idle");
    if (pill.className !== wantCls) pill.className = wantCls;
    let label = ws.label || "대기 중 (감지 휴면)";
    if (cliCnt > 0) {
      label = `CLI 실행 중 ${cliCnt}건 · ${ws.activeCount > 0 ? ws.elapsedText : "감지 중"}`;
    }
    if ($("watcherPillText").textContent !== label) {
      $("watcherPillText").textContent = label;
    }
  }

  function renderQueueCards(force = false) {
    const ws = state.watcherStatus;
    const sig = JSON.stringify({
      eng: state.engineFilter,
      cards: state.queueCards.map((c) => [c.id, c.state, c.headline, c.subline, c.todayDone, c.todayCheck, c.todayFail, c.pendingCount]),
      wCnt: ws.activeCount,
      wFirst: ws.tasks && ws.tasks[0] ? ws.tasks[0].summary : "",
      wInt: ws.intervalSec,
    });

    // 구조·내용이 같으면 DOM 전체 재생성 대신 경과 시간 텍스트만 in-place 갱신
    if (!force && sig === state.lastQueueSig) {
      const badge = $("watcherCardBadge");
      if (badge) {
        const wBadgeTxt = ws.activeCount > 0 ? `감지 중 ${ws.activeCount}건 · ${ws.elapsedText}` : "휴면 · CPU 0%";
        if (badge.textContent !== wBadgeTxt) badge.textContent = wBadgeTxt;
      }
      state.queueCards.forEach((c) => {
        const el = document.querySelector(`[data-card-state="${c.id}"]`);
        if (el && el.textContent !== c.stateLabel) el.textContent = c.stateLabel;
      });
      return;
    }
    state.lastQueueSig = sig;

    const grid = $("queueGrid");
    const cardsHtml = state.queueCards.map((c) => {
      const st = statusMeta(c.state);
      const isActiveFilter = state.engineFilter === c.id;
      return `
        <article class="glass-surface queue-card ${c.accent} ${isActiveFilter ? "active-filter" : ""}" data-card-engine="${c.id}">
          <div class="qc-top">
            <div class="qc-brand">
              <div class="qc-icon ${c.accent}">${engineSvg(c.id)}</div>
              <div>
                <div class="qc-title">${escapeHtml(c.title)}</div>
                <div class="qc-sub">${escapeHtml(c.subtitle)}</div>
              </div>
            </div>
            <span class="status-pill ${st.cls}" data-card-state="${c.id}">${escapeHtml(c.stateLabel)}</span>
          </div>
          <div class="qc-headline" title="${escapeHtml(c.headline)}">${escapeHtml(c.headline)}</div>
          <div class="qc-subline" title="${escapeHtml(c.subline)}">${escapeHtml(c.subline)}</div>
          <div class="qc-bottom">
            <span class="qc-stats">오늘 완료 ${c.todayDone} · 확인 ${c.todayCheck} · 실패 ${c.todayFail}</span>
            <button class="glass-btn xs" data-quick-launch="${c.id}">${iconSvg("play")}<span>앱 열기</span></button>
          </div>
        </article>
      `;
    });

    const wBadgeCls = ws.activeCount > 0 ? "running" : "done";
    const wBadgeTxt = ws.activeCount > 0 ? `감지 중 ${ws.activeCount}건 · ${ws.elapsedText}` : "휴면 · CPU 0%";
    const wHeadline =
      ws.activeCount > 0 && ws.tasks && ws.tasks[0]
        ? `추적 중: ${ws.tasks[0].summary}`
        : "앱 열림 중 자동 완료 감지 대기";
    const wSubline =
      ws.activeCount > 0
        ? `${ws.intervalSec}초 주기로 상태·결과·알림 변경 감지 중`
        : "작업을 시작하면 완료 시 알림·시간·볼트 기록이 자동 업로드됩니다";

    cardsHtml.push(`
      <article class="glass-surface queue-card green" id="watcherCard">
        <div class="qc-top">
          <div class="qc-brand">
            <div class="qc-icon green">${engineSvg("watcher")}</div>
            <div>
              <div class="qc-title">자동 완료 감지기</div>
              <div class="qc-sub">창 닫으면 완전 종료</div>
            </div>
          </div>
          <span class="status-pill ${wBadgeCls}" id="watcherCardBadge">${escapeHtml(wBadgeTxt)}</span>
        </div>
        <div class="qc-headline" title="${escapeHtml(wHeadline)}">${escapeHtml(wHeadline)}</div>
        <div class="qc-subline" title="${escapeHtml(wSubline)}">${escapeHtml(wSubline)}</div>
        <div class="qc-bottom">
          <span class="qc-stats">백그라운드 서비스 없음 · 배터리 안전</span>
          <button class="glass-btn xs" id="pollNowBtn" data-poll-now="1">지금 점검</button>
        </div>
      </article>
    `);

    grid.innerHTML = cardsHtml.join("");
  }

  function filteredRequests() {
    const q = state.searchQuery.trim().toLowerCase();
    return state.requests.filter((r) => {
      if (state.engineFilter !== "all" && r.recommendedTool !== state.engineFilter) {
        return false;
      }
      if (!q) return true;
      const hay = `${r.name} ${r.summary} ${r.fromAgent} ${r.toAgent} ${r.status} ${r.queueTag}`.toLowerCase();
      return hay.includes(q);
    });
  }

  function renderErrorBanner() {
    const banner = $("errorBanner");
    if (!banner) return;
    if (!state.lastError) {
      banner.hidden = true;
      return;
    }
    banner.hidden = false;
    $("errorBannerMsg").textContent = state.lastError;
  }

  function renderRequestList() {
    const list = $("requestList");
    const items = filteredRequests();

    if (state.lastError && state.requests.length === 0) {
      list.innerHTML = `
        <div class="state-card error">
          <div class="state-card-ico">${iconSvg("alert", "ico lg")}</div>
          <div class="state-card-title">요청함 폴더를 읽을 수 없습니다</div>
          <div class="state-card-desc">Google Drive 동기화 앱이 실행 중인지 확인하거나, 설정에서 요청함 폴더 경로를 다시 지정하세요.</div>
          <div class="state-card-path">${escapeHtml(state.config.inbox || "(경로 미지정)")}</div>
          <div class="state-card-actions">
            <button class="glass-btn sm" data-empty-action="settings">경로 설정 열기</button>
            <button class="glass-btn sm primary-soft" data-empty-action="retry">다시 연결 시도</button>
          </div>
        </div>
      `;
    } else if (items.length === 0) {
      const hasQueryOrEngine = Boolean(state.searchQuery.trim()) || state.engineFilter !== "all";
      if (hasQueryOrEngine) {
        list.innerHTML = `
          <div class="state-card">
            <div class="state-card-ico">${iconSvg("search", "ico lg")}</div>
            <div class="state-card-title">조건에 맞는 요청이 없습니다</div>
            <div class="state-card-desc">검색어나 엔진 필터를 초기화하면 전체 목록을 다시 볼 수 있습니다.</div>
            <div class="state-card-actions">
              <button class="glass-btn sm primary-soft" data-empty-action="reset-filters">필터 초기화</button>
            </div>
          </div>
        `;
      } else {
        const isLaptopOnly = state.filterMode === "laptop_pending" || state.filterMode === "laptop_all";
        list.innerHTML = `
          <div class="state-card">
            <div class="state-card-ico">${iconSvg("inbox", "ico lg")}</div>
            <div class="state-card-title">${isLaptopOnly ? "대기 중인 노트북 작업이 없습니다" : "표시할 요청이 없습니다"}</div>
            <div class="state-card-desc">${
              isLaptopOnly
                ? "노트북 전용 요청(to: laptop / agy-laptop / claude-laptop / 큐: laptop)이 도착하면 여기에 표시됩니다."
                : "요청함 필터를 변경하거나 새로고침해 최신 상태를 확인하세요."
            }</div>
            <div class="state-card-actions">
              ${isLaptopOnly ? `<button class="glass-btn sm" data-empty-action="show-all-pending">전체 대기·진행 보기</button>` : ""}
              <button class="glass-btn sm primary-soft" data-empty-action="retry">새로고침</button>
            </div>
          </div>
        `;
      }
    } else {
      const visible = items.slice(0, state.listLimit);
      let html = visible
        .map((r) => {
          const st = statusMeta(r.status);
          const selected = r.path === state.selectedReqPath;
          const shortTime = r.created && r.created.length >= 11 ? r.created.slice(-11) : r.created || "";
          const targetLabel = r.queueTag ? `${r.toAgent || "-"}(${r.queueTag})` : r.toAgent || "-";
          let cliBadge = "";
          if (r.cliRun && r.cliRun.state === "running") {
            cliBadge = `<span class="cli-tag running">${iconSvg("terminal")} CLI 실행 중</span>`;
          } else if (r.cliRun && r.cliRun.state === "exited" && r.cliRun.exitCode !== null && r.cliRun.exitCode !== undefined) {
            const ok = Number(r.cliRun.exitCode) === 0;
            cliBadge = `<span class="cli-tag ${ok ? "ok" : "fail"}">${iconSvg("terminal")} CLI 종료(${escapeHtml(r.cliRun.exitCode)})</span>`;
          } else if (r.cliRun && r.cliRun.state === "stopped") {
            cliBadge = `<span class="cli-tag stopped">${iconSvg("terminal")} CLI 중지됨</span>`;
          }
          return `
            <div class="req-card ${selected ? "selected" : ""}" data-req-path="${escapeHtml(r.path)}" role="option" tabindex="0" aria-selected="${selected}">
              <div class="req-card-top">
                <div class="req-card-badges">
                  <span class="status-pill ${st.cls}">${st.label}</span>
                  <span class="target-tag ${r.recommendedTool}">${escapeHtml(targetLabel)}</span>
                  ${cliBadge}
                  ${r.isTracking ? `<span class="watch-tag">${iconSvg("eye")} 자동감지</span>` : ""}
                </div>
                <span class="req-time">${escapeHtml(shortTime)}</span>
              </div>
              <div class="req-summary">${escapeHtml(r.summary)}</div>
              <div class="req-meta-line">${escapeHtml(r.name)} · 보낸이 ${escapeHtml(r.fromAgent || "-")}</div>
            </div>
          `;
        })
        .join("");

      if (items.length > visible.length) {
        const remain = items.length - visible.length;
        html += `<button class="load-more-btn" data-load-more="1">나머지 ${remain}건 더 보기</button>`;
      }
      list.innerHTML = html;
    }

    const pendingCnt = items.filter((r) => r.status === "대기").length;
    const runningCnt = items.filter((r) => r.status === "처리중").length;
    const cliRunningCnt = (state.cliStatus && state.cliStatus.runningCount) || 0;
    $("listFooter").textContent =
      `표시 ${items.length}건 · 대기 ${pendingCnt} · 처리중 ${runningCnt} · 자동감지 ${state.watcherStatus.activeCount}건` +
      (cliRunningCnt > 0 ? ` · CLI 실행 ${cliRunningCnt}건` : "");

    const stillExists = items.find((r) => r.path === state.selectedReqPath);
    if (stillExists) {
      renderRequestDetail(stillExists);
    } else if (items.length > 0) {
      selectRequest(items[0].path);
    } else {
      state.selectedReqPath = null;
      renderRequestDetail(null);
    }
  }

  function selectRequest(path) {
    const prevPath = state.selectedReqPath;
    if (prevPath !== path && state.pendingShortcutMode) {
      clearPendingShortcut("selection_change");
    }
    state.selectedReqPath = path;
    const req = state.reqMap.get(path) || null;

    // O(1) 선택 상태 토글 (전체 리스트 순회 제거)
    if (prevPath && prevPath !== path) {
      const prevEl = document.querySelector(`#requestList .req-card.selected`);
      if (prevEl) {
        prevEl.classList.remove("selected");
        prevEl.setAttribute("aria-selected", "false");
      }
    }
    const cards = $("requestList").children;
    for (let i = 0; i < cards.length; i++) {
      const el = cards[i];
      if (el.getAttribute && el.getAttribute("data-req-path") === path) {
        el.classList.add("selected");
        el.setAttribute("aria-selected", "true");
        break;
      }
    }
    renderRequestDetail(req);
  }

  async function ensureRequestBody(req) {
    if (!req) return;
    if (req.body) {
      state.bodyCache.set(req.path, req.body);
      return;
    }
    if (state.bodyCache.has(req.path)) {
      $("detailBody").textContent = state.bodyCache.get(req.path) || "(본문 없음)";
      return;
    }
    const a = api();
    if (!a || !a.get_request_detail) return;
    $("detailBody").textContent = "본문을 불러오는 중...";
    try {
      const res = await a.get_request_detail(req.path);
      if (res && res.ok && res.request) {
        const body = res.request.body || "(본문 없음)";
        state.bodyCache.set(req.path, body);
        if (state.selectedReqPath === req.path) {
          $("detailBody").textContent = body;
        }
      }
    } catch (_err) {
      if (state.selectedReqPath === req.path) {
        $("detailBody").textContent = "(본문을 불러오지 못했습니다)";
      }
    }
  }

  function renderCliNotice(mode, text, showGuiFallback = false) {
    const bar = $("cliNoticeBar");
    if (!bar) return;
    if (!mode || !text) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    bar.className = `cli-notice-bar ${mode}`;
    $("cliNoticeIcon").innerHTML = iconSvg(mode === "running" ? "terminal" : "alert");
    $("cliNoticeText").textContent = text;
    $("cliFallbackGuiBtn").hidden = !showGuiFallback;
  }

  function getGuiStartShortcut() {
    const raw = state.config && state.config.guiStartShortcut;
    return raw || (Shortcuts ? Shortcuts.DEFAULT_GUI_START_SHORTCUT : "Ctrl+G");
  }

  function getCliStartShortcut() {
    const raw = state.config && state.config.cliStartShortcut;
    return raw || (Shortcuts ? Shortcuts.DEFAULT_CLI_START_SHORTCUT : "Ctrl+C");
  }

  function formatSeqLabel(prefix) {
    return Shortcuts ? Shortcuts.formatSequentialShortcut(prefix) : `${prefix} → Enter`;
  }

  function clearPendingShortcut() {
    if (state.pendingShortcutTimer) {
      clearTimeout(state.pendingShortcutTimer);
      state.pendingShortcutTimer = null;
    }
    state.pendingShortcutMode = null;
    state.pendingShortcutReqPath = null;
    const bar = $("shortcutPendingBar");
    if (bar) {
      bar.hidden = true;
      bar.classList.remove("mode-gui", "mode-cli");
    }
    if ($("startTaskBtn")) $("startTaskBtn").classList.remove("shortcut-armed");
    if ($("startCliBtn")) $("startCliBtn").classList.remove("shortcut-armed");
  }

  function armPendingShortcut(mode) {
    const targetMode = mode === "cli" ? "cli" : "gui";
    const req = getSelectedRequest();
    const eligibility = Shortcuts
      ? Shortcuts.getRequestStartState(req, targetMode)
      : { canStart: Boolean(req), reason: "시작할 요청을 먼저 선택하세요." };
    if (!eligibility.canStart) {
      clearPendingShortcut();
      showToast(eligibility.reason, true);
      return false;
    }

    clearPendingShortcut();
    state.pendingShortcutMode = targetMode;
    state.pendingShortcutReqPath = req.path;

    const bar = $("shortcutPendingBar");
    if (bar) {
      bar.hidden = false;
      bar.classList.toggle("mode-gui", targetMode === "gui");
      bar.classList.toggle("mode-cli", targetMode === "cli");
    }
    const modeLabel = targetMode === "cli" ? "CLI 실행 대기" : "GUI 실행 대기";
    if ($("shortcutPendingMode")) {
      $("shortcutPendingMode").textContent = modeLabel;
    }
    if ($("shortcutPendingText")) {
      const timeoutSec = Math.round(((Shortcuts && Shortcuts.PENDING_TIMEOUT_MS) || 3000) / 1000);
      $("shortcutPendingText").textContent = `${req.name} · Enter로 확정 · Esc로 취소 (${timeoutSec}초 후 자동 해제)`;
    }
    if (targetMode === "gui" && $("startTaskBtn")) {
      $("startTaskBtn").classList.add("shortcut-armed");
    }
    if (targetMode === "cli" && $("startCliBtn")) {
      $("startCliBtn").classList.add("shortcut-armed");
    }

    const timeoutMs = (Shortcuts && Shortcuts.PENDING_TIMEOUT_MS) || 3000;
    state.pendingShortcutTimer = setTimeout(() => {
      clearPendingShortcut();
    }, timeoutMs);
    return true;
  }

  function updateStartShortcutUI(req) {
    const guiShortcut = getGuiStartShortcut();
    const cliShortcut = getCliStartShortcut();
    const guiSeq = formatSeqLabel(guiShortcut);
    const cliSeq = formatSeqLabel(cliShortcut);
    const guiState = Shortcuts ? Shortcuts.getRequestStartState(req, "gui") : { canStart: Boolean(req), reason: "" };
    const cliState = Shortcuts ? Shortcuts.getRequestStartState(req, "cli") : { canStart: Boolean(req), reason: "" };

    const guiBtn = $("startTaskBtn");
    const cliBtn = $("startCliBtn");
    const guiKbd = $("startGuiKbd");
    const cliKbd = $("startCliKbd");

    if (guiKbd) {
      guiKbd.textContent = guiSeq;
      guiKbd.hidden = false;
    }
    if (cliKbd) {
      cliKbd.textContent = cliSeq;
      cliKbd.hidden = false;
    }
    if (guiBtn) {
      guiBtn.disabled = !guiState.canStart;
      guiBtn.title = !guiState.canStart
        ? guiState.reason
        : `프롬프트 복사 + 네이티브 앱 열기 (${guiSeq})`;
    }
    if (cliBtn) {
      cliBtn.disabled = !cliState.canStart;
      cliBtn.title = !cliState.canStart
        ? cliState.reason
        : `수신자(to:)에 맞는 CLI를 cmd 창 없이 백그라운드로 실행 (${cliSeq})`;
    }
    if ($("onbGuiShortcutKbd")) {
      $("onbGuiShortcutKbd").textContent = guiSeq;
    }
    if ($("onbCliShortcutKbd")) {
      $("onbCliShortcutKbd").textContent = cliSeq;
    }
  }

  function renderRequestDetail(req) {
    if (!req) {
      state.lastRenderedReqPath = null;
      $("detailTitle").textContent = "표시할 요청이 없습니다";
      $("detailMetaPills").innerHTML = "";
      $("detailBody").textContent =
        "노트북 전용 요청(to: laptop / agy-laptop / claude-laptop / 큐: laptop)이 도착하면 '새로고침'을 눌러 가져오세요.";
      $("openReqFileBtn").disabled = true;
      $("untrackBtn").disabled = true;
      $("startCliBtnLabel").textContent = "CLI로 시작";
      $("stopCliBtn").hidden = true;
      if ($("resumeCliBtn")) $("resumeCliBtn").hidden = true;
      renderCliNotice("", "");
      updateStartShortcutUI(null);
      return;
    }

    $("detailTitle").textContent = req.name;
    $("openReqFileBtn").disabled = false;
    $("untrackBtn").disabled = !req.isTracking;

    const cliTarget = req.cliTarget || { supported: false, cliId: "", label: "CLI 미지원", reason: "" };
    const cliRun = req.cliRun || null;
    const isCliRunning = Boolean(cliRun && cliRun.state === "running");

    const pills = [
      `<span class="status-pill ${statusMeta(req.status).cls}">${statusMeta(req.status).label}</span>`,
      `<span class="meta-pill">보낸이: ${escapeHtml(req.fromAgent || "-")}</span>`,
      `<span class="meta-pill">대상: ${escapeHtml(req.toAgent || "-")}${req.queueTag ? ` (${escapeHtml(req.queueTag)})` : ""}</span>`,
      `<span class="meta-pill">우선순위: ${escapeHtml(req.priority || "보통")}</span>`,
    ];
    if (req.owner) pills.push(`<span class="meta-pill">담당: ${escapeHtml(req.owner)}</span>`);
    if (req.startedAt || req.completedAt) {
      pills.push(
        `<span class="meta-pill">시간: ${escapeHtml(req.startedAt || "-")} ~ ${escapeHtml(req.completedAt || "-")} (${escapeHtml(req.durationMin || "-")}분)</span>`
      );
    }
    if (isCliRunning) {
      pills.push(
        `<span class="meta-pill cli-running">${iconSvg("terminal")} CLI 실행 중 · ${escapeHtml(cliRun.cliLabel)} (PID ${escapeHtml(cliRun.pid)})</span>`
      );
      pills.push(
        `<span class="meta-pill warn">${iconSvg("alert")} 실행 중 · 동시 이어받기 충돌 주의</span>`
      );
    } else if (cliRun && cliRun.state === "exited" && cliRun.exitCode !== null && cliRun.exitCode !== undefined) {
      const ok = Number(cliRun.exitCode) === 0;
      pills.push(
        `<span class="meta-pill ${ok ? "cli-ok" : "cli-fail"}">${iconSvg("terminal")} CLI 종료 코드: ${escapeHtml(cliRun.exitCode)} (${escapeHtml(cliRun.cliLabel)})</span>`
      );
    } else if (cliRun && cliRun.state === "stopped") {
      pills.push(`<span class="meta-pill warn">${iconSvg("terminal")} CLI 중지됨 (${escapeHtml(cliRun.cliLabel)})</span>`);
    } else if (cliTarget.supported) {
      pills.push(`<span class="meta-pill">${iconSvg("terminal")} CLI: ${escapeHtml(cliTarget.label)}</span>`);
    }
    if (cliRun && cliRun.sessionId) {
      pills.push(`<span class="meta-pill">세션: ${escapeHtml(cliRun.sessionId.slice(0, 8))}</span>`);
    }
    if (req.isTracking) pills.push(`<span class="meta-pill watch">${iconSvg("eye")} 완료 자동 감지 중</span>`);
    if (req.isDesktopQueue) pills.push(`<span class="meta-pill warn">${iconSvg("alert")} 데스크탑 큐 대상</span>`);

    $("detailMetaPills").innerHTML = pills.join("");
    if (req.body) {
      $("detailBody").textContent = req.body;
    } else if (state.bodyCache.has(req.path)) {
      $("detailBody").textContent = state.bodyCache.get(req.path);
    } else {
      ensureRequestBody(req);
    }

    // CLI 시작 / 중지 / 세션 이어받기 버튼 및 인라인 안내 바 상태 갱신
    const resumeBtn = $("resumeCliBtn");
    const resumeLbl = $("resumeCliBtnLabel");
    const canResumeCli = Boolean(req.canResumeCli || (cliRun && cliRun.canResume));
    if (resumeBtn) {
      resumeBtn.hidden = !canResumeCli;
      resumeBtn.disabled = !canResumeCli;
      resumeBtn.classList.toggle("conflict-warn", isCliRunning);
      if (resumeLbl) {
        resumeLbl.textContent = isCliRunning ? "세션 이어받기 (충돌 주의)" : "세션 이어받기";
      }
      if (canResumeCli) {
        const sidHint = cliRun && cliRun.sessionId ? ` · 세션 ${cliRun.sessionId.slice(0, 8)}` : "";
        resumeBtn.title = isCliRunning
          ? `⚠ 실행 중 · 동시 이어받기 충돌 주의 (클릭 시 중지 후 이어받기 또는 확인 후 실행${sidHint})`
          : `새 터미널에서 이 CLI 세션을 이어받아 대화를 계속합니다${sidHint}`;
      }
    }

    if (isCliRunning) {
      $("startCliBtnLabel").textContent = `CLI 실행 중 (${cliRun.cliId})`;
      $("stopCliBtn").hidden = false;
      $("stopCliBtn").disabled = false;
      const latestSnippet = cliRun.lastLine ? ` · 최근 출력: ${cliRun.lastLine}` : "";
      renderCliNotice(
        "running",
        `${cliRun.cliLabel}가 백그라운드에서 실행 중입니다 (PID ${cliRun.pid}) · ⚠ 동시 이어받기 충돌 주의${latestSnippet}`,
        false
      );
    } else {
      $("startCliBtnLabel").textContent = cliTarget.supported
        ? `CLI로 시작 (${cliTarget.cliId})`
        : "CLI로 시작";
      $("stopCliBtn").hidden = true;

      const customNotice = state.cliNoticeByReq.get(req.path);
      if (customNotice) {
        renderCliNotice("error", customNotice, true);
      } else if (cliRun && cliRun.state === "exited" && Number(cliRun.exitCode) !== 0 && cliRun.errorMessage) {
        renderCliNotice("error", cliRun.errorMessage, true);
      } else if (!cliTarget.supported && cliTarget.reason) {
        renderCliNotice("warn", cliTarget.reason, true);
      } else {
        renderCliNotice("", "");
      }
    }

    updateStartShortcutUI(req);

    const isSameReq = state.lastRenderedReqPath === req.path;
    state.lastRenderedReqPath = req.path;

    if (state.toolOverrides.has(req.path)) {
      setSelectedTool(state.toolOverrides.get(req.path));
    } else if (!isSameReq) {
      setSelectedTool(req.recommendedTool || "agy");
    }

    const defaultWorkDir =
      req.workFolder || state.config.workDir || state.config.vault || state.config.inbox || "";
    if (state.workDirOverrides.has(req.path)) {
      $("workDirInput").value = state.workDirOverrides.get(req.path);
    } else if (!isSameReq || !$("workDirInput").value.trim()) {
      $("workDirInput").value = defaultWorkDir;
    }
  }

  function renderLogs() {
    const livePill = $("logLivePill");
    if (livePill) {
      const cliCnt = (state.cliStatus && state.cliStatus.runningCount) || 0;
      livePill.hidden = cliCnt <= 0;
      if (cliCnt > 0) {
        livePill.textContent = `CLI 백그라운드 실행 중 · ${cliCnt}건`;
      }
    }

    const sig = state.logs.length ? `${state.logs.length}:${state.logs[state.logs.length - 1]}` : "0";
    if (sig === state.lastLogSig) return;
    state.lastLogSig = sig;

    const box = $("logBox");
    if (!state.logs.length) {
      box.innerHTML = `<div class="log-line" style="opacity:0.6">활동 로그 및 백그라운드 CLI 출력이 여기에 실시간으로 기록됩니다.</div>`;
      return;
    }
    box.innerHTML = state.logs
      .map((ln) => {
        const isCliOut = ln.includes("[CLI:");
        return `<div class="log-line${isCliOut ? " cli-out" : ""}">${escapeHtml(ln)}</div>`;
      })
      .join("");
    box.scrollTop = box.scrollHeight;
  }

  function renderHistory(force = false) {
    const items = state.history;
    const sig = `${items.length}:${items[0] ? items[0].run_id : ""}`;
    if (!force && sig === state.lastHistorySig) {
      return;
    }
    state.lastHistorySig = sig;

    const total = items.length;
    const doneCnt = items.filter((h) => h.status === "완료").length;
    const avgMin = total
      ? Math.round(items.reduce((acc, h) => acc + (Number(h.duration_min) || 0), 0) / total)
      : 0;
    const agyCnt = items.filter((h) => h.tool === "agy").length;
    const claudeCnt = items.filter((h) => h.tool === "claude").length;

    $("historyKpiStrip").innerHTML = `
      <div class="glass-surface kpi-card"><span class="kpi-label">누적 완료</span><span class="kpi-value">${doneCnt}건</span></div>
      <div class="glass-surface kpi-card"><span class="kpi-label">평균 소요 시간</span><span class="kpi-value">${avgMin}분</span></div>
      <div class="glass-surface kpi-card"><span class="kpi-label">Antigravity (agy)</span><span class="kpi-value">${agyCnt}건</span></div>
      <div class="glass-surface kpi-card"><span class="kpi-label">Claude</span><span class="kpi-value">${claudeCnt}건</span></div>
    `;

    const list = $("historyList");
    if (!items.length) {
      list.innerHTML = `
        <div class="state-card">
          <div class="state-card-ico">${iconSvg("history", "ico lg")}</div>
          <div class="state-card-title">자동 업로드된 완료 이력이 없습니다</div>
          <div class="state-card-desc">요청을 시작해 네이티브 앱에서 마치면 소요 시간과 알림·볼트 기록 위치가 이곳에 자동 누적됩니다.</div>
        </div>
      `;
      renderHistoryDetail(null);
      return;
    }

    if (state.selectedHistoryIdx >= items.length) state.selectedHistoryIdx = 0;

    list.innerHTML = items
      .map((h, idx) => {
        const st = statusMeta(h.status);
        const sel = idx === state.selectedHistoryIdx;
        return `
          <div class="req-card ${sel ? "selected" : ""}" data-hist-idx="${idx}">
            <div class="req-card-top">
              <div class="req-card-badges">
                <span class="status-pill ${st.cls}">${st.label}</span>
                <span class="target-tag ${h.tool}">${escapeHtml(h.tool)}(${escapeHtml(h.queue_name)})</span>
                <span class="meta-pill">${escapeHtml(h.duration_min)}분</span>
              </div>
              <span class="req-time">${escapeHtml(h.completed_at)}</span>
            </div>
            <div class="req-summary">${escapeHtml(h.summary)}</div>
            <div class="req-meta-line">${escapeHtml(h.detect_source)}</div>
          </div>
        `;
      })
      .join("");

    renderHistoryDetail(items[state.selectedHistoryIdx] || items[0]);
  }

  function selectHistoryItem(idx) {
    state.selectedHistoryIdx = idx;
    const prev = document.querySelector("#historyList .req-card.selected");
    if (prev) prev.classList.remove("selected");
    const next = document.querySelector(`#historyList [data-hist-idx="${idx}"]`);
    if (next) next.classList.add("selected");
    renderHistoryDetail(state.history[idx] || null);
  }

  function renderHistoryDetail(entry) {
    if (!entry) {
      $("histDetailTitle").textContent = "이력 항목을 선택하세요";
      $("histDetailMeta").innerHTML = "";
      $("histDetailBody").textContent =
        "자동 감지로 업로드된 작업의 소요 시간, 감지 경로, 알림 파일, 볼트 기록 위치가 여기에 표시됩니다.";
      $("histOpenReqBtn").disabled = true;
      $("histOpenAlertBtn").disabled = true;
      if ($("histResumeCliBtn")) $("histResumeCliBtn").hidden = true;
      return;
    }
    $("histDetailTitle").textContent = entry.request_name;
    $("histDetailMeta").innerHTML = [
      `<span class="status-pill ${statusMeta(entry.status).cls}">${statusMeta(entry.status).label}</span>`,
      `<span class="meta-pill">${escapeHtml(entry.tool)} (${escapeHtml(entry.queue_name)})</span>`,
      `<span class="meta-pill">${escapeHtml(entry.started_at)} ~ ${escapeHtml(entry.completed_at)} (${escapeHtml(entry.duration_min)}분)</span>`,
      entry.session_id ? `<span class="meta-pill">세션: ${escapeHtml(entry.session_id.slice(0, 8))}</span>` : "",
    ].join("");
    $("histDetailBody").textContent = [
      `요청 파일: ${entry.request_path}`,
      `작업 폴더: ${entry.work_dir}`,
      `감지 경로: ${entry.detect_source}`,
      entry.session_id ? `CLI 세션 ID: ${entry.session_id}` : "",
      `알림 파일: ${entry.alert_file || "(없음)"}`,
      `볼트 기록: ${entry.work_log_file || "(없음)"}`,
      "",
      "[결과 요약]",
      entry.result_summary || "(요약 없음)",
    ]
      .filter((line, idx) => idx !== 3 || Boolean(line))
      .join("\n");
    $("histOpenReqBtn").disabled = !entry.request_path;
    $("histOpenAlertBtn").disabled = !entry.alert_file;
    const histResumeBtn = $("histResumeCliBtn");
    if (histResumeBtn) {
      const toolNorm = String(entry.tool || "").toLowerCase();
      const canHistResume =
        toolNorm === "agy" ||
        toolNorm === "claude-code" ||
        toolNorm === "codex" ||
        Boolean(entry.session_id);
      histResumeBtn.hidden = !canHistResume;
      histResumeBtn.disabled = !canHistResume;
    }
  }

  function setSelectedTool(tool) {
    state.selectedTool = tool === "claude" ? "claude" : "agy";
    document.querySelectorAll("#toolSwitcher .seg-mini-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-tool") === state.selectedTool);
    });
  }

  function syncEngineChips() {
    document.querySelectorAll("#engineChips .chip").forEach((c) => {
      c.classList.toggle("active", c.getAttribute("data-engine") === state.engineFilter);
    });
  }

  // ---------- 상태 적용 및 비동기 동기화 ----------

  function applyStatePayload(res, silent = true) {
    if (!res) return;
    state.config = res.config || state.config;
    state.appVersion = res.appVersion || state.appVersion;
    if (res.updateStatus) {
      state.updateStatus = res.updateStatus;
      if (res.updateStatus.installState) {
        state.updateInstallState = res.updateStatus.installState;
      }
      if (res.updateStatus.lastUpdateResult && !state.lastUpdateToastShown) {
        state.lastUpdateToastShown = true;
        const lr = res.updateStatus.lastUpdateResult;
        if (lr.status === "success") {
          showToast(`v${lr.toVersion || state.appVersion} 자동 업데이트가 완료되었습니다!`);
        } else if (lr.status === "failed") {
          showToast(`이전 업데이트 실패 (기존 버전 유지됨): ${lr.errorMessage || "교체 오류"}`, true);
        }
        const a = api();
        if (a && a.clear_last_update_result) {
          a.clear_last_update_result().catch(() => {});
        }
      }
    }
    state.envCheck = res.envCheck || state.envCheck;
    state.lastError = res.ok ? "" : (res.error || "요청함을 불러오지 못했습니다.");
    state.requests = res.requests || [];
    state.reqMap = new Map(state.requests.map((r) => [r.path, r]));
    state.queueCards = res.queueCards || [];
    state.watcherStatus = res.watcherStatus || state.watcherStatus;
    state.cliStatus = res.cliStatus || state.cliStatus;
    state.history = res.history || [];
    state.logs = res.logs || [];

    $("syncStamp").textContent = res.ok ? `동기화 ${res.lastSync}` : `연결 오류 (${res.lastSync})`;
    if ($("aboutVersionTag")) $("aboutVersionTag").textContent = `v${state.appVersion}`;
    $("autoAlertToggle").checked = state.config.autoCreateAlert !== false;
    $("autoLogToggle").checked = state.config.autoAppendWorkLog !== false;
    $("openAppToggle").checked = state.config.openAppOnStart !== false;

    renderHeader();
    renderErrorBanner();
    renderUpdateUI();
    renderQueueCards();
    renderRequestList();
    renderLogs();
    renderHistory();
    scheduleWatcherLoop();

    // 앱 시작 시 1회 비동기 업데이트 확인 (같은 날 캐시 재사용 · 설정으로 끄기 가능)
    if (!state.startupUpdateChecked) {
      state.startupUpdateChecked = true;
      setTimeout(() => triggerUpdateCheck(false), 250);
    }

    // 첫 실행 온보딩 자동 표시 (onboardingDone === false인 경우 1회)
    if (!state.onboardingAutoOpened && state.config && state.config.onboardingDone === false) {
      state.onboardingAutoOpened = true;
      openOnboarding(0);
    }

    if (!res.ok && res.error) {
      showToast(res.error, true);
    } else if (!silent) {
      showToast(`요청함 동기화 완료 (${state.requests.length}건)`);
    }
  }

  async function refreshState(silent = false, forceReload = false) {
    const a = api();
    if (!a) return;
    state.silentNextRefresh = silent;
    if (forceReload) state.bodyCache.clear();
    setLoadingUI(true);
    try {
      if (a.start_refresh_async) {
        await a.start_refresh_async(state.filterMode, forceReload);
      } else {
        const res = await a.get_state(state.filterMode);
        setLoadingUI(false);
        applyStatePayload(res, silent);
      }
    } catch (err) {
      setLoadingUI(false);
      showToast(`동기화 오류: ${err}`, true);
    }
  }

  // 백그라운드 단발 스캔 스레드 완료 시 Python이 호출하는 비동기 콜백
  window.__onRefreshDone = async () => {
    const a = api();
    if (!a) return;
    try {
      const res = await a.get_cached_state();
      setLoadingUI(false);
      applyStatePayload(res, state.silentNextRefresh);
    } catch (err) {
      setLoadingUI(false);
      showToast(`상태 반영 오류: ${err}`, true);
    }
  };

  function scheduleWatcherLoop() {
    if (state.watchTimer) {
      clearTimeout(state.watchTimer);
      state.watchTimer = null;
    }
    // 백그라운드 상시 실행 금지: 추적 중인 작업이 있고 창이 보일 때만 타이머 가동
    if (state.watcherStatus.activeCount > 0 && !document.hidden) {
      const ms = Math.max(1500, Math.round((state.watcherStatus.intervalSec || 4.0) * 1000));
      state.watchTimer = setTimeout(() => pollWatcherOnce(false), ms);
    }
  }

  async function pollWatcherOnce(manualTrigger = false) {
    const a = api();
    if (!a) return;
    state.manualNextPoll = manualTrigger;
    try {
      if (a.poll_watcher_async) {
        const ack = await a.poll_watcher_async();
        if (ack && ack.idle) {
          state.watcherStatus = ack.watcherStatus || state.watcherStatus;
          state.logs = ack.logs || state.logs;
          renderHeader();
          renderQueueCards();
          renderLogs();
          if (manualTrigger) showToast("추적 중인 작업이 없습니다 (감지 휴면)");
          scheduleWatcherLoop();
        }
      } else {
        const res = await a.poll_watcher();
        handleWatcherResult(res);
      }
    } catch (err) {
      if (manualTrigger) showToast(`점검 오류: ${err}`, true);
      scheduleWatcherLoop();
    }
  }

  function handleWatcherResult(res) {
    if (!res) {
      scheduleWatcherLoop();
      return;
    }
    state.watcherStatus = res.watcherStatus || state.watcherStatus;
    state.logs = res.logs || state.logs;
    renderHeader();
    renderQueueCards();
    renderLogs();

    if (res.completedCount > 0) {
      state.bodyCache.clear();
      showToast(`자동 완료 감지 · ${res.completedCount}건 결과 업로드 완료`);
      api()
        .get_cached_state()
        .then((snap) => applyStatePayload(snap, true))
        .catch(() => refreshState(true));
    } else {
      if (state.manualNextPoll) {
        showToast(
          state.watcherStatus.activeCount > 0
            ? "점검 완료: 아직 진행 중입니다"
            : "추적 중인 작업이 없습니다 (감지 휴면)"
        );
      }
      state.manualNextPoll = false;
      scheduleWatcherLoop();
    }
  }

  window.__onWatcherDone = async () => {
    const a = api();
    if (!a || !a.get_last_poll_result) return;
    try {
      const res = await a.get_last_poll_result();
      handleWatcherResult(res);
    } catch (_err) {
      scheduleWatcherLoop();
    }
  };

  // CLI 백그라운드 출력 스트리밍 시 Python이 호출하는 경량 비동기 콜백
  window.__onCliOutput = async () => {
    const a = api();
    if (!a || !a.get_logs) return;
    try {
      const res = await a.get_logs();
      if (!res) return;
      state.logs = res.logs || state.logs;
      if (res.cliStatus) {
        state.cliStatus = res.cliStatus;
      }
      renderHeader();
      renderLogs();
      const sel = getSelectedRequest();
      if (sel && state.cliStatus && Array.isArray(state.cliStatus.running)) {
        const activeRun = state.cliStatus.running.find((r) => r.reqPath === sel.path);
        if (activeRun) {
          sel.cliRun = activeRun;
          const latestSnippet = activeRun.lastLine ? ` · 최근 출력: ${activeRun.lastLine}` : "";
          renderCliNotice(
            "running",
            `${activeRun.cliLabel}가 백그라운드에서 실행 중입니다 (PID ${activeRun.pid}) · ⚠ 동시 이어받기 충돌 주의${latestSnippet}`,
            false
          );
        }
      }
    } catch (_err) {
      // ignore
    }
  };

  // CLI 프로세스 종료/상태 변경 시 Python이 호출하는 비동기 콜백
  window.__onCliEvent = async () => {
    const a = api();
    if (!a) return;
    try {
      const snap = await a.get_cached_state();
      applyStatePayload(snap, true);
      if (state.watcherStatus.activeCount > 0) {
        pollWatcherOnce(false);
      }
    } catch (_err) {
      // ignore
    }
  };

  // ---------- GitHub Releases 앱 내 업데이트 확인 UI ----------

  function updateStageLabel(stage) {
    const labels = {
      preparing: "업데이트 준비 중",
      downloading: "새 버전 다운로드 중",
      verifying: "SHA-256 무결성 검증 중",
      extracting: "패키지 압축 해제 중",
      applying: "교체 준비 중 (config.json·data/ 유지)",
      restarting: "새 버전으로 재시작 중",
      error: "업데이트 실패",
    };
    return labels[stage] || "업데이트 진행 중";
  }

  function renderUpdateProgress() {
    const prog = state.updateInstallState;
    const progressBox = $("updateProgressBox");
    const recoveryBox = $("updateRecoveryBox");
    const installBtn = $("updateDownloadBtn");
    const bannerBtn = $("updateBannerDownloadBtn");
    const cancelBtn = $("cancelUpdateModalBtn");
    const closeBtn = $("closeUpdateModalBtn");
    const active = Boolean(prog && prog.active);
    const isErr = Boolean(prog && prog.stage === "error");

    if (progressBox) {
      const showProg = Boolean(prog && prog.stage && prog.stage !== "idle" && !isErr);
      progressBox.hidden = !showProg;
      if (showProg) {
        const pct = Math.max(0, Math.min(100, Number(prog.percent || 0)));
        if ($("updateProgressStage")) $("updateProgressStage").textContent = updateStageLabel(prog.stage);
        if ($("updateProgressPct")) $("updateProgressPct").textContent = `${pct}%`;
        if ($("updateProgressFill")) $("updateProgressFill").style.width = `${pct}%`;
        if ($("updateProgressTrack")) $("updateProgressTrack").setAttribute("aria-valuenow", String(pct));
        if ($("updateProgressMsg")) $("updateProgressMsg").textContent = prog.message || "";
        const shaEl = $("updateProgressSha");
        if (shaEl) {
          if (prog.sha256) {
            shaEl.hidden = false;
            shaEl.textContent = prog.sha256Verified
              ? `SHA-256 검증 통과: ${String(prog.sha256).slice(0, 16)}...`
              : `SHA-256 확인 중: ${String(prog.sha256).slice(0, 16)}...`;
          } else {
            shaEl.hidden = true;
          }
        }
      }
    }

    if (recoveryBox) {
      recoveryBox.hidden = !isErr;
      if (isErr) {
        if ($("updateRecoveryError")) {
          $("updateRecoveryError").textContent = prog.errorMessage || prog.message || "업데이트 중 오류가 발생했습니다.";
        }
        if ($("updateRecoveryGuide")) {
          $("updateRecoveryGuide").textContent =
            prog.recoveryGuide ||
            "기존 버전과 설정(config.json)·데이터(data/)는 안전하게 유지되었습니다. 다시 시도하거나 수동 다운로드를 이용하세요.";
        }
      }
    }

    if (installBtn) {
      installBtn.disabled = active;
      installBtn.textContent = active ? `${updateStageLabel(prog.stage)}...` : "업데이트";
    }
    if (bannerBtn) {
      bannerBtn.disabled = active;
      bannerBtn.textContent = active ? "업데이트 중..." : "업데이트";
    }
    if (cancelBtn) cancelBtn.disabled = active;
    if (closeBtn) closeBtn.disabled = active;
  }

  function renderUpdateUI() {
    const info = state.updateStatus;
    const curVer = (info && info.currentVersion) || state.appVersion || "2.8.0";
    const hasUpdate = Boolean(info && info.ok && info.hasUpdate && info.latestVersion);
    const checking = Boolean(info && info.checking);

    const badgeBtn = $("updateBadgeBtn");
    if (badgeBtn) {
      badgeBtn.hidden = !hasUpdate;
      if (hasUpdate && $("updateBadgeText")) {
        $("updateBadgeText").textContent = `새 버전 v${info.latestVersion}`;
      }
    }

    const banner = $("updateBanner");
    if (banner) {
      banner.hidden = !hasUpdate || state.updateBannerDismissed;
      if (hasUpdate) {
        $("updateBannerTitle").textContent = `새 버전 v${info.latestVersion} 출시 (현재 v${curVer})`;
        const pub = info.publishedAt ? `게시일 ${info.publishedAt} · ` : "";
        $("updateBannerMsg").textContent = `${pub}${info.releaseName || info.latestTag} — 업데이트 버튼을 눌러 SHA-256 검증 후 자동 교체·재시작할 수 있습니다.`;
      }
    }

    const checkBtn = $("checkUpdatesBtn");
    if (checkBtn) {
      checkBtn.disabled = checking;
      checkBtn.textContent = checking ? "확인 중..." : "업데이트 확인";
    }
    const openFromSettings = $("openUpdateModalFromSettingsBtn");
    if (openFromSettings) {
      openFromSettings.hidden = !hasUpdate;
    }

    const statusEl = $("cfgUpdateStatusText");
    if (statusEl) {
      statusEl.className = "update-settings-status";
      if (checking) {
        statusEl.textContent = "GitHub 최신 릴리스를 확인하는 중...";
      } else if (!info || info.status === "idle") {
        statusEl.textContent = `현재 버전 v${curVer} · 아직 확인하지 않았습니다.`;
      } else if (hasUpdate) {
        statusEl.classList.add("has-update");
        const when = info.checkedAt ? ` · 마지막 확인 ${info.checkedAt}` : "";
        statusEl.textContent = `새 버전 v${info.latestVersion} 있음 (현재 v${curVer})${when}`;
      } else if (info.ok && info.status === "up_to_date") {
        statusEl.classList.add("up-to-date");
        const when = info.checkedAt ? ` · 마지막 확인 ${info.checkedAt}` : "";
        statusEl.textContent = `최신 버전입니다 (현재 v${curVer})${when}`;
      } else if (!info.ok && info.manual) {
        statusEl.classList.add("error");
        statusEl.textContent = `확인 실패: ${info.errorMessage || "네트워크 또는 응답 오류"}`;
      } else {
        const when = info.checkedAt ? ` · 마지막 확인 ${info.checkedAt}` : "";
        statusEl.textContent = `현재 버전 v${curVer}${when}`;
      }
    }
    renderUpdateProgress();
  }

  function openUpdateModal() {
    const info = state.updateStatus;
    if (!info || !info.hasUpdate) {
      showToast(`현재 최신 버전입니다 (v${state.appVersion})`);
      return;
    }
    const curVer = info.currentVersion || state.appVersion;
    $("updateModalTitle").textContent = "새 업데이트 안내";
    $("updateModalVersionPill").textContent = `v${curVer} → v${info.latestVersion}`;
    $("updateModalReleaseName").textContent = info.releaseName || info.latestTag || `v${info.latestVersion}`;
    $("updateModalPublishedAt").textContent = info.publishedAt ? `게시일: ${info.publishedAt}` : "";
    $("updateModalNotes").textContent = info.releaseNotes || "릴리스 노트가 제공되지 않았습니다.";
    $("updateModal").hidden = false;
    renderUpdateProgress();
  }

  function closeUpdateModal() {
    if (state.updateInstallState && state.updateInstallState.active) {
      return;
    }
    if ($("updateModal")) $("updateModal").hidden = true;
  }

  async function executeAutoUpdateNow() {
    const a = api();
    if (!a || !a.start_auto_update) {
      const info = state.updateStatus;
      openUpdateDownloadUrl(info ? info.downloadUrl || info.releaseUrl : "");
      return;
    }
    const info = state.updateStatus;
    if (!info || !info.hasUpdate) {
      showToast("적용할 새 버전 정보가 없습니다.", true);
      return;
    }
    if ($("updateModal") && $("updateModal").hidden) {
      openUpdateModal();
    }
    state.updateInstallState = {
      active: true,
      stage: "preparing",
      percent: 1,
      message: `v${info.latestVersion} 자동 업데이트를 시작합니다...`,
      fromVersion: info.currentVersion || state.appVersion,
      toVersion: info.latestVersion,
    };
    renderUpdateProgress();
    const res = await runSafeAction("자동 업데이트", (apiObj) => apiObj.start_auto_update());
    if (!res) {
      state.updateInstallState = {
        active: false,
        stage: "error",
        percent: 0,
        errorMessage: "자동 업데이트 요청 중 통신 오류가 발생했습니다.",
      };
      renderUpdateProgress();
      return;
    }
    if (res.installState) {
      state.updateInstallState = res.installState;
    }
    if (!res.ok) {
      state.updateInstallState = Object.assign({}, state.updateInstallState || {}, {
        active: false,
        stage: "error",
        errorMessage: res.message || "자동 업데이트를 시작하지 못했습니다.",
      });
      showToast(res.message || "자동 업데이트를 시작하지 못했습니다.", true);
    }
    renderUpdateProgress();
  }

  function handleStartAutoUpdate() {
    if (state.updateInstallState && state.updateInstallState.active) return;
    const runningCli = Number((state.cliStatus && state.cliStatus.runningCount) || 0);
    if (runningCli > 0) {
      askConfirm(
        `현재 백그라운드에서 실행 중인 CLI 작업이 ${runningCli}건 있습니다.\n` +
          "자동 업데이트를 진행하면 교체 후 재시작 시 실행 중인 CLI 작업이 종료됩니다.\n\n" +
          "그래도 업데이트를 시작하시겠습니까?",
        () => executeAutoUpdateNow(),
        {
          title: "실행 중인 CLI 작업 확인",
          okText: "업데이트 시작",
        }
      );
      return;
    }
    executeAutoUpdateNow();
  }

  window.__onUpdateProgress = async () => {
    const a = api();
    if (!a || !a.get_update_install_state) return;
    try {
      const prog = await a.get_update_install_state();
      const prevStage = state.updateInstallState ? state.updateInstallState.stage : "";
      state.updateInstallState = prog;
      renderUpdateProgress();
      if (prog && prog.stage === "error" && prevStage !== "error") {
        showToast(`업데이트 실패 (기존 버전 유지됨): ${prog.errorMessage || prog.message || "오류"}`, true);
      }
    } catch (_err) {
      // ignore transient eval errors during restart
    }
  };

  async function triggerUpdateCheck(manual = false) {
    const a = api();
    if (!a || !a.start_update_check_async) return;
    if (manual) {
      state.updateStatus = Object.assign({}, state.updateStatus || {}, { checking: true, manual: true });
      renderUpdateUI();
    }
    try {
      const ack = await a.start_update_check_async(Boolean(manual));
      if (ack && ack.updateStatus) {
        state.updateStatus = ack.updateStatus;
        renderUpdateUI();
      }
    } catch (err) {
      if (manual) {
        state.updateStatus = Object.assign({}, state.updateStatus || {}, {
          ok: false,
          checking: false,
          manual: true,
          status: "error",
          errorMessage: String(err),
        });
        renderUpdateUI();
        showToast(`업데이트 확인 실패: ${err}`, true);
      }
    }
  }

  async function openUpdateDownloadUrl(url) {
    const a = api();
    if (!a || !a.open_update_url) return;
    const res = await a.open_update_url(url || "");
    if (!res.ok) {
      showToast(res.message || "브라우저를 열지 못했습니다.", true);
    } else {
      showToast(res.message || "브라우저에서 다운로드 페이지를 열었습니다.");
    }
  }

  window.__onUpdateCheckComplete = async () => {
    const a = api();
    if (!a || !a.get_update_status) return;
    try {
      const info = await a.get_update_status();
      state.updateStatus = info;
      if (info && info.hasUpdate && info.manual) {
        state.updateBannerDismissed = false;
      }
      renderUpdateUI();
      if (info && info.manual) {
        if (info.ok && info.hasUpdate) {
          showToast(`새 버전 v${info.latestVersion}이(가) 있습니다 (현재 v${info.currentVersion})`);
          closeSettings();
          openUpdateModal();
        } else if (info.ok) {
          showToast(`최신 버전입니다 (현재 v${info.currentVersion})`);
        } else {
          showToast(`업데이트 확인 실패: ${info.errorMessage || "응답 오류"}`, true);
        }
      }
    } catch (_err) {
      // 자동 확인 실패는 본 기능을 방해하지 않도록 조용히 무시
    }
  };

  // ---------- 액션 핸들러 (전체 재스캔 없이 단건 스냅샷 즉시 반영) ----------

  function getSelectedRequest() {
    return state.reqMap.get(state.selectedReqPath) || null;
  }

  function askConfirm(message, onOk, options = {}) {
    $("confirmTitle").textContent = options.title || "데스크탑 큐 충돌 주의";
    $("confirmMessage").textContent = message;
    $("okConfirmBtn").textContent = options.okText || "그래도 시작";
    const altBtn = $("altConfirmBtn");
    if (altBtn) {
      if (options.altText && typeof options.onAlt === "function") {
        altBtn.textContent = options.altText;
        altBtn.hidden = false;
        state.pendingAltConfirmCb = options.onAlt;
      } else {
        altBtn.hidden = true;
        state.pendingAltConfirmCb = null;
      }
    }
    state.pendingConfirmCb = onOk;
    $("confirmModal").hidden = false;
    if ($("cancelConfirmBtn")) {
      setTimeout(() => $("cancelConfirmBtn").focus(), 0);
    }
  }

  async function triggerTaskStart(mode) {
    clearPendingShortcut();
    const targetMode = mode === "cli" ? "cli" : "gui";
    const req = getSelectedRequest();
    const eligibility = Shortcuts
      ? Shortcuts.getRequestStartState(req, targetMode)
      : { canStart: Boolean(req), reason: "시작할 요청을 먼저 선택하세요." };
    if (!eligibility.canStart) {
      showToast(eligibility.reason, true);
      return;
    }
    if (targetMode === "cli") {
      await handleStartCliTask(req);
    } else {
      await handleStartTask(req);
    }
  }

  async function handleStartTask(reqArg) {
    const req = reqArg || getSelectedRequest();
    if (!req) {
      showToast("시작할 요청을 먼저 선택하세요.", true);
      return;
    }
    const run = async (forceOverwrite = false) => {
      const res = await runSafeAction("GUI 작업 시작", (a) =>
        a.start_task(
          req.path,
          state.selectedTool,
          $("workDirInput").value,
          $("autoAlertToggle").checked,
          $("autoLogToggle").checked,
          $("openAppToggle").checked,
          Boolean(forceOverwrite)
        )
      );
      if (!res) return;
      if (!res.ok && res.errorCode === "IN_PROGRESS_CONFLICT" && !forceOverwrite) {
        if (res.state) applyStatePayload(res.state, true);
        askConfirm(
          `이 요청은 이미 '${res.currentOwner || "다른 담당"}'이(가) 처리중입니다.\n` +
            `다른 담당의 작업을 덮어쓰면 결과가 충돌할 수 있습니다.\n그래도 노트북에서 덮어쓰고 GUI 작업을 시작하시겠습니까?`,
          () => run(true),
          {
            title: "처리중 요청 덮어쓰기 주의",
            okText: "덮어쓰고 시작",
          }
        );
        return;
      }
      showToast(res.message || (res.ok ? "작업 시작 보조 완료" : "작업 시작 실패"), !res.ok);
      if (res.appMessage && !res.appOk) {
        showToast(res.appMessage, true);
      }
      state.bodyCache.delete(req.path);
      if (res.state) applyStatePayload(res.state, true);
      else await refreshState(true);
    };

    if (req.isDesktopQueue) {
      askConfirm(
        "이 요청은 데스크탑 감시자(q1~q3)가 집어갈 수 있는 대상입니다. 그래도 노트북 전용 큐로 시작하시겠습니까?",
        () => run(false)
      );
    } else {
      await run(false);
    }
  }

  async function handleStartCliTask(reqArg) {
    const req = reqArg || getSelectedRequest();
    if (!req) {
      showToast("CLI로 시작할 요청을 먼저 선택하세요.", true);
      return;
    }
    if (req.cliRun && req.cliRun.state === "running") {
      showToast("이미 이 요청을 CLI로 실행 중입니다.", true);
      return;
    }
    const run = async (forceOverwrite = false) => {
      const res = await runSafeAction("CLI 실행 시작", (a) =>
        a.start_cli_task(
          req.path,
          $("workDirInput").value,
          $("autoAlertToggle").checked,
          $("autoLogToggle").checked,
          Boolean(forceOverwrite)
        )
      );
      if (!res) return;
      if (!res.ok && res.errorCode === "IN_PROGRESS_CONFLICT" && !forceOverwrite) {
        if (res.state) applyStatePayload(res.state, true);
        askConfirm(
          `이 요청은 이미 '${res.currentOwner || "다른 담당"}'이(가) 처리중입니다.\n` +
            `다른 담당의 작업을 덮어쓰면 결과가 충돌할 수 있습니다.\n그래도 노트북에서 덮어쓰고 CLI를 시작하시겠습니까?`,
          () => run(true),
          {
            title: "처리중 요청 덮어쓰기 주의",
            okText: "덮어쓰고 시작",
          }
        );
        return;
      }
      if (!res.ok) {
        state.cliNoticeByReq.set(req.path, res.message || "CLI를 시작하지 못했습니다.");
        showToast(res.message || "CLI 시작 실패", true);
      } else {
        state.cliNoticeByReq.delete(req.path);
        showToast(res.message || "CLI 실행을 시작했습니다.");
      }
      state.bodyCache.delete(req.path);
      if (res.state) applyStatePayload(res.state, true);
      else await refreshState(true);
    };

    if (req.isDesktopQueue && req.cliTarget && req.cliTarget.supported) {
      askConfirm(
        "이 요청은 데스크탑 감시자(q1~q3)가 집어갈 수 있는 대상입니다. 그래도 노트북 CLI로 시작하시겠습니까?",
        () => run(false)
      );
    } else {
      await run(false);
    }
  }

  async function handleStopCliTask() {
    const req = getSelectedRequest();
    if (!req) return;
    const label = (req.cliRun && req.cliRun.cliLabel) || "CLI";
    askConfirm(
      `실행 중인 ${label} 프로세스(${req.name})를 즉시 중지하시겠습니까?\n진행 중이던 작업이 중단될 수 있습니다.`,
      async () => {
        const res = await runSafeAction("CLI 중지", (a) => a.stop_cli_task(req.path));
        if (!res) return;
        showToast(res.message || (res.ok ? "CLI 실행을 중지했습니다." : "CLI 중지 실패"), !res.ok);
        state.bodyCache.delete(req.path);
        if (res.state) applyStatePayload(res.state, true);
        else await refreshState(true);
      },
      {
        title: "CLI 실행 중지 확인",
        okText: "중지하기",
      }
    );
  }

  async function executeResumeCli({
    reqPath,
    reqName = "",
    cliId = "",
    workDir = "",
    sessionId = "",
    forceWhileRunning = false,
    stopRunningFirst = false,
  }) {
    const res = await runSafeAction("세션 이어받기", (a) =>
      a.resume_cli_session(
        reqPath || "",
        Boolean(forceWhileRunning),
        Boolean(stopRunningFirst),
        cliId || "",
        workDir || "",
        sessionId || "",
        reqName || ""
      )
    );
    if (!res) return;
    if (res && !res.ok && res.errorCode === "RUNNING_CONFLICT") {
      const cmdPreview = res.displayCmd || "(세션 이어받기)";
      const label = res.cliLabel || cliId || "CLI";
      askConfirm(
        `이 작업은 현재 백그라운드에서 실행 중입니다.\n` +
          `같은 세션을 두 곳에서 동시에 이어받으면 작업 내용이나 파일 수정이 꼬일 수 있습니다.\n\n` +
          `대상: [${label}] ${reqName || reqPath}\n` +
          `명령: ${cmdPreview}\n\n` +
          `백그라운드 CLI를 먼저 중지한 뒤 이어받거나, 충돌을 감수하고 새 터미널을 열 수 있습니다.`,
        () =>
          executeResumeCli({
            reqPath,
            reqName,
            cliId,
            workDir,
            sessionId,
            forceWhileRunning: true,
            stopRunningFirst: false,
          }),
        {
          title: "실행 중인 세션 이어받기 — 충돌 주의",
          okText: "그래도 이어받기",
          altText: "중지 후 이어받기 (권장)",
          onAlt: () =>
            executeResumeCli({
              reqPath,
              reqName,
              cliId,
              workDir,
              sessionId,
              forceWhileRunning: false,
              stopRunningFirst: true,
            }),
        }
      );
      return;
    }
    showToast((res && res.message) || "세션 이어받기를 실행했습니다.", !(res && res.ok));
    if (res && res.state) applyStatePayload(res.state, true);
  }

  async function handleResumeCliSession(reqArg) {
    const req = reqArg || getSelectedRequest();
    if (!req) {
      showToast("세션을 이어받을 요청을 먼저 선택하세요.", true);
      return;
    }
    await executeResumeCli({
      reqPath: req.path,
      reqName: req.name,
      cliId: (req.cliRun && req.cliRun.cliId) || (req.cliTarget && req.cliTarget.cliId) || "",
      workDir: (req.cliRun && req.cliRun.workDir) || $("workDirInput").value || req.workFolder || "",
      sessionId: (req.cliRun && req.cliRun.sessionId) || "",
    });
  }

  async function handleHistoryResumeCli() {
    const entry = state.history[state.selectedHistoryIdx];
    if (!entry) return;
    await executeResumeCli({
      reqPath: entry.request_path || "",
      reqName: entry.request_name || "",
      cliId: entry.tool || "",
      workDir: entry.work_dir || "",
      sessionId: entry.session_id || "",
    });
  }

  async function handleCopyPrompt() {
    const req = getSelectedRequest();
    if (!req) {
      showToast("복사할 요청을 먼저 선택하세요.", true);
      return;
    }
    const res = await runSafeAction("프롬프트 복사", (a) =>
      a.copy_prompt(
        req.path,
        state.selectedTool,
        $("workDirInput").value,
        $("autoAlertToggle").checked,
        $("autoLogToggle").checked
      )
    );
    if (!res) return;
    showToast(res.message || (res.ok ? "복사 완료" : "프롬프트 복사 실패"), !res.ok);
    if (res.ok) flashCopied($("copyPromptBtn"), "복사됨");
    state.bodyCache.delete(req.path);
    if (res.state) applyStatePayload(res.state, true);
  }

  async function handleLaunchAppOnly(toolOverride) {
    const req = getSelectedRequest();
    const tool = toolOverride || state.selectedTool;
    const res = await runSafeAction("네이티브 앱 열기", (a) =>
      a.launch_app(
        tool,
        $("workDirInput").value,
        req ? req.path : "",
        $("autoAlertToggle").checked,
        $("autoLogToggle").checked
      )
    );
    if (!res) return;
    showToast(res.message || (res.ok ? "앱 실행 완료" : "앱 실행 실패"), !res.ok);
    if (req) state.bodyCache.delete(req.path);
    if (res.state) applyStatePayload(res.state, true);
  }

  async function handleUntrack() {
    const req = getSelectedRequest();
    if (!req) return;
    askConfirm(
      `'${req.name}' 요청의 완료 자동 감지를 해제하시겠습니까?\n해제하면 완료 시 자동 알림 생성과 볼트 작업 기록 업로드가 실행되지 않습니다.`,
      async () => {
        const res = await runSafeAction("추적 해제", (a) => a.untrack_task(req.path));
        if (!res) return;
        showToast(res.message || (res.ok ? "추적을 해제했습니다." : "추적 해제 실패"), !res.ok);
        if (res.state) applyStatePayload(res.state, true);
      },
      {
        title: "완료 감지 추적 해제",
        okText: "추적 해제",
      }
    );
  }

  // ---------- 첫 실행 온보딩 위자드 ----------

  function renderOnboardingEnv() {
    const list = $("onbEnvList");
    if (!list) return;
    const env = state.envCheck || {};
    const clis = env.clis || {};
    const rows = [
      { label: "볼트 폴더", ok: Boolean(env.vaultExists), okText: "연결됨", badText: "경로 확인" },
      { label: "요청함 (00 요청함)", ok: Boolean(env.inboxExists), okText: "연결됨", badText: "경로 확인" },
      { label: "Antigravity (agy) 앱", ok: Boolean(env.agyDetected), okText: "탐지됨", badText: "미탐지" },
      { label: "Claude 앱", ok: Boolean(env.claudeDetected), okText: "탐지됨", badText: "미탐지" },
      { label: "agy CLI", ok: Boolean(clis.agy && clis.agy.installed), okText: "설치됨", badText: "미설치" },
      { label: "Claude Code CLI", ok: Boolean(clis["claude-code"] && clis["claude-code"].installed), okText: "설치됨", badText: "미설치" },
      { label: "Codex CLI", ok: Boolean(clis.codex && clis.codex.installed), okText: "설치됨", badText: "미설치" },
      { label: "노트북 전용 큐", ok: env.queueValid !== false, okText: state.config.queueName || "laptop", badText: "충돌 주의" },
    ];
    list.innerHTML = rows
      .map(
        (r) => `
        <div class="env-item">
          <span class="env-item-label">${escapeHtml(r.label)}</span>
          <span class="status-pill ${r.ok ? "done" : "check"}">${iconSvg(r.ok ? "check" : "alert")}<span>${escapeHtml(r.ok ? r.okText : r.badText)}</span></span>
        </div>
      `
      )
      .join("");
  }

  function updateOnboardingStep(step) {
    state.onboardingStep = Math.max(0, Math.min(2, step));
    const idx = state.onboardingStep;
    $("onbStepCounter").textContent = `${idx + 1} / 3 단계`;
    document.querySelectorAll("[data-onb-step]").forEach((el) => {
      el.classList.toggle("active", Number(el.getAttribute("data-onb-step")) === idx);
    });
    document.querySelectorAll("[data-step-dot]").forEach((dot) => {
      dot.classList.toggle("active", Number(dot.getAttribute("data-step-dot")) <= idx);
    });
    $("onbPrevBtn").hidden = idx === 0;
    $("onbNextBtn").textContent = idx === 2 ? "시작하기" : "다음";
    if (idx === 1) renderOnboardingEnv();
  }

  function openOnboarding(step = 0) {
    $("onbInboxInput").value = state.config.inbox || "";
    $("onbWorkDirInput").value = state.config.workDir || "";
    renderOnboardingEnv();
    updateOnboardingStep(step);
    $("onboardingModal").hidden = false;
  }

  async function finishOnboarding(savePaths = true) {
    const a = api();
    if (!savePaths) {
      $("onboardingModal").hidden = true;
    }
    if (!a || !a.complete_onboarding) {
      $("onboardingModal").hidden = true;
      return;
    }
    const payload = savePaths
      ? {
          inbox: $("onbInboxInput").value,
          workDir: $("onbWorkDirInput").value,
        }
      : {};
    const res = await runSafeAction("초기 설정 저장", (bridge) => bridge.complete_onboarding(payload));
    if (!res) return;
    if (res.ok) {
      $("onboardingModal").hidden = true;
      state.config = res.config || state.config;
      state.envCheck = res.envCheck || state.envCheck;
      if (savePaths) {
        showToast("초기 설정이 저장되었습니다.");
        await refreshState(true, true);
      }
    } else if (savePaths) {
      showToast(res.message || "초기 설정을 저장하지 못했습니다.", true);
    }
  }

  // ---------- 설정 모달 ----------

  function setShortcutStatus(kind, message) {
    const el = $("cfgShortcutStatus");
    if (!el) return;
    if (!message) {
      el.hidden = true;
      el.textContent = "";
      el.className = "shortcut-status";
      return;
    }
    el.hidden = false;
    el.textContent = message;
    el.className = `shortcut-status ${kind || "info"}`;
  }

  function renderSettingsShortcutSummary() {
    const guiSeq = formatSeqLabel(state.draftGuiStartShortcut);
    const cliSeq = formatSeqLabel(state.draftCliStartShortcut);
    if ($("cfgShortcutSummary")) {
      $("cfgShortcutSummary").textContent = `순차 입력 (확정 키 Enter 고정) · GUI: ${guiSeq} · CLI: ${cliSeq}`;
    }
  }

  function renderSettingsShortcutBadges() {
    const cap = state.capturingShortcutTarget;
    if ($("cfgGuiShortcutBadge")) {
      $("cfgGuiShortcutBadge").classList.toggle("capturing", cap === "gui");
      $("cfgGuiShortcutBadge").textContent = cap === "gui" ? "첫 키 조합을 누르세요..." : state.draftGuiStartShortcut;
    }
    if ($("captureGuiShortcutBtn")) {
      $("captureGuiShortcutBtn").textContent = cap === "gui" ? "캡처 중 (Esc 취소)" : "키 변경";
    }
    if ($("cfgCliShortcutBadge")) {
      $("cfgCliShortcutBadge").classList.toggle("capturing", cap === "cli");
      $("cfgCliShortcutBadge").textContent = cap === "cli" ? "첫 키 조합을 누르세요..." : state.draftCliStartShortcut;
    }
    if ($("captureCliShortcutBtn")) {
      $("captureCliShortcutBtn").textContent = cap === "cli" ? "캡처 중 (Esc 취소)" : "키 변경";
    }
    renderSettingsShortcutSummary();
  }

  function startShortcutCapture(target) {
    const kind = target === "cli" ? "cli" : "gui";
    state.capturingShortcutTarget = kind;
    renderSettingsShortcutBadges();
    const label = kind === "cli" ? "CLI 실행" : "GUI 실행";
    setShortcutStatus(
      "info",
      `${label}의 첫 키 조합을 실제로 누르세요(확정 키 Enter는 고정). Esc를 누르면 취소합니다.`
    );
  }

  function stopShortcutCapture(showCancelMsg = false) {
    state.capturingShortcutTarget = null;
    renderSettingsShortcutBadges();
    if (showCancelMsg) {
      setShortcutStatus("info", "단축키 변경을 취소했습니다.");
    }
  }

  function resetShortcutDraft(target) {
    const kind = target === "cli" ? "cli" : "gui";
    const defVal =
      kind === "cli"
        ? (Shortcuts ? Shortcuts.DEFAULT_CLI_START_SHORTCUT : "Ctrl+C")
        : (Shortcuts ? Shortcuts.DEFAULT_GUI_START_SHORTCUT : "Ctrl+G");
    const otherVal = kind === "cli" ? state.draftGuiStartShortcut : state.draftCliStartShortcut;
    if (defVal === otherVal) {
      stopShortcutCapture(false);
      setShortcutStatus(
        "error",
        `기본값('${defVal}')이 다른 실행 단축키와 겹칩니다. 다른 항목을 먼저 변경하세요.`
      );
      return;
    }
    if (kind === "cli") {
      state.draftCliStartShortcut = defVal;
    } else {
      state.draftGuiStartShortcut = defVal;
    }
    stopShortcutCapture(false);
    setShortcutStatus(
      "ok",
      `${kind === "cli" ? "CLI" : "GUI"} 실행 단축키를 기본값(${formatSeqLabel(defVal)})으로 되돌렸습니다. 저장을 누르면 적용됩니다.`
    );
  }

  function closeSettings() {
    stopShortcutCapture(false);
    $("settingsModal").hidden = true;
  }

  function openSettings() {
    clearPendingShortcut();
    const c = state.config;
    $("cfgVault").value = c.vault || "";
    $("cfgInbox").value = c.inbox || "";
    $("cfgWorkDir").value = c.workDir || "";
    $("cfgQueueName").value = c.queueName || "laptop";
    $("cfgAgyPath").value = c.agyAppPath || "";
    $("cfgClaudePath").value = c.claudeAppPath || "";
    $("cfgWatchInterval").value = c.watchIntervalSec ?? 4.0;
    $("cfgLookbackDays").value = c.lookbackDays ?? 14;
    state.draftGuiStartShortcut = getGuiStartShortcut();
    state.draftCliStartShortcut = getCliStartShortcut();
    if ($("cfgAutoCheckUpdates")) {
      $("cfgAutoCheckUpdates").checked = c.autoCheckUpdates !== false;
    }
    stopShortcutCapture(false);
    setShortcutStatus("", "");
    renderUpdateUI();
    $("settingsModal").hidden = false;
  }

  async function saveSettings() {
    stopShortcutCapture(false);
    if (Shortcuts) {
      const pairVerdict = Shortcuts.validateShortcutPair(
        state.draftGuiStartShortcut,
        state.draftCliStartShortcut
      );
      if (!pairVerdict.ok) {
        setShortcutStatus("error", pairVerdict.message || "단축키 설정이 충돌합니다.");
        showToast(pairVerdict.message || "단축키 설정이 충돌합니다.", true);
        return;
      }
    }
    const payload = {
      vault: $("cfgVault").value,
      inbox: $("cfgInbox").value,
      workDir: $("cfgWorkDir").value,
      queueName: $("cfgQueueName").value,
      agyAppPath: $("cfgAgyPath").value,
      claudeAppPath: $("cfgClaudePath").value,
      watchIntervalSec: $("cfgWatchInterval").value,
      lookbackDays: $("cfgLookbackDays").value,
      guiStartShortcut: state.draftGuiStartShortcut,
      cliStartShortcut: state.draftCliStartShortcut,
      autoCheckUpdates: $("cfgAutoCheckUpdates") ? $("cfgAutoCheckUpdates").checked : true,
    };
    const res = await runSafeAction("설정 저장", (a) => a.save_settings(payload));
    if (!res) return;
    if (!res.ok) {
      setShortcutStatus("error", res.message || "설정 저장 실패");
      showToast(res.message || "설정 저장 실패", true);
      return;
    }
    if (res.config) {
      state.config = res.config;
    }
    closeSettings();
    updateStartShortcutUI(getSelectedRequest());
    showToast("설정을 저장했습니다.");
    await refreshState(true, true);
  }

  // ---------- 이벤트 바인딩 (위임 패턴) ----------

  function bindEvents() {
    // 탭 전환
    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        clearPendingShortcut();
        const target = btn.getAttribute("data-tab");
        document.querySelectorAll(".seg-btn").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        $("dashboardView").classList.toggle("active", target === "dashboard");
        $("historyView").classList.toggle("active", target === "history");
      });
    });

    // 테마 전환
    const savedTheme = localStorage.getItem("ltm_theme") || "light";
    document.documentElement.setAttribute("data-theme", savedTheme);
    $("themeToggleBtn").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", cur);
      localStorage.setItem("ltm_theme", cur);
    });

    // 새로고침(수동 클릭 시 캐시 유지한 채 mtime 변경분만 즉시 증분 스캔)
    $("refreshBtn").addEventListener("click", () => refreshState(false, false));
    $("settingsBtn").addEventListener("click", openSettings);
    $("guideBtn").addEventListener("click", () => openOnboarding(0));

    // 오류 배너 복구 액션
    $("errorOpenSettingsBtn").addEventListener("click", openSettings);
    $("errorRetryBtn").addEventListener("click", () => refreshState(false, true));

    // 업데이트 배지·배너·모달·설정 버튼
    if ($("updateBadgeBtn")) {
      $("updateBadgeBtn").addEventListener("click", openUpdateModal);
    }
    if ($("updateBannerDetailBtn")) {
      $("updateBannerDetailBtn").addEventListener("click", openUpdateModal);
    }
    if ($("updateBannerDownloadBtn")) {
      $("updateBannerDownloadBtn").addEventListener("click", handleStartAutoUpdate);
    }
    if ($("updateBannerDismissBtn")) {
      $("updateBannerDismissBtn").addEventListener("click", () => {
        state.updateBannerDismissed = true;
        renderUpdateUI();
      });
    }
    if ($("checkUpdatesBtn")) {
      $("checkUpdatesBtn").addEventListener("click", () => triggerUpdateCheck(true));
    }
    if ($("openUpdateModalFromSettingsBtn")) {
      $("openUpdateModalFromSettingsBtn").addEventListener("click", () => {
        closeSettings();
        openUpdateModal();
      });
    }
    if ($("closeUpdateModalBtn")) {
      $("closeUpdateModalBtn").addEventListener("click", closeUpdateModal);
    }
    if ($("cancelUpdateModalBtn")) {
      $("cancelUpdateModalBtn").addEventListener("click", closeUpdateModal);
    }
    if ($("updateDownloadBtn")) {
      $("updateDownloadBtn").addEventListener("click", handleStartAutoUpdate);
    }
    if ($("updateRetryBtn")) {
      $("updateRetryBtn").addEventListener("click", handleStartAutoUpdate);
    }
    if ($("updateManualDownloadBtn")) {
      $("updateManualDownloadBtn").addEventListener("click", () => {
        const info = state.updateStatus;
        openUpdateDownloadUrl(info ? info.downloadUrl || info.releaseUrl : "");
      });
    }
    if ($("updateManualFallbackBtn")) {
      $("updateManualFallbackBtn").addEventListener("click", () => {
        const info = state.updateStatus;
        openUpdateDownloadUrl(info ? info.downloadUrl || info.releaseUrl : "");
      });
    }
    if ($("updateOpenReleaseBtn")) {
      $("updateOpenReleaseBtn").addEventListener("click", () => {
        const info = state.updateStatus;
        openUpdateDownloadUrl(info ? info.releaseUrl : "");
      });
    }

    // 온보딩 위자드 버튼
    $("closeOnboardingBtn").addEventListener("click", () => finishOnboarding(false));
    $("onbSkipBtn").addEventListener("click", () => finishOnboarding(false));
    $("onbPrevBtn").addEventListener("click", () => updateOnboardingStep(state.onboardingStep - 1));
    $("onbNextBtn").addEventListener("click", () => {
      if (state.onboardingStep < 2) {
        updateOnboardingStep(state.onboardingStep + 1);
      } else {
        finishOnboarding(true);
      }
    });
    $("reopenOnboardingBtn").addEventListener("click", () => {
      closeSettings();
      openOnboarding(0);
    });

    $("filterSelect").addEventListener("change", (e) => {
      state.filterMode = e.target.value;
      state.listLimit = LIST_PAGE_SIZE;
      refreshState(true, false);
    });

    document.querySelectorAll("#engineChips .chip").forEach((c) => {
      c.addEventListener("click", () => {
        state.engineFilter = c.getAttribute("data-engine");
        state.listLimit = LIST_PAGE_SIZE;
        syncEngineChips();
        renderQueueCards(true);
        renderRequestList();
      });
    });

    // 검색 입력 120ms 디바운스
    $("searchInput").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      $("clearSearchBtn").hidden = !state.searchQuery;
      if (state.searchDebounceTimer) clearTimeout(state.searchDebounceTimer);
      state.searchDebounceTimer = setTimeout(() => {
        state.listLimit = LIST_PAGE_SIZE;
        renderRequestList();
      }, 120);
    });
    $("clearSearchBtn").addEventListener("click", () => {
      state.searchQuery = "";
      $("searchInput").value = "";
      $("clearSearchBtn").hidden = true;
      state.listLimit = LIST_PAGE_SIZE;
      renderRequestList();
    });

    // 큐 카드 클릭 이벤트 위임 (단일 리스너)
    $("queueGrid").addEventListener("click", async (e) => {
      const quickBtn = e.target.closest("[data-quick-launch]");
      if (quickBtn) {
        e.stopPropagation();
        await handleLaunchAppOnly(quickBtn.getAttribute("data-quick-launch"));
        return;
      }
      const pollBtn = e.target.closest("[data-poll-now]");
      if (pollBtn) {
        e.stopPropagation();
        await pollWatcherOnce(true);
        return;
      }
      const card = e.target.closest("[data-card-engine]");
      if (card) {
        const eng = card.getAttribute("data-card-engine");
        state.engineFilter = state.engineFilter === eng ? "all" : eng;
        state.listLimit = LIST_PAGE_SIZE;
        syncEngineChips();
        renderQueueCards(true);
        renderRequestList();
      }
    });

    // 요청 목록 클릭 이벤트 위임 (단일 리스너)
    $("requestList").addEventListener("click", (e) => {
      const emptyBtn = e.target.closest("[data-empty-action]");
      if (emptyBtn) {
        const act = emptyBtn.getAttribute("data-empty-action");
        if (act === "settings") {
          openSettings();
        } else if (act === "retry") {
          refreshState(false, true);
        } else if (act === "reset-filters") {
          state.searchQuery = "";
          state.engineFilter = "all";
          $("searchInput").value = "";
          $("clearSearchBtn").hidden = true;
          syncEngineChips();
          renderQueueCards(true);
          renderRequestList();
        } else if (act === "show-all-pending") {
          state.filterMode = "all_pending";
          $("filterSelect").value = "all_pending";
          state.listLimit = LIST_PAGE_SIZE;
          refreshState(true, false);
        }
        return;
      }
      const moreBtn = e.target.closest("[data-load-more]");
      if (moreBtn) {
        state.listLimit += LIST_PAGE_SIZE;
        renderRequestList();
        return;
      }
      const card = e.target.closest(".req-card[data-req-path]");
      if (card) {
        selectRequest(card.getAttribute("data-req-path"));
      }
    });

    // 이력 목록 클릭 이벤트 위임 (단일 리스너)
    $("historyList").addEventListener("click", (e) => {
      const card = e.target.closest("[data-hist-idx]");
      if (card) {
        selectHistoryItem(Number(card.getAttribute("data-hist-idx")));
      }
    });

    document.querySelectorAll("#toolSwitcher .seg-mini-btn").forEach((b) => {
      b.addEventListener("click", () => {
        const tool = b.getAttribute("data-tool");
        setSelectedTool(tool);
        if (state.selectedReqPath) {
          state.toolOverrides.set(state.selectedReqPath, tool);
        }
      });
    });

    const saveWorkDirOverride = () => {
      if (state.selectedReqPath) {
        state.workDirOverrides.set(state.selectedReqPath, $("workDirInput").value);
      }
    };
    $("workDirInput").addEventListener("input", saveWorkDirOverride);
    $("workDirInput").addEventListener("change", saveWorkDirOverride);

    $("openReqFileBtn").addEventListener("click", async () => {
      const req = getSelectedRequest();
      if (!req) return;
      const res = await runSafeAction("요청 파일 열기", (a) => a.open_path(req.path));
      if (res && !res.ok) showToast(res.message || "요청 파일을 열지 못했습니다.", true);
    });

    $("pickWorkDirBtn").addEventListener("click", async () => {
      const res = await runSafeAction("작업 폴더 선택", (a) => a.pick_folder($("workDirInput").value));
      if (!res) return;
      if (res.ok && res.path) {
        $("workDirInput").value = res.path;
        saveWorkDirOverride();
      } else if (!res.ok && res.message) {
        showToast(res.message, true);
      }
    });
    $("openWorkDirBtn").addEventListener("click", async () => {
      const res = await runSafeAction("작업 폴더 열기", (a) => a.open_path($("workDirInput").value));
      if (res && !res.ok) showToast(res.message || "작업 폴더를 열지 못했습니다.", true);
    });

    $("startTaskBtn").addEventListener("click", () => triggerTaskStart("gui"));
    $("startCliBtn").addEventListener("click", () => triggerTaskStart("cli"));
    $("stopCliBtn").addEventListener("click", handleStopCliTask);
    if ($("resumeCliBtn")) {
      $("resumeCliBtn").addEventListener("click", () => handleResumeCliSession());
    }
    $("cliFallbackGuiBtn").addEventListener("click", () => triggerTaskStart("gui"));
    $("copyPromptBtn").addEventListener("click", handleCopyPrompt);
    $("launchAppBtn").addEventListener("click", () => handleLaunchAppOnly());
    $("untrackBtn").addEventListener("click", handleUntrack);

    // 수동 완료 모달
    $("manualCompleteBtn").addEventListener("click", () => {
      if (!getSelectedRequest()) {
        showToast("완료 처리할 요청을 먼저 선택하세요.", true);
        return;
      }
      $("manualStatusSelect").value = "완료";
      $("manualNoteInput").value = "";
      $("manualModal").hidden = false;
    });
    $("closeManualBtn").addEventListener("click", () => ($("manualModal").hidden = true));
    $("cancelManualBtn").addEventListener("click", () => ($("manualModal").hidden = true));
    $("confirmManualBtn").addEventListener("click", async () => {
      const req = getSelectedRequest();
      if (!req) return;
      const res = await runSafeAction("수동 완료 업로드", (a) =>
        a.manual_complete(
          req.path,
          state.selectedTool,
          $("workDirInput").value,
          $("manualStatusSelect").value,
          $("manualNoteInput").value,
          $("autoAlertToggle").checked,
          $("autoLogToggle").checked
        )
      );
      if (!res) return;
      if (res.ok) {
        $("manualModal").hidden = true;
      }
      showToast(res.message || (res.ok ? "완료 처리되었습니다." : "완료 처리에 실패했습니다."), !res.ok);
      state.bodyCache.delete(req.path);
      if (res.state) applyStatePayload(res.state, true);
      else await refreshState(true);
    });

    // 로그 버튼
    $("clearLogBtn").addEventListener("click", () => {
      if (!state.logs.length) {
        showToast("지울 활동 로그가 없습니다.");
        return;
      }
      askConfirm(
        `현재 표시된 활동 로그(${state.logs.length}줄)를 모두 지우시겠습니까?\n지운 로그는 되돌릴 수 없습니다.`,
        async () => {
          const res = await runSafeAction("로그 지우기", (a) => a.clear_logs());
          if (!res) return;
          if (!res.ok) {
            showToast(res.message || "로그를 지우지 못했습니다.", true);
            return;
          }
          state.logs = [];
          state.lastLogSig = "";
          renderLogs();
          showToast("활동 로그를 지웠습니다.");
        },
        {
          title: "활동 로그 지우기",
          okText: "지우기",
        }
      );
    });
    $("copyLogBtn").addEventListener("click", async () => {
      if (!state.logs.length) {
        showToast("복사할 활동 로그가 없습니다.");
        return;
      }
      const res = await runSafeAction("로그 복사", (a) => a.copy_text(state.logs.join("\n")));
      if (!res) return;
      if (!res.ok) {
        showToast(res.message || "활동 로그를 복사하지 못했습니다.", true);
        return;
      }
      flashCopied($("copyLogBtn"), "복사됨");
      showToast("활동 로그를 클립보드에 복사했습니다.");
    });

    // 이력 열기 및 세션 이어받기 버튼
    if ($("histResumeCliBtn")) {
      $("histResumeCliBtn").addEventListener("click", handleHistoryResumeCli);
    }
    $("histOpenReqBtn").addEventListener("click", async () => {
      const entry = state.history[state.selectedHistoryIdx];
      if (!entry || !entry.request_path) return;
      const res = await runSafeAction("요청 파일 열기", (a) => a.open_path(entry.request_path));
      if (res && !res.ok) showToast(res.message || "요청 파일을 열지 못했습니다.", true);
    });
    $("histOpenAlertBtn").addEventListener("click", async () => {
      const entry = state.history[state.selectedHistoryIdx];
      if (!entry || !entry.alert_file) return;
      const res = await runSafeAction("알림 파일 열기", (a) => a.open_path(entry.alert_file));
      if (res && !res.ok) showToast(res.message || "알림 파일을 열지 못했습니다.", true);
    });

    // 설정 모달
    $("closeSettingsBtn").addEventListener("click", closeSettings);
    $("cancelSettingsBtn").addEventListener("click", closeSettings);
    $("saveSettingsBtn").addEventListener("click", saveSettings);
    if ($("captureGuiShortcutBtn")) {
      $("captureGuiShortcutBtn").addEventListener("click", () => {
        if (state.capturingShortcutTarget === "gui") {
          stopShortcutCapture(true);
        } else {
          startShortcutCapture("gui");
        }
      });
    }
    if ($("resetGuiShortcutBtn")) {
      $("resetGuiShortcutBtn").addEventListener("click", () => resetShortcutDraft("gui"));
    }
    if ($("captureCliShortcutBtn")) {
      $("captureCliShortcutBtn").addEventListener("click", () => {
        if (state.capturingShortcutTarget === "cli") {
          stopShortcutCapture(true);
        } else {
          startShortcutCapture("cli");
        }
      });
    }
    if ($("resetCliShortcutBtn")) {
      $("resetCliShortcutBtn").addEventListener("click", () => resetShortcutDraft("cli"));
    }
    document.querySelectorAll("[data-pick-folder]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.getAttribute("data-pick-folder");
        const res = await runSafeAction("폴더 선택", (a) => a.pick_folder($(targetId).value));
        if (res && res.ok && res.path) $(targetId).value = res.path;
        else if (res && !res.ok && res.message) showToast(res.message, true);
      });
    });
    document.querySelectorAll("[data-pick-file]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.getAttribute("data-pick-file");
        const res = await runSafeAction("파일 선택", (a) => a.pick_file($(targetId).value));
        if (res && res.ok && res.path) $(targetId).value = res.path;
        else if (res && !res.ok && res.message) showToast(res.message, true);
      });
    });

    // 확인 모달
    const closeConfirm = () => {
      $("confirmModal").hidden = true;
      state.pendingConfirmCb = null;
      state.pendingAltConfirmCb = null;
      if ($("altConfirmBtn")) $("altConfirmBtn").hidden = true;
    };
    $("closeConfirmBtn").addEventListener("click", closeConfirm);
    $("cancelConfirmBtn").addEventListener("click", closeConfirm);
    if ($("altConfirmBtn")) {
      $("altConfirmBtn").addEventListener("click", async () => {
        const cb = state.pendingAltConfirmCb;
        closeConfirm();
        if (cb) await cb();
      });
    }
    $("okConfirmBtn").addEventListener("click", async () => {
      const cb = state.pendingConfirmCb;
      closeConfirm();
      if (cb) await cb();
    });

    // 단축키: 설정 키 캡처 / 순차 실행(GUI: Ctrl+G → Enter, CLI: Ctrl+C → Enter) / F5 / Ctrl+K / ↑↓ / ESC
    window.addEventListener("keydown", (e) => {
      // 1. 설정 화면에서 단축키 캡처 중이면 입력을 캡처로만 소비 (실행/기존 단축키 차단)
      if (state.capturingShortcutTarget) {
        e.preventDefault();
        e.stopPropagation();
        if (e.key === "Escape") {
          stopShortcutCapture(true);
          return;
        }
        if (!Shortcuts) return;
        const captured = Shortcuts.fromKeyboardEvent(e);
        if (captured.isModifierOnly) return;
        const verdict = Shortcuts.validateShortcut(captured.shortcut);
        if (!verdict.ok) {
          setShortcutStatus("error", verdict.message);
          return;
        }
        const target = state.capturingShortcutTarget;
        const nextGui = target === "gui" ? verdict.normalized : state.draftGuiStartShortcut;
        const nextCli = target === "cli" ? verdict.normalized : state.draftCliStartShortcut;
        const pairVerdict = Shortcuts.validateShortcutPair(nextGui, nextCli);
        if (!pairVerdict.ok) {
          setShortcutStatus("error", pairVerdict.message);
          return;
        }
        if (target === "cli") {
          state.draftCliStartShortcut = verdict.normalized;
        } else {
          state.draftGuiStartShortcut = verdict.normalized;
        }
        stopShortcutCapture(false);
        setShortcutStatus(
          "ok",
          `${target === "cli" ? "CLI" : "GUI"} 실행 단축키가 '${formatSeqLabel(verdict.normalized)}'로 설정되었습니다. 저장을 누르면 적용됩니다.`
        );
        return;
      }

      // 2. 순차 실행 대기 상태 처리 (Enter로 확정, Esc 또는 다른 키로 대기만 해제)
      if (state.pendingShortcutMode && Shortcuts) {
        const pendingAction = Shortcuts.resolvePendingKeyAction(state.pendingShortcutMode, e);
        if (pendingAction.action === "ignore") {
          return;
        }
        if (pendingAction.action === "confirm") {
          e.preventDefault();
          e.stopPropagation();
          const modeToRun = pendingAction.mode;
          clearPendingShortcut();
          triggerTaskStart(modeToRun);
          return;
        }
        if (pendingAction.action === "cancel") {
          if (pendingAction.consumeEvent) {
            e.preventDefault();
            e.stopPropagation();
          }
          clearPendingShortcut();
          return;
        }
      }

      if (e.key === "F5") {
        e.preventDefault();
        refreshState(false, false);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        $("searchInput").focus();
        $("searchInput").select();
        return;
      }
      if (e.key === "Escape") {
        closeSettings();
        closeUpdateModal();
        $("manualModal").hidden = true;
        if (!$("onboardingModal").hidden) finishOnboarding(false);
        closeConfirm();
        return;
      }
      if (Shortcuts ? Shortcuts.isTextInputElement(document.activeElement) : false) return;
      if (
        !$("settingsModal").hidden ||
        !$("manualModal").hidden ||
        !$("onboardingModal").hidden ||
        !$("confirmModal").hidden ||
        ($("updateModal") && !$("updateModal").hidden)
      ) return;
      if (Shortcuts && $("dashboardView").classList.contains("active")) {
        const selection = typeof window.getSelection === "function" ? window.getSelection() : null;
        const matchedMode = Shortcuts.matchSequentialPrefix(e, {
          guiShortcut: getGuiStartShortcut(),
          cliShortcut: getCliStartShortcut(),
          activeElement: document.activeElement,
          selection,
        });
        if (matchedMode) {
          e.preventDefault();
          armPendingShortcut(matchedMode);
          return;
        }
      }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        const items = filteredRequests();
        if (!items.length) return;
        e.preventDefault();
        const curIdx = items.findIndex((r) => r.path === state.selectedReqPath);
        const delta = e.key === "ArrowDown" ? 1 : -1;
        const nextIdx = curIdx < 0 ? 0 : Math.max(0, Math.min(items.length - 1, curIdx + delta));
        selectRequest(items[nextIdx].path);
        const selEl = document.querySelector("#requestList .req-card.selected");
        if (selEl) selEl.scrollIntoView({ block: "nearest" });
      }
    });

    // 창 최소화·비활성 시 감시 타이머 일시 중지, 복귀 시 1회 점검 (노트북 배터리 절약)
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        clearPendingShortcut();
        if (state.watchTimer) {
          clearTimeout(state.watchTimer);
          state.watchTimer = null;
        }
      } else if (state.watcherStatus.activeCount > 0) {
        pollWatcherOnce(false);
      }
    });

    window.addEventListener("blur", () => {
      clearPendingShortcut();
    });

    // 창 닫힐 때 타이머 정리 (완전 종료 보장)
    window.addEventListener("beforeunload", () => {
      clearPendingShortcut();
      if (state.watchTimer) {
        clearTimeout(state.watchTimer);
        state.watchTimer = null;
      }
      if (state.searchDebounceTimer) {
        clearTimeout(state.searchDebounceTimer);
        state.searchDebounceTimer = null;
      }
    });
  }

  function boot() {
    bindEvents();
    if (api()) {
      refreshState(true, false);
    } else {
      window.addEventListener("pywebviewready", () => refreshState(true, false), { once: true });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
