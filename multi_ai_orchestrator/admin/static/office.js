(function () {
  const bootstrap = document.getElementById("office-bootstrap");
  let officeState = {};
  try {
    officeState = JSON.parse(bootstrap ? bootstrap.textContent : "{}");
  } catch (_error) {
    officeState = {};
  }

  const canvas = document.getElementById("office-canvas");
  const ctx = canvas ? canvas.getContext("2d") : null;
  const generatedAt = document.getElementById("office-generated-at");
  const summaryEl = document.getElementById("office-summary");
  const rolesEl = document.getElementById("office-roles");
  const employeesEl = document.getElementById("office-employees");
  const employeeCountEl = document.getElementById("employee-count");
  const requestsEl = document.getElementById("office-requests");
  const secretaryLog = document.getElementById("secretary-log");
  const secretaryForm = document.getElementById("secretary-form");
  const secretaryInput = document.getElementById("secretary-input");
  const secretaryReset = document.getElementById("secretary-reset");
  const secretarySessionNote = document.getElementById("secretary-session-note");
  const secretaryAutonomySelect = document.getElementById("secretary-autonomy-select");
  const secretaryAutonomyNote = document.getElementById("secretary-autonomy-note");
  const secretaryProfileSelect = document.getElementById("secretary-profile-select");
  const secretaryProfileNote = document.getElementById("secretary-profile-note");
  const canvasFallback = document.querySelector(".canvas-fallback");
  const canvasWrap = document.querySelector(".canvas-wrap");
  const hoverHint = document.getElementById("office-hover-hint");
  const interactionPanel = document.getElementById("office-interaction-panel");
  const interactionTitle = document.getElementById("interaction-title");
  const interactionKicker = document.getElementById("interaction-kicker");
  const interactionContent = document.getElementById("interaction-content");
  const interactionClose = document.getElementById("interaction-close");
  const officeGuideTab = document.getElementById("office-guide-tab");
  const officePlanningTab = document.getElementById("office-planning-tab");
  const officeRestartButton = document.getElementById("office-restart-button");
  const secretaryDock = document.getElementById("secretary-dock");
  const secretaryHome = secretaryDock ? secretaryDock.parentElement : null;
  let frame = 0;
  let refreshInFlight = false;
  let hotspots = [];
  let guideReturnState = null;
  let activeRequestCategory = "";
  let secretaryTranscriptMemory = [];
  let secretarySessionSyncTimer = null;
  let secretaryRequestInFlight = false;
  let secretaryTranscriptHydrateInFlight = false;
  const secretaryTranscriptStorageKey = "multi-ai-orchestrator.office.secretary.transcript.v1";
  const secretaryGreeting =
    "출근 완료했습니다. 오피스 현황 분석, GP 티켓 원인 파악, 재작업/프리뷰/실행 안내, 오케스트레이터 유지보수 패치 초안까지 운영 비서처럼 도와드릴 수 있습니다.";
  const secretaryTranscriptLimit = 80;
  const secretaryResetRecommendationThreshold = 64;
  const secretaryAutonomyNotes = {
    proposal: "제안만 남기고, 패치 초안 생성도 사람이 말로 승인해야 시작합니다.",
    draft: "명확한 해결 요청이면 패치 초안은 만들고, 원본 적용은 사람이 승인합니다.",
    auto_apply: "위험 모드: 검증 통과 패치를 사람의 최종 승인 없이 원본에 적용합니다.",
  };
  const secretaryProfileNotes = {
    fast: "빠른 응답: 간단한 상태 확인용입니다. 깊은 분석은 제한될 수 있습니다.",
    balanced: "균형: 일반 운영 대화에 적합한 속도/품질 절충입니다.",
    advanced: "고급 파트너: 장애 분석과 유지보수 판단에 강한 모델/높은 추론을 사용합니다.",
    custom: "사용자 지정: Settings의 비서 모델명, reasoning, timeout 값을 사용합니다.",
  };

  if (!ctx && canvasFallback) {
    canvasFallback.style.display = "block";
  }

  function escapeHtml(value) {
    return String(value || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  function formatMessageHtml(value) {
    return escapeHtml(value).replace(/\n/g, "<br>");
  }

  function showOfficeNotice(message, type) {
    const shell = document.querySelector(".office-shell") || document.body;
    if (!shell) return;
    const node = document.createElement("div");
    node.className = `office-runtime-notice ${type === "error" ? "error" : "success"}`;
    node.setAttribute("role", "status");
    node.textContent = message;
    shell.appendChild(node);
    window.setTimeout(() => {
      node.classList.add("leaving");
      window.setTimeout(() => node.remove(), 260);
    }, 3200);
  }

  function safeLocalStorage() {
    try {
      if (!window.localStorage) return null;
      const probeKey = "__office_secretary_probe__";
      window.localStorage.setItem(probeKey, "1");
      window.localStorage.removeItem(probeKey);
      return window.localStorage;
    } catch (_error) {
      return null;
    }
  }

  function normalizeSecretaryTranscriptItem(item) {
    if (!item || typeof item !== "object") return null;
    const role = ["user", "assistant", "error"].includes(item.role) ? item.role : "assistant";
    const message = String(item.message || "").trim();
    if (!message) return null;
    return {
      role,
      message: message.slice(0, 20000),
      command: item.command && typeof item.command === "object" ? item.command : null,
      link: item.link ? String(item.link) : "",
      links: Array.isArray(item.links) ? item.links.filter((link) => link && link.href).slice(0, 8) : [],
      created_at: item.created_at || new Date().toISOString(),
    };
  }

  function secretaryTranscriptItemKey(item) {
    return [
      item.role || "",
      item.message || "",
      item.created_at || "",
      item.link || "",
    ].join("\u001f");
  }

  function mergeSecretaryTranscripts() {
    const merged = [];
    const seen = new Set();
    Array.from(arguments).forEach((items) => {
      (Array.isArray(items) ? items : []).forEach((row) => {
        const item = normalizeSecretaryTranscriptItem(row);
        if (!item) return;
        const key = secretaryTranscriptItemKey(item);
        if (seen.has(key)) return;
        seen.add(key);
        merged.push(item);
      });
    });
    merged.sort((left, right) => {
      const leftTime = Date.parse(left.created_at || "") || 0;
      const rightTime = Date.parse(right.created_at || "") || 0;
      return leftTime - rightTime;
    });
    return merged.slice(-secretaryTranscriptLimit);
  }

  function secretaryTranscriptsEqual(left, right) {
    const normalizedLeft = (Array.isArray(left) ? left : []).map(normalizeSecretaryTranscriptItem).filter(Boolean);
    const normalizedRight = (Array.isArray(right) ? right : []).map(normalizeSecretaryTranscriptItem).filter(Boolean);
    if (normalizedLeft.length !== normalizedRight.length) return false;
    return normalizedLeft.every((item, index) => secretaryTranscriptItemKey(item) === secretaryTranscriptItemKey(normalizedRight[index]));
  }

  function loadSecretaryTranscript() {
    const storage = safeLocalStorage();
    if (!storage) return secretaryTranscriptMemory.slice();
    try {
      const payload = JSON.parse(storage.getItem(secretaryTranscriptStorageKey) || "[]");
      if (!Array.isArray(payload)) return [];
      return payload.map(normalizeSecretaryTranscriptItem).filter(Boolean).slice(-secretaryTranscriptLimit);
    } catch (_error) {
      return secretaryTranscriptMemory.slice();
    }
  }

  function updateSecretarySessionNote(items, memory) {
    if (!secretarySessionNote) return;
    const transcript = Array.isArray(items) ? items : [];
    const recommendation = memory && memory.reset_recommendation ? memory.reset_recommendation : null;
    const recommended = recommendation
      ? Boolean(recommendation.recommended)
      : transcript.length >= secretaryResetRecommendationThreshold;
    secretarySessionNote.classList.toggle("warn", recommended);
    if (recommended) {
      secretarySessionNote.textContent =
        `대화가 ${transcript.length}개 메시지까지 이어졌습니다. 현재 작업을 마친 뒤 대화 초기화를 권장합니다.`;
      return;
    }
    secretarySessionNote.textContent = "대화 세션은 이 브라우저에 유지되며, 비서에게 압축 맥락으로 전달됩니다.";
  }

  function saveSecretaryTranscript(items, options) {
    const storage = safeLocalStorage();
    const normalized = (Array.isArray(items) ? items : [])
      .map(normalizeSecretaryTranscriptItem)
      .filter(Boolean)
      .slice(-secretaryTranscriptLimit);
    secretaryTranscriptMemory = normalized;
    updateSecretarySessionNote(normalized);
    try {
      if (storage) storage.setItem(secretaryTranscriptStorageKey, JSON.stringify(normalized));
    } catch (_error) {
      // If the browser refuses persistence, keep the visible transcript only.
    }
    if (!options || options.skipServer !== true) {
      scheduleSecretaryTranscriptSync(normalized);
    }
    return normalized;
  }

  function scheduleSecretaryTranscriptSync(items) {
    if (!window.fetch) return;
    const normalized = (Array.isArray(items) ? items : [])
      .map(normalizeSecretaryTranscriptItem)
      .filter(Boolean)
      .slice(-secretaryTranscriptLimit);
    window.clearTimeout(secretarySessionSyncTimer);
    secretarySessionSyncTimer = window.setTimeout(() => {
      syncSecretaryTranscriptToServer(normalized);
    }, 150);
  }

  async function syncSecretaryTranscriptToServer(items) {
    try {
      const response = await fetch("/api/office/secretary/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: items || [] }),
      });
      if (!response.ok) return;
      const payload = await response.json();
      const serverTranscript = Array.isArray(payload.messages) ? payload.messages : [];
      const localTranscript = loadSecretaryTranscript();
      const merged = mergeSecretaryTranscripts(localTranscript, serverTranscript);
      if (!secretaryTranscriptsEqual(merged, localTranscript)) {
        renderSecretaryTranscript(merged);
      }
    } catch (_error) {
      // Local transcript still remains available even if server sync is temporarily unavailable.
    }
  }

  async function loadSecretaryTranscriptFromServer() {
    try {
      const response = await fetch("/api/office/secretary/session", { headers: { Accept: "application/json" } });
      if (!response.ok) return [];
      const payload = await response.json();
      return (Array.isArray(payload.messages) ? payload.messages : [])
        .map(normalizeSecretaryTranscriptItem)
        .filter(Boolean)
        .slice(-secretaryTranscriptLimit);
    } catch (_error) {
      return [];
    }
  }

  function persistSecretaryMessage(item) {
    const normalized = normalizeSecretaryTranscriptItem(item);
    if (!normalized) return;
    const transcript = loadSecretaryTranscript();
    transcript.push(normalized);
    saveSecretaryTranscript(transcript);
  }

  function truncate(value, length) {
    const text = String(value || "").trim();
    if (text.length <= length) return text;
    return `${text.slice(0, length - 1)}...`;
  }

  function employeeByKey(key) {
    return (officeState.employees || []).find((item) => item.key === key) || {};
  }

  function roleByKey(key) {
    return (officeState.roles || []).find((item) => item.key === key) || {};
  }

  function assignedEmployeeForRole(role) {
    if (!role || !role.employee_key) return null;
    const employee = employeeByKey(role.employee_key);
    return employee.key ? employee : null;
  }

  function colorForEmployee(key) {
    const fixed = {
      codex: "#2f7a5e",
      claude: "#b96b44",
      gemini: "#3e6f9d",
      ollama: "#718d44",
    };
    if (fixed[key]) return fixed[key];
    const palette = ["#806044", "#7a557f", "#426f78", "#9a5f4d", "#5d6f42", "#8a6d3b", "#3f7060"];
    let hash = 0;
    String(key || "custom-ai").split("").forEach((char) => {
      hash = ((hash << 5) - hash + char.charCodeAt(0)) | 0;
    });
    return palette[Math.abs(hash) % palette.length];
  }

  function addHotspot(type, label, x, y, width, height, payload) {
    hotspots.push({ type, label, x, y, width, height, payload: payload || {} });
  }

  function findHotspot(x, y) {
    for (let index = hotspots.length - 1; index >= 0; index -= 1) {
      const item = hotspots[index];
      if (x >= item.x && x <= item.x + item.width && y >= item.y && y <= item.y + item.height) {
        return item;
      }
    }
    return null;
  }

  function eventCanvasPoint(event) {
    const rect = canvas.getBoundingClientRect();
    return {
      x: event.clientX - rect.left,
      y: event.clientY - rect.top,
    };
  }

  function clearInteractionDock() {
    if (secretaryDock && secretaryHome && secretaryDock.parentElement !== secretaryHome) {
      secretaryDock.hidden = true;
      secretaryHome.appendChild(secretaryDock);
    }
  }

  function openInteraction(kicker, title, html, options) {
    clearInteractionDock();
    if (!interactionPanel || !interactionContent) return;
    if (!options || !options.preserveGuideReturn) {
      guideReturnState = null;
    }
    interactionPanel.classList.remove("office-interaction-panel-wide");
    interactionPanel.classList.remove("office-interaction-panel-full");
    if (options && options.wide) {
      interactionPanel.classList.add("office-interaction-panel-wide");
    }
    if (options && options.full) {
      interactionPanel.classList.add("office-interaction-panel-full");
    }
    interactionPanel.dataset.panelType = (options && options.panelType) || "";
    interactionPanel.dataset.panelKey = (options && options.panelKey) || "";
    if (interactionKicker) interactionKicker.textContent = kicker;
    if (interactionTitle) interactionTitle.textContent = title;
    interactionContent.innerHTML = html || "";
    interactionPanel.hidden = false;
  }

  function closeInteraction() {
    if (guideReturnState && guideReturnState.panel === "employees") {
      const returnState = guideReturnState;
      guideReturnState = null;
      showEmployeesPanel();
      restoreProviderFormValues(returnState.providerFormValues);
      return;
    }
    clearInteractionDock();
    if (interactionPanel) {
      interactionPanel.hidden = true;
      interactionPanel.dataset.panelType = "";
      interactionPanel.dataset.panelKey = "";
    }
  }

  function currentProviderForm() {
    if (!interactionContent || !interactionContent.querySelector) return null;
    return interactionContent.querySelector("#provider-form");
  }

  function captureProviderFormValues() {
    const form = currentProviderForm();
    if (!form || !form.elements) return null;
    return ["key", "name", "provider_type", "model", "command", "api_key_env", "base_url", "notes"].reduce(
      (values, name) => {
        const field = form.elements[name];
        if (field && typeof field.value !== "undefined") {
          values[name] = field.value;
        }
        return values;
      },
      {}
    );
  }

  function restoreProviderFormValues(values) {
    const form = currentProviderForm();
    if (!form || !form.elements || !values) return;
    Object.entries(values).forEach(([name, value]) => {
      const field = form.elements[name];
      if (field && typeof field.value !== "undefined") {
        field.value = value;
      }
    });
    updateProviderFormFields(form);
  }

  function fieldAllowedForProviderType(field, providerType) {
    const allowedTypes = String(field.getAttribute("data-provider-types") || "")
      .split(/\s+/)
      .filter(Boolean);
    return !allowedTypes.length || allowedTypes.includes(providerType);
  }

  function updateProviderFormFields(form) {
    if (!form || !form.elements) return;
    const providerType = form.elements.provider_type ? form.elements.provider_type.value : "openai_compatible";
    form.querySelectorAll("[data-provider-types]").forEach((field) => {
      const visible = fieldAllowedForProviderType(field, providerType);
      field.hidden = !visible;
      field.querySelectorAll("input, select, textarea").forEach((input) => {
        input.disabled = !visible;
      });
    });
    const help = form.querySelector("[data-provider-type-help]");
    if (help) {
      const messages = {
        openai_compatible: "API provider는 Model, API Key Env, Base URL로 연결 가능 여부를 확인합니다. Command는 사용하지 않습니다.",
        custom_cli: "Custom CLI provider는 로컬에서 실행 가능한 Command로 연결 가능 여부를 확인합니다. API Key Env와 Base URL은 숨깁니다.",
        local_cli: "Local CLI provider는 ollama 같은 로컬 명령 Command로 연결 가능 여부를 확인합니다. API Key Env와 Base URL은 숨깁니다.",
      };
      help.textContent = messages[providerType] || "";
    }
  }

  function requestCategoryDefinitions() {
    return [
      {
        key: "manual_attention",
        label: "수동 조치 필요",
        description: "실패, 중단, blocked 등 사람이 원인을 확인해야 하는 업무입니다.",
      },
      {
        key: "pr_review",
        label: "PR 검토 요청",
        description: "완료된 작업의 Pull Request를 확인하고 승인/수정 지시를 남기는 업무입니다.",
      },
      {
        key: "sensitive_output",
        label: "민감 산출물 승인",
        description: "env, prompt, 로컬 설정처럼 자동 커밋하지 않고 사람이 검토해야 하는 산출물입니다.",
      },
      {
        key: "maintenance_requests",
        label: "유지보수 패치",
        description: "비서나 사용자가 요청한 오케스트레이터 본체 수정 패치 초안입니다.",
      },
      {
        key: "manual_handoffs",
        label: "대화형 개입",
        description: "사람이 에이전트와 대화로 이어받아 처리 중인 업무입니다.",
      },
      {
        key: "operator_suggestions",
        label: "에이전트 제안",
        description: "에이전트가 후속 정리, 개선, 확인을 제안한 업무입니다.",
      },
      {
        key: "dependency_approvals",
        label: "의존성 승인",
        description: "티켓 간 blocked-by 관계를 사람이 승인하거나 거절해야 하는 업무입니다.",
      },
      {
        key: "other",
        label: "기타",
        description: "아직 별도 업무함으로 분류되지 않은 요청입니다.",
      },
    ];
  }

  function requestCards() {
    return (officeState.requests || {}).cards || [];
  }

  function planningState() {
    return officeState.planning || {};
  }

  function requestCategoryForCard(card) {
    const known = requestCategoryDefinitions().map((item) => item.key);
    return known.includes(card.category) ? card.category : "other";
  }

  function requestCategoryCounts() {
    const counts = { ...((officeState.requests || {}).counts || {}) };
    requestCards().forEach((card) => {
      const category = requestCategoryForCard(card);
      if (typeof counts[category] !== "number") {
        counts[category] = 0;
      }
      counts[category] = Math.max(counts[category], 1);
    });
    return counts;
  }

  function visibleRequestCategories() {
    const counts = requestCategoryCounts();
    return requestCategoryDefinitions().filter((category) => (counts[category.key] || 0) > 0);
  }

  function requestCardHtml(card) {
    const urgencyClass = card.urgency === "high" ? "danger" : card.urgency === "medium" ? "warn" : "";
    const previewLink = card.preview_supported && card.subtask_key
      ? `<a href="/preview/${escapeHtml(card.subtask_key)}" target="_blank" rel="noopener noreferrer">프리뷰</a>`
      : "";
    const prLink = card.pr_url
      ? `<a href="${escapeHtml(card.pr_url)}" target="_blank" rel="noopener noreferrer">PR 열기</a>`
      : "";
    return `
      <article class="request-card">
        <div>
          <span class="request-title">${escapeHtml(card.title || card.key)}</span>
          <p class="muted">${escapeHtml(truncate(card.detail || card.status, 150))}</p>
        </div>
        <div class="badge-row">
          <span class="badge ${urgencyClass}">${escapeHtml(card.label)}</span>
          <span class="badge">${escapeHtml(card.key)}</span>
          ${card.status ? `<span class="badge">${escapeHtml(card.status)}</span>` : ""}
        </div>
        <div class="interaction-actions">
          <a href="${escapeHtml(card.href || "/requests")}">검토하기</a>
          ${previewLink}
          ${prLink}
        </div>
      </article>
    `;
  }

  function requestCardsHtml(limit) {
    const cards = requestCards().slice(0, limit || 12);
    if (!cards.length) {
      return '<div class="interaction-empty">지금은 책상 위에 처리할 서류가 없습니다.</div>';
    }
    return cards.map(requestCardHtml).join("");
  }

  function requestCategoryPanelHtml(selectedCategoryKey) {
    const counts = requestCategoryCounts();
    const categories = visibleRequestCategories();
    if (!categories.length) {
      return `
        <div class="request-empty-panel">
          <div class="interaction-empty">지금은 책상 위에 처리할 서류가 없습니다.</div>
          <div class="interaction-actions request-workbench-actions">
            <a href="/requests">Request Task List 전체 열기</a>
            <a href="/dashboard">관리 콘솔</a>
          </div>
        </div>
      `;
    }
    const selectedCategory = categories.find((item) => item.key === selectedCategoryKey) || categories[0];
    activeRequestCategory = selectedCategory.key;
    const selectedCards = requestCards().filter((card) => requestCategoryForCard(card) === selectedCategory.key);
    const totalForCategory = counts[selectedCategory.key] || selectedCards.length;
    const categoryButtons = categories
      .map((category) => {
        const active = category.key === selectedCategory.key ? "active" : "";
        return `
          <button type="button" class="request-category-tab ${active}" data-request-category="${escapeHtml(category.key)}">
            <span>${escapeHtml(category.label)}</span>
            <strong>${escapeHtml(counts[category.key] || 0)}</strong>
          </button>
        `;
      })
      .join("");
    const cardsHtml = selectedCards.length
      ? selectedCards.map(requestCardHtml).join("")
      : '<div class="interaction-empty">이 업무함에는 현재 항목이 없습니다.</div>';
    return `
      <div class="request-workbench">
        <aside class="request-category-rail" aria-label="업무 종류">
          ${categoryButtons}
        </aside>
        <section class="request-category-detail">
          <div class="request-category-head">
            <div>
              <p class="interaction-kicker">Request Folder</p>
              <h3>${escapeHtml(selectedCategory.label)}</h3>
              <p class="muted">${escapeHtml(selectedCategory.description)}</p>
            </div>
            <span class="request-category-count">${escapeHtml(totalForCategory)}건</span>
          </div>
          ${totalForCategory > selectedCards.length ? `<p class="muted">지금 보이는 카드는 샘플 ${escapeHtml(selectedCards.length)}건이며, 실제 미처리 건수는 ${escapeHtml(totalForCategory)}건입니다.</p>` : ""}
          <div class="request-category-list">
            ${cardsHtml}
          </div>
        </section>
        <footer class="interaction-actions request-workbench-actions">
          <a href="/requests">Request Task List 전체 열기</a>
          <a href="/dashboard">관리 콘솔</a>
        </footer>
      </div>
    `;
  }

  function planningSummaryHtml() {
    const planning = planningState();
    const summary = planning.summary || {};
    const connectors = planning.connectors || {};
    return `
      <section class="planning-brief">
        <div>
          <p class="interaction-kicker">Office-Native Planning</p>
          <h3>Planning Room</h3>
          <p class="muted">${escapeHtml(planning.connector_note || "오피스에서 계획과 작업 상태를 먼저 확인합니다.")}</p>
        </div>
        <div class="planning-metrics">
          <span><strong>${escapeHtml(summary.parent_count || 0)}</strong> parent tasks</span>
          <span><strong>${escapeHtml(summary.subtask_count || 0)}</strong> subtasks</span>
          <span><strong>${escapeHtml(summary.blocked_count || 0)}</strong> blocked</span>
          <span><strong>${escapeHtml(summary.review_count || 0)}</strong> review</span>
        </div>
        <div class="badge-row">
          <span class="badge ${connectors.jira ? "ok" : ""}">Jira ${connectors.jira ? "connected" : "optional"}</span>
          <span class="badge ${connectors.github ? "ok" : ""}">GitHub ${connectors.github ? "connected" : "optional"}</span>
          <span class="badge">mode: ${escapeHtml(planning.mode || "office_native")}</span>
        </div>
      </section>
    `;
  }

  function planningParentCardHtml(parent) {
    const danger = parent.blocked_count ? "danger" : parent.review_count ? "warn" : "";
    return `
      <article class="planning-parent-card ${danger}">
        <div>
          <span class="request-title">${escapeHtml(parent.key)} · ${escapeHtml(parent.title)}</span>
          <p class="muted">${escapeHtml(truncate(parent.latest_plan_summary || parent.last_error || parent.phase, 180))}</p>
        </div>
        <div class="badge-row">
          <span class="badge">${escapeHtml(parent.stage || parent.phase)}</span>
          <span class="badge">${escapeHtml(parent.subtask_count || 0)} subtasks</span>
          ${parent.working_count ? `<span class="badge">working ${escapeHtml(parent.working_count)}</span>` : ""}
          ${parent.review_count ? `<span class="badge warn">review ${escapeHtml(parent.review_count)}</span>` : ""}
          ${parent.blocked_count ? `<span class="badge danger">blocked ${escapeHtml(parent.blocked_count)}</span>` : ""}
        </div>
        <div class="interaction-actions compact-actions">
          <a href="${escapeHtml(parent.href || "/parents")}">상세 보기</a>
        </div>
      </article>
    `;
  }

  function planningTaskCardHtml(task) {
    const danger = task.last_error ? "danger" : task.pr_url ? "warn" : "";
    const dependencyBadge = task.dependency_count
      ? `<span class="badge">blocked by ${escapeHtml(task.dependency_count)}</span>`
      : "";
    const prLink = task.pr_url
      ? `<a href="${escapeHtml(task.pr_url)}" target="_blank" rel="noopener noreferrer">PR</a>`
      : "";
    return `
      <article class="planning-task-card ${danger}">
        <span class="request-title">${escapeHtml(task.key)} · ${escapeHtml(task.title)}</span>
        <p class="muted">${escapeHtml(truncate(task.last_error || task.parent_summary || task.status, 110))}</p>
        <div class="badge-row">
          <span class="badge">${escapeHtml(task.status)}</span>
          ${dependencyBadge}
        </div>
        <div class="interaction-actions compact-actions">
          <a href="${escapeHtml(task.href || "/subtasks")}">열기</a>
          ${prLink}
        </div>
      </article>
    `;
  }

  function planningPanelHtml() {
    const planning = planningState();
    const parents = Array.isArray(planning.parents) ? planning.parents : [];
    const columns = Array.isArray(planning.columns) ? planning.columns : [];
    const parentHtml = parents.length
      ? parents.slice(0, 18).map(planningParentCardHtml).join("")
      : '<div class="interaction-empty">아직 Planning Room에 표시할 parent task가 없습니다.</div>';
    const columnsHtml = columns
      .map((column) => {
        const cards = Array.isArray(column.cards) ? column.cards : [];
        return `
          <section class="planning-column">
            <header>
              <strong>${escapeHtml(column.label)}</strong>
              <span>${escapeHtml(cards.length)}건</span>
            </header>
            <p class="muted">${escapeHtml(column.description || "")}</p>
            <div class="planning-column-cards">
              ${cards.length ? cards.slice(0, 10).map(planningTaskCardHtml).join("") : '<div class="interaction-empty mini">비어 있음</div>'}
            </div>
          </section>
        `;
      })
      .join("");
    return `
      <div class="planning-room">
        ${planningSummaryHtml()}
        <section class="planning-parent-lane">
          <div class="planning-section-head">
            <div>
              <p class="interaction-kicker">Backlog / Parent Tasks</p>
              <h3>작업 방향과 부모 작업</h3>
            </div>
            <a class="button-link" href="${escapeHtml((planning.links || {}).parents || "/parents")}">부모 작업 전체 보기</a>
          </div>
          <div class="planning-parent-grid">${parentHtml}</div>
        </section>
        <section class="planning-board">
          <div class="planning-section-head">
            <div>
              <p class="interaction-kicker">Task Board</p>
              <h3>서브태스크 상태 보드</h3>
            </div>
            <a class="button-link" href="${escapeHtml((planning.links || {}).subtasks || "/subtasks")}">서브태스크 전체 보기</a>
          </div>
          <div class="planning-columns">${columnsHtml}</div>
        </section>
      </div>
    `;
  }

  function employeesHtml() {
    const employees = officeState.employees || [];
    if (!employees.length) {
      return '<div class="interaction-empty">아직 고용된 AI가 없습니다. 아래 카드에서 첫 번째 AI를 추가해보세요.</div>';
    }
    return employees
      .map((item) => {
        const badgeClass = item.registered ? "ok" : "warn";
        const roles = (item.roles || []).slice(0, 4).map((role) => `<span class="badge">${escapeHtml(role)}</span>`).join("");
        const sourceBadge = item.source === "custom" ? '<span class="badge ok">custom</span>' : '<span class="badge">built-in</span>';
        return `
          <article class="employee-card">
            <span class="employee-name">${escapeHtml(item.name)}</span>
            <p class="muted">${escapeHtml(truncate(item.model_label || item.notes || item.current_status, 120))}</p>
            <div class="badge-row">
              <span class="badge ${badgeClass}">${escapeHtml(item.current_status)}</span>
              <span class="badge">${escapeHtml(item.kind || "ai")}</span>
              ${sourceBadge}
              ${roles}
            </div>
          </article>
        `;
      })
      .join("");
  }

  function providerFormHtml() {
    return `
      <form id="provider-form" class="provider-form">
        <div>
          <span class="employee-name">새 AI 고용하기</span>
          <p class="muted">DeepSeek, 사내 모델, 로컬 CLI처럼 기본 목록에 없는 AI를 오피스 직원 후보로 등록합니다.</p>
        </div>
        <div class="provider-form-grid">
          <label>
            <span>Key</span>
            <input name="key" type="text" placeholder="deepseek" required>
          </label>
          <label>
            <span>Name</span>
            <input name="name" type="text" placeholder="DeepSeek">
          </label>
          <label>
            <span>Type</span>
            <select name="provider_type">
              <option value="openai_compatible">OpenAI-compatible API</option>
              <option value="custom_cli">Custom CLI</option>
              <option value="local_cli">Local CLI</option>
            </select>
          </label>
          <div class="provider-type-help" data-provider-type-help>API provider는 Model, API Key Env, Base URL이 필요합니다. Command는 사용하지 않습니다.</div>
          <label>
            <span>Model</span>
            <input name="model" type="text" placeholder="deepseek-chat, claude sonnet, llama3.2:3b">
          </label>
          <label data-provider-types="custom_cli local_cli">
            <span>Command</span>
            <input name="command" type="text" placeholder="deepseek-cli 또는 ollama">
          </label>
          <label data-provider-types="openai_compatible">
            <span>API Key Env</span>
            <input name="api_key_env" type="text" placeholder="DEEPSEEK_API_KEY">
          </label>
          <label data-provider-types="openai_compatible">
            <span>Base URL</span>
            <input name="base_url" type="text" placeholder="https://api.deepseek.com/v1">
          </label>
        </div>
        <label>
          <span>Notes</span>
          <textarea name="notes" rows="3" placeholder="예: 개인 API 키로 연결한 DeepSeek worker 후보"></textarea>
        </label>
        <div class="interaction-actions">
          <button type="submit">AI 고용 등록</button>
          <button type="button" class="secondary" data-office-panel="provider-guide">고용 Guide 보기</button>
          <a href="/settings">세부 설정 열기</a>
        </div>
        <div class="interaction-note">고용 단계에서는 AI와 연결 가능한지 확인하고 직원 목록에 등록합니다. 역할은 등록 후 각 책상에서 배정합니다.</div>
      </form>
    `;
  }

  function guideSections() {
    return [
      { key: "overview", label: "오피스란?", title: "AI Office는 무엇인가요?", description: "여러 AI를 직원처럼 고용하고, 역할을 배정하고, 작업 결과를 사람이 승인하는 운영 화면입니다." },
      { key: "setup", label: "초기 설정", title: "처음 빈 오피스를 설정하는 순서", description: "AI 직원, 역할, 외부 서비스 연결을 차례대로 준비합니다." },
      { key: "daily", label: "사용 흐름", title: "평소에는 이렇게 운영합니다", description: "서류함, 책상, 비서를 중심으로 일상 운영을 처리합니다." },
      { key: "ai_hiring", label: "AI 고용 예시", title: "AI를 고용하고 자리에 배정하기", description: "Claude, DeepSeek, Ollama 같은 AI를 등록하는 구체 예시입니다." },
      { key: "integrations", label: "연동 예시", title: "GitHub, Jira, Slack 연동은 무엇을 하나요?", description: "티켓, Pull Request, 알림을 오피스 업무 흐름과 연결합니다." },
      { key: "secretary", label: "비서 활용", title: "비서에게 맡길 수 있는 일", description: "오피스 상태 분석, 재작업 판단, 유지보수 패치 초안 생성을 제게 대화로 요청합니다." },
      { key: "troubleshooting", label: "문제 해결", title: "막혔을 때 먼저 확인할 것", description: "고용, 실행, PR, 알림이 기대와 다를 때 확인할 체크리스트입니다." },
    ];
  }

  function guideSectionHtml(sectionKey) {
    if (sectionKey === "setup") {
      return `
        <section class="guide-section">
          <h3>추천 초기 설정 순서</h3>
          <ol class="guide-steps">
            <li>Settings에서 Jira, GitHub, Slack, 기본 브랜치, 실행 주기를 확인합니다.</li>
            <li>서버랙을 클릭해 Claude, Codex, Gemini, DeepSeek, Ollama 등 사용할 AI를 등록합니다.</li>
            <li>각 역할 책상을 클릭해 Planner, Worker, PR Reviewer, Secretary 담당자를 배정합니다.</li>
            <li>관리 콘솔의 doctor 또는 run-once로 연결 상태를 점검합니다.</li>
            <li>작은 테스트 티켓 하나를 실행해 PR, Slack 알림, Request Task List 흐름을 확인합니다.</li>
          </ol>
        </section>
        <section class="guide-section">
          <h3>빈 오피스에서 특히 중요한 점</h3>
          <div class="guide-card-grid">
            <div class="guide-mini-card"><strong>고용</strong><span>AI와 통신할 수 있는지 확인하고 직원 목록에 등록하는 단계입니다.</span></div>
            <div class="guide-mini-card"><strong>자리 배정</strong><span>등록된 AI를 Planner, Worker, Reviewer, Secretary 같은 역할 책상에 앉히는 단계입니다.</span></div>
            <div class="guide-mini-card"><strong>실행 연결</strong><span>built-in provider는 바로 실행에 연결되고, 완전히 새로운 provider는 adapter가 추가로 필요할 수 있습니다.</span></div>
          </div>
        </section>
      `;
    }

    if (sectionKey === "daily") {
      return `
        <section class="guide-section">
          <h3>오피스 화면에서 보는 것</h3>
          <div class="guide-field-grid">
            <div><strong>책상 위 서류</strong><span>PR 검토, 민감 산출물 승인, 수동 조치, 제안 사항처럼 사람이 처리해야 하는 업무입니다.</span></div>
            <div><strong>직원 책상</strong><span>각 역할에 어떤 AI가 배정되어 있는지 확인하고 담당자를 바꿉니다.</span></div>
            <div><strong>서버랙</strong><span>새 AI를 고용하거나 현재 고용된 AI 목록을 확인합니다.</span></div>
            <div><strong>비서</strong><span>티켓 실패 원인 분석, 재작업 판단, 오케스트레이터 유지보수 초안 생성을 제게 대화로 요청합니다.</span></div>
          </div>
        </section>
        <section class="guide-section">
          <h3>하루 운영 루틴 예시</h3>
          <ol class="guide-steps">
            <li>오피스에 들어와 책상 위 서류 개수를 확인합니다.</li>
            <li>PR 검토 요청을 열어 변경 결과, 프리뷰, 리뷰 코멘트를 확인합니다.</li>
            <li>민감 산출물은 diff와 초안 내용을 확인한 뒤 승인하거나 대화로 수정 요청합니다.</li>
            <li>실패/blocked 항목은 비서에게 원인 분석과 해결 방향을 물어봅니다.</li>
            <li>복잡한 문제는 제게 유지보수 패치 초안을 만들게 하고, diff 검토 후 적용합니다.</li>
          </ol>
        </section>
      `;
    }

    if (sectionKey === "ai_hiring") {
      return `
        <section class="guide-section">
          <h3>무엇을 입력하나요?</h3>
          <p class="muted">
            서버랙의 고용 폼은 이 오피스가 호출하거나 관리할 AI 직원을 등록하는 곳입니다.
            빈 오피스에서는 Claude, DeepSeek, Ollama처럼 내가 가진 AI를 아래 값으로 한 명씩 추가하면 됩니다.
          </p>
          <div class="guide-field-grid">
            <div><strong>Key</strong><span>시스템 내부 ID입니다. 영문 소문자, 숫자, 하이픈/언더스코어만 사용합니다.</span></div>
            <div><strong>Name</strong><span>오피스 화면에 보일 직원 이름입니다.</span></div>
            <div><strong>Type</strong><span>API로 부르면 OpenAI-compatible, 터미널 명령이면 Custom CLI, Ollama류는 Local CLI입니다.</span></div>
            <div><strong>Model</strong><span>사용할 모델명입니다. CLI가 모델을 자체 관리하면 비워도 됩니다.</span></div>
            <div><strong>Command</strong><span>CLI provider일 때 실행 파일 이름입니다. 예: claude, codex, ollama.</span></div>
            <div><strong>API Key Env</strong><span>API 키 값을 직접 쓰지 말고 환경변수 이름만 씁니다. 예: DEEPSEEK_API_KEY.</span></div>
            <div><strong>Base URL</strong><span>OpenAI-compatible API 엔드포인트입니다. CLI provider는 비워도 됩니다.</span></div>
          </div>
        </section>

        <section class="guide-section">
          <h3>고용과 자리 배정의 분리</h3>
          <p class="muted">
            고용할 때 역할 능력치를 입력하지 않습니다. 고용은 Command나 API 설정으로 이 AI가 연결 가능한지 확인하는 단계입니다.
            고용 후에는 오피스의 Planner, Worker, PR Reviewer, Secretary 같은 각 책상을 클릭해서 사람처럼 자리를 배정합니다.
          </p>
          <dl class="guide-example">
            <div><dt>고용 단계</dt><dd>CLI 명령이 PATH에 있는지, API 환경변수와 Base URL이 준비됐는지 확인합니다.</dd></div>
            <div><dt>자리 배정 단계</dt><dd>오피스 화면에서 책상을 클릭하고, 고용된 AI를 해당 역할에 배정합니다.</dd></div>
            <div><dt>Worker 주의</dt><dd>Claude/Codex/Gemini 외 custom AI는 Worker 자리에 앉힐 수 있지만 실제 run-once 실행에는 adapter 연결이 더 필요할 수 있습니다.</dd></div>
          </dl>
        </section>

        <section class="guide-section">
          <h3>Claude Code를 기존 worker처럼 고용하기</h3>
          <p class="muted">
            로컬 터미널에서 이미 <code>claude</code> 명령이 동작한다면 아래처럼 입력합니다.
            빈 오피스 모드에서는 built-in Claude를 다시 고용하는 의미로 <code>claude</code> key를 사용할 수 있습니다.
          </p>
          <dl class="guide-example">
            <div><dt>Key</dt><dd>claude</dd></div>
            <div><dt>Name</dt><dd>Claude</dd></div>
            <div><dt>Type</dt><dd>Custom CLI</dd></div>
            <div><dt>Model</dt><dd>sonnet 또는 opus 등 현재 Claude CLI 설정과 맞는 값</dd></div>
            <div><dt>Command</dt><dd>claude</dd></div>
            <div><dt>API Key Env</dt><dd>비워둠</dd></div>
            <div><dt>Base URL</dt><dd>비워둠</dd></div>
            <div><dt>Notes</dt><dd>로컬 Claude Code CLI를 worker/비서 후보로 사용</dd></div>
          </dl>
        </section>

        <section class="guide-section">
          <h3>DeepSeek 같은 OpenAI-compatible API</h3>
          <dl class="guide-example">
            <div><dt>Key</dt><dd>deepseek</dd></div>
            <div><dt>Name</dt><dd>DeepSeek</dd></div>
            <div><dt>Type</dt><dd>OpenAI-compatible API</dd></div>
            <div><dt>Model</dt><dd>deepseek-chat</dd></div>
            <div><dt>Command</dt><dd>비워둠</dd></div>
            <div><dt>API Key Env</dt><dd>DEEPSEEK_API_KEY</dd></div>
            <div><dt>Base URL</dt><dd>https://api.deepseek.com/v1</dd></div>
            <div><dt>Notes</dt><dd>개인 API 키로 연결한 DeepSeek 후보</dd></div>
          </dl>
          <p class="interaction-note">실제 API 키 값은 폼에 쓰지 말고, GUI를 실행하는 쉘의 환경변수에 설정해야 합니다.</p>
        </section>

        <section class="guide-section">
          <h3>Ollama 로컬 모델</h3>
          <dl class="guide-example">
            <div><dt>Key</dt><dd>local-llama</dd></div>
            <div><dt>Name</dt><dd>Local Llama</dd></div>
            <div><dt>Type</dt><dd>Local CLI</dd></div>
            <div><dt>Model</dt><dd>llama3.2:3b</dd></div>
            <div><dt>Command</dt><dd>ollama</dd></div>
            <div><dt>API Key Env</dt><dd>비워둠</dd></div>
            <div><dt>Base URL</dt><dd>비워둠</dd></div>
            <div><dt>Notes</dt><dd>로컬 LLM 보조/비서 후보</dd></div>
          </dl>
        </section>
      `;
    }

    if (sectionKey === "integrations") {
      return `
        <section class="guide-section">
          <h3>연동이 맡는 역할</h3>
          <div class="guide-field-grid">
            <div><strong>Jira</strong><span>부모 티켓과 서브태스크를 읽고, 상태 전환과 blocked-by 의존성을 관리합니다.</span></div>
            <div><strong>GitHub</strong><span>작업 브랜치, Pull Request, merge 가능 여부, 리뷰 요청을 오피스 서류함으로 가져옵니다.</span></div>
            <div><strong>Slack</strong><span>오케스트레이터 시작, 수동 승인 필요, 작업 요약 같은 운영 알림을 보냅니다.</span></div>
            <div><strong>로컬 작업공간</strong><span>에이전트용 reference workspace와 worktree를 사용해 사용자 작업공간을 보호합니다.</span></div>
          </div>
        </section>
        <section class="guide-section">
          <h3>GitHub 연동 예시</h3>
          <ol class="guide-steps">
            <li>Settings에서 연결된 repository와 default branch가 맞는지 확인합니다.</li>
            <li>GitHub CLI 또는 token이 PR 조회/브랜치 push 권한을 갖고 있는지 확인합니다.</li>
            <li>작업 완료 후 PR이 생기면 책상 위 서류의 PR 검토 요청에 나타납니다.</li>
            <li>default branch와 충돌하면 완료로 보지 않고 재작업 큐에 들어가야 합니다.</li>
          </ol>
        </section>
        <section class="guide-section">
          <h3>Slack 알림 기준</h3>
          <p class="muted">
            Slack은 모든 내부 이벤트를 다 보내기보다, 오케스트레이터 시작/종료 요약과 사람이 승인해야 하는 일 중심으로 알려주는 것이 목표입니다.
            조용한 자동화와 놓치면 안 되는 운영 알림 사이의 균형을 맞춥니다.
          </p>
        </section>
      `;
    }

    if (sectionKey === "secretary") {
      return `
        <section class="guide-section">
          <h3>비서에게 시킬 수 있는 일</h3>
          <div class="guide-field-grid">
            <div><strong>상태 요약</strong><span>현재 막힌 티켓, PR 검토 대기, 수동 승인 항목을 설명합니다.</span></div>
            <div><strong>원인 분석</strong><span>예: “TASK-55 실패 원인을 분석하고 해결 방향을 제안해줘”처럼 물을 수 있습니다.</span></div>
            <div><strong>안전 작업</strong><span>명확한 재작업 큐 등록, stale running 복구, preview 시작/중지 같은 whitelist 작업을 수행합니다.</span></div>
            <div><strong>유지보수 초안</strong><span>오케스트레이터 코드 변경이 필요한 경우 먼저 말로 제안하고, 승인 후 패치 초안을 만듭니다.</span></div>
          </div>
        </section>
        <section class="guide-section">
          <h3>유지보수 패치 흐름</h3>
          <ol class="guide-steps">
            <li>사용자가 비서에게 문제를 설명합니다.</li>
            <li>비서는 원인을 분석하고 “이렇게 변경하면 해결할 수 있습니다”라고 제안합니다.</li>
            <li>사용자가 “그렇게 변경해주십시오”라고 승인하면 별도 작업공간에서 패치 초안이 만들어집니다.</li>
            <li>오피스 서류함의 유지보수 패치 승인 영역에서 diff와 검증 결과를 보고 적용 여부를 결정합니다.</li>
          </ol>
          <p class="interaction-note">제가 초안을 만들었다고 해서 실제 오케스트레이터 코드에 바로 적용된 것은 아닙니다.</p>
        </section>
      `;
    }

    if (sectionKey === "troubleshooting") {
      return `
        <section class="guide-section">
          <h3>증상별 빠른 확인</h3>
          <dl class="guide-example">
            <div><dt>AI 고용 실패</dt><dd>Command가 PATH에 있는지, API Key Env가 실제 환경변수로 설정되어 있는지 확인합니다.</dd></div>
            <div><dt>역할 배정 후 실행 안 됨</dt><dd>고용은 되었지만 해당 provider adapter가 worker 실행 경로에 연결되어 있는지 확인합니다.</dd></div>
            <div><dt>PR이 안 보임</dt><dd>GitHub 인증, repository, base branch, 열린 PR 상태를 확인합니다.</dd></div>
            <div><dt>Slack이 안 옴</dt><dd>Slack webhook/env 설정과 “사람 승인 필요 시 알림” 정책에 걸리는 이벤트인지 확인합니다.</dd></div>
            <div><dt>계속 blocked</dt><dd>선행 티켓이 실제로 병합됐는지, Jira 상태와 GitHub merge 상태가 동기화됐는지 확인합니다.</dd></div>
            <div><dt>프리뷰가 이상함</dt><dd>해당 작업이 화면 변화 작업인지, preview_supported 판정과 빌드 명령이 맞는지 확인합니다.</dd></div>
          </dl>
        </section>
        <section class="guide-section">
          <h3>그래도 모르겠다면</h3>
          <p class="muted">
            비서에게 “현재 오피스에서 막힌 항목을 우선순위로 정리하고, 내가 지금 해야 할 일을 알려줘”라고 요청해보세요.
            제가 바로 해결할 수 없는 코드 변경은 유지보수 패치 초안으로 전환됩니다.
          </p>
        </section>
      `;
    }

    return `
      <section class="guide-hero">
        <p class="guide-kicker">AI Office Town</p>
        <h3>오케스트레이터를 “관리자의 사무실”처럼 다루기 위한 화면입니다.</h3>
        <p>
          이 시스템은 사람이 모든 작업을 직접 수행하기보다, 여러 AI에게 계획, 작업, 리뷰, 조사, 운영 보조 역할을 나누어 맡기고
          사람은 승인과 방향성 판단에 집중하도록 돕는 오케스트레이션 UI입니다.
        </p>
      </section>
      <section class="guide-section">
        <h3>핵심 비유</h3>
        <div class="guide-card-grid">
          <div class="guide-mini-card"><strong>AI 직원</strong><span>Claude, Codex, Gemini, Local LLM처럼 실제 작업을 맡을 수 있는 도구입니다.</span></div>
          <div class="guide-mini-card"><strong>책상</strong><span>Planner, Worker, Reviewer, Secretary 같은 역할 자리입니다.</span></div>
          <div class="guide-mini-card"><strong>서류</strong><span>사람이 확인해야 하는 PR, 승인 요청, 제안, 실패 항목입니다.</span></div>
          <div class="guide-mini-card"><strong>비서</strong><span>오피스 전체 상태를 보고 문제를 분석하거나 유지보수 초안을 준비하는 운영 보조자입니다.</span></div>
        </div>
      </section>
      <section class="guide-section">
        <h3>처음이라면 이 순서로 읽어보세요</h3>
        <ol class="guide-steps">
          <li>초기 설정에서 빈 오피스를 준비합니다.</li>
          <li>AI 고용 예시를 보고 가진 AI를 한 명씩 등록합니다.</li>
          <li>직원 책상에서 각 AI를 역할에 배정합니다.</li>
          <li>연동 예시에서 GitHub, Jira, Slack이 어떤 흐름에 쓰이는지 확인합니다.</li>
          <li>사용 흐름과 비서 활용을 보며 실제 운영 루틴을 익힙니다.</li>
        </ol>
      </section>
    `;
  }

  function guidePanelHtml(activeKey) {
    const sections = guideSections();
    const active = sections.find((section) => section.key === activeKey) || sections[0];
    const tabs = sections
      .map((section) => {
        const activeClass = section.key === active.key ? "active" : "";
        return `<button type="button" class="guide-tab ${activeClass}" data-guide-section="${escapeHtml(section.key)}">${escapeHtml(section.label)}</button>`;
      })
      .join("");
    return `
      <div class="guide-panel guide-layout">
        <aside class="guide-rail" aria-label="Guide sections">${tabs}</aside>
        <div class="guide-detail">
          <header class="guide-detail-head">
            <p class="guide-kicker">Guide</p>
            <h3>${escapeHtml(active.title)}</h3>
            <p>${escapeHtml(active.description)}</p>
          </header>
          ${guideSectionHtml(active.key)}
        </div>
      </div>
    `;
  }

  function providerGuideHtml() {
    return `
      ${guidePanelHtml("ai_hiring")}
    `;
  }

  function roleOptionsHtml(role, employees, selectedKey, includeEmpty, excludeKey) {
    const selected = String(selectedKey || "");
    const excluded = String(excludeKey || "");
    const options = [];
    if (includeEmpty) {
      options.push(`<option value="" ${selected ? "" : "selected"}>없음</option>`);
    }
    (role.allowed_employee_keys || [])
      .filter((key) => !excluded || key !== excluded)
      .forEach((key) => {
        const employee = employees.find((item) => item.key === key) || { name: key };
        const selectedAttr = key === selected ? "selected" : "";
        options.push(`<option value="${escapeHtml(key)}" ${selectedAttr}>${escapeHtml(employee.name || key)}</option>`);
      });
    return options.join("");
  }

  function roleAssignmentSelectsHtml(role, employees) {
    const primaryOptions = roleOptionsHtml(role, employees, role.employee_key, false, "");
    const fallbackOptions = roleOptionsHtml(role, employees, role.fallback_employee_key || "", true, role.employee_key || "");
    const primarySelect = primaryOptions
      ? `<select data-role-key="${escapeHtml(role.key)}" data-role-assignment="primary">${primaryOptions}</select>`
      : '<select disabled><option>배정 가능한 AI 없음</option></select>';
    const fallbackSelect = fallbackOptions
      ? `<select data-role-fallback-key="${escapeHtml(role.key)}" data-role-assignment="fallback">${fallbackOptions}</select>`
      : '<select disabled><option>유사시 담당 없음</option></select>';
    return `
      <div class="role-assignment-controls">
        <label>
          <span class="muted">담당 직원</span>
          ${primarySelect}
        </label>
        <label>
          <span class="muted">유사시 담당 직원</span>
          ${fallbackSelect}
        </label>
      </div>
    `;
  }

  function roleAssignmentHtml(roleKey) {
    const role = roleByKey(roleKey);
    const employees = officeState.employees || [];
    if (!role.key) {
      return '<div class="interaction-empty">역할 정보를 찾지 못했습니다.</div>';
    }
    return `
      <div class="role-row">
        <div>
          <span class="role-name">${escapeHtml(role.name)} · ${escapeHtml(role.employee_name)}</span>
          <p class="muted">${escapeHtml(role.description)}</p>
          <div class="badge-row">
            ${role.runtime_bound ? '<span class="badge ok">runtime linked</span>' : '<span class="badge">stored</span>'}
            <span class="badge">${escapeHtml(role.key)}</span>
            ${role.fallback_employee_key ? `<span class="badge warn">fallback ${escapeHtml(role.fallback_employee_name || role.fallback_employee_key)}</span>` : ""}
          </div>
          ${role.runtime_note ? `<p class="muted">${escapeHtml(role.runtime_note)}</p>` : ""}
        </div>
        ${roleAssignmentSelectsHtml(role, employees)}
      </div>
      <div class="interaction-note">책상 담당자와 유사시 담당자를 바꾸면 역할 배정이 저장됩니다. Worker 책상은 실제 worker provider fallback 우선순위에도 반영됩니다.</div>
      <div class="interaction-actions">
        <a href="/settings">세부 설정</a>
      </div>
    `;
  }

  function showRequestsPanel() {
    const count = (officeState.requests || {}).total_count || 0;
    openInteraction(
      "Director Desk",
      `책상 위 서류 ${count}건`,
      requestCategoryPanelHtml(activeRequestCategory),
      { full: true }
    );
  }

  function openPlanningPage() {
    window.location.href = "/planning";
  }

  function showPlanningPanel() {
    openPlanningPage();
  }

  function showSecretaryPanel() {
    if (!interactionPanel || !interactionContent || !secretaryDock) return;
    clearInteractionDock();
    interactionPanel.classList.remove("office-interaction-panel-wide");
    interactionPanel.classList.add("office-interaction-panel-full");
    interactionPanel.dataset.panelType = "secretary";
    interactionPanel.dataset.panelKey = "";
    if (interactionKicker) interactionKicker.textContent = "Secretary NPC";
    if (interactionTitle) interactionTitle.textContent = "비서에게 지시하기";
    interactionContent.innerHTML = "";
    secretaryDock.hidden = false;
    interactionContent.appendChild(secretaryDock);
    interactionPanel.hidden = false;
    if (secretaryInput) secretaryInput.focus();
  }

  function showRolePanel(roleKey) {
    const role = roleByKey(roleKey);
    openInteraction("Employee Desk", role.name ? `${role.name} 책상` : "직원 책상", roleAssignmentHtml(roleKey), {
      panelType: "role",
      panelKey: roleKey,
    });
  }

  function showEmployeesPanel() {
    openInteraction(
      "Server Rack",
      "고용 가능 AI 직원",
      `
        <div class="interaction-grid">${employeesHtml()}</div>
        ${providerFormHtml()}
      `
    );
    updateProviderFormFields(currentProviderForm());
  }

  function showOfficeGuidePanel(options) {
    const shouldReturnToProviderForm = Boolean(options && options.returnToProviderForm);
    if (!options || !options.preserveReturnState) {
      guideReturnState = shouldReturnToProviderForm
        ? { panel: "employees", providerFormValues: captureProviderFormValues() || {} }
        : null;
    }
    const sectionKey = (options && options.initialSection) || "overview";
    openInteraction("Guide", "AI Office Guide", guidePanelHtml(sectionKey), { preserveGuideReturn: true });
    if (interactionPanel) interactionPanel.classList.add("office-interaction-panel-wide");
  }

  function showProviderGuidePanel(options) {
    showOfficeGuidePanel({ ...(options || {}), initialSection: "ai_hiring" });
  }

  function showStatusPanel() {
    const metrics = officeState.metrics || {};
    const run = (officeState.run || {}).active;
    openInteraction(
      "Status Board",
      "오피스 운영 현황",
      `
        <div class="metric-list">
          <div class="metric-row"><span>실행 상태</span><strong>${escapeHtml(run ? `run #${run.run_id}` : "idle")}</strong></div>
          <div class="metric-row"><span>요청 서류</span><strong>${escapeHtml(metrics.request_tasks || 0)}</strong></div>
          <div class="metric-row"><span>PR 검토</span><strong>${escapeHtml(metrics.pr_review_backlog || 0)}</strong></div>
          <div class="metric-row"><span>Stale Running</span><strong>${escapeHtml(metrics.stale_running || 0)}</strong></div>
          <div class="metric-row"><span>Parents</span><strong>${escapeHtml(metrics.parents || 0)}</strong></div>
          <div class="metric-row"><span>Subtasks</span><strong>${escapeHtml(metrics.subtasks || 0)}</strong></div>
        </div>
        <div class="interaction-actions">
          <a href="/dashboard">상세 콘솔</a>
          <a href="/runs">Run History</a>
        </div>
      `
    );
  }

  function handleHotspot(hotspot) {
    if (!hotspot) return;
    if (hotspot.type === "requests") {
      showRequestsPanel();
    } else if (hotspot.type === "planning") {
      showPlanningPanel();
    } else if (hotspot.type === "secretary") {
      showSecretaryPanel();
    } else if (hotspot.type === "role") {
      showRolePanel(hotspot.payload.roleKey);
    } else if (hotspot.type === "employees") {
      showEmployeesPanel();
    } else if (hotspot.type === "status") {
      showStatusPanel();
    }
  }

  function renderSummary() {
    const metrics = officeState.metrics || {};
    if (generatedAt) {
      generatedAt.textContent = officeState.generated_at
        ? `최근 갱신: ${officeState.generated_at} · ${officeState.display_timezone_label || ""}`
        : "상태를 불러오지 못했습니다.";
    }
    if (summaryEl) {
      const rows = [
        ["요청 서류", metrics.request_tasks || 0],
        ["PR 검토", metrics.pr_review_backlog || 0],
        ["Stale Running", metrics.stale_running || 0],
        ["Parents", metrics.parents || 0],
        ["Subtasks", metrics.subtasks || 0],
      ];
      summaryEl.innerHTML = rows
        .map((row) => `<div class="metric-row"><span>${escapeHtml(row[0])}</span><strong>${escapeHtml(row[1])}</strong></div>`)
        .join("");
    }
  }

  function renderEmployees() {
    const employees = officeState.employees || [];
    if (employeeCountEl) {
      const registered = employees.filter((item) => item.registered).length;
      employeeCountEl.textContent = `${registered}/${employees.length} registered`;
    }
    if (!employeesEl) return;
    employeesEl.innerHTML = employees
      .map((item) => {
        const badgeClass = item.registered ? "ok" : "warn";
        const roles = (item.roles || []).slice(0, 3).map((role) => `<span class="badge">${escapeHtml(role)}</span>`).join("");
        const sourceBadge = item.source === "custom" ? '<span class="badge ok">custom</span>' : '<span class="badge">built-in</span>';
        return `
          <div class="employee-card">
            <span class="employee-name">${escapeHtml(item.name)}</span>
            <p class="muted">${escapeHtml(truncate(item.model_label || item.current_status, 80))}</p>
            <div class="badge-row">
              <span class="badge ${badgeClass}">${escapeHtml(item.current_status)}</span>
              <span class="badge">${escapeHtml(item.kind || "ai")}</span>
              ${sourceBadge}
              ${roles}
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderRoles() {
    const roles = officeState.roles || [];
    const employees = officeState.employees || [];
    if (!rolesEl) return;
    rolesEl.innerHTML = roles
      .map((role) => {
        const runtime = role.runtime_bound ? '<span class="badge ok">runtime linked</span>' : '<span class="badge">stored</span>';
        return `
          <div class="role-row">
            <div>
              <span class="role-name">${escapeHtml(role.name)} · ${escapeHtml(role.employee_name)}</span>
              <p class="muted">${escapeHtml(role.description)}</p>
              <div class="badge-row">
                ${runtime}
                ${role.fallback_employee_key ? `<span class="badge warn">fallback ${escapeHtml(role.fallback_employee_name || role.fallback_employee_key)}</span>` : ""}
              </div>
              ${role.runtime_note ? `<p class="muted">${escapeHtml(role.runtime_note)}</p>` : ""}
            </div>
            ${roleAssignmentSelectsHtml(role, employees)}
          </div>
        `;
      })
      .join("");
    rolesEl.querySelectorAll("select[data-role-key], select[data-role-fallback-key]").forEach((select) => {
      select.addEventListener("change", async () => {
        const roleKey = select.getAttribute("data-role-key") || select.getAttribute("data-role-fallback-key");
        const row = select.closest(".role-row");
        const primary = row ? row.querySelector(`select[data-role-key="${roleKey}"]`) : null;
        const fallback = row ? row.querySelector(`select[data-role-fallback-key="${roleKey}"]`) : null;
        await assignRole(roleKey, primary ? primary.value : "", fallback ? fallback.value : "");
      });
    });
  }

  function renderRequests() {
    const cards = ((officeState.requests || {}).cards || []).slice(0, 12);
    if (!requestsEl) return;
    if (!cards.length) {
      requestsEl.innerHTML = '<div class="request-card"><span class="request-title">대기 서류 없음</span><p class="muted">지금은 사람이 처리해야 할 요청이 없습니다.</p></div>';
      return;
    }
    requestsEl.innerHTML = cards
      .map((card) => {
        const urgencyClass = card.urgency === "high" ? "danger" : card.urgency === "medium" ? "warn" : "";
        return `
          <div class="request-card">
            <div>
              <span class="request-title">${escapeHtml(card.title || card.key)}</span>
              <p class="muted">${escapeHtml(truncate(card.detail || card.status, 140))}</p>
            </div>
            <div class="badge-row">
              <span class="badge ${urgencyClass}">${escapeHtml(card.label)}</span>
              <span class="badge">${escapeHtml(card.key)}</span>
              ${card.status ? `<span class="badge">${escapeHtml(card.status)}</span>` : ""}
            </div>
            <a href="${escapeHtml(card.href || "/requests")}">처리하기</a>
          </div>
        `;
      })
      .join("");
  }

  function renderSecretaryAutonomyControls() {
    if (!secretaryAutonomySelect) return;
    const current = ((officeState.secretary || {}).autonomy || "draft");
    if (secretaryAutonomySelect.value !== current) {
      secretaryAutonomySelect.value = current;
    }
    if (secretaryAutonomyNote) {
      secretaryAutonomyNote.textContent = secretaryAutonomyNotes[current] || "비서 권한 설정을 확인할 수 없습니다.";
    }
  }

  function renderSecretaryProfileControls() {
    if (!secretaryProfileSelect) return;
    const secretary = officeState.secretary || {};
    const current = secretary.profile || "advanced";
    if (secretaryProfileSelect.value !== current) {
      secretaryProfileSelect.value = current;
    }
    if (secretaryProfileNote) {
      const effectiveModel = secretary.effective_model || "Codex CLI 기본 모델";
      const effectiveEffort = secretary.effective_reasoning_effort || "";
      const note = secretaryProfileNotes[current] || "비서 모델 프로필 설정을 확인할 수 없습니다.";
      secretaryProfileNote.textContent = `${note} 현재: ${effectiveModel} / ${effectiveEffort}`;
    }
  }

  function isActiveRolePanel(roleKey) {
    return Boolean(
      interactionPanel &&
        !interactionPanel.hidden &&
        interactionPanel.dataset.panelType === "role" &&
        interactionPanel.dataset.panelKey === roleKey
    );
  }

  async function assignRole(roleKey, employeeKey, fallbackEmployeeKey) {
    const startedFromRolePanel = isActiveRolePanel(roleKey);
    const fallbackText = fallbackEmployeeKey ? `, 유사시 ${fallbackEmployeeKey}` : "";
    showOfficeNotice(`${roleKey} 역할 배정을 저장하는 중입니다${fallbackText}.`);
    try {
      const response = await fetch("/api/office/employees/assignments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          role_key: roleKey,
          employee_key: employeeKey,
          fallback_employee_key: fallbackEmployeeKey || "",
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "role assignment failed");
      officeState = payload;
      renderAll();
      showOfficeNotice("역할 배정을 저장했습니다.");
      if (startedFromRolePanel && isActiveRolePanel(roleKey)) {
        showRolePanel(roleKey);
      }
    } catch (error) {
      showOfficeNotice(error.message || String(error), "error");
      renderRoles();
    }
  }

  async function registerProvider(form) {
    const formData = new FormData(form);
    const payload = {};
    formData.forEach((value, key) => {
      payload[key] = String(value || "").trim();
    });
    showOfficeNotice(`${payload.name || payload.key} AI 고용 등록을 저장하는 중입니다.`);
    try {
      const response = await fetch("/api/office/providers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "provider registration failed");
      officeState = body;
      renderAll();
      showOfficeNotice("새 AI 직원을 등록했습니다. 서버랙과 역할 책상에서 확인할 수 있습니다.");
      showEmployeesPanel();
    } catch (error) {
      showOfficeNotice(error.message || String(error), "error");
    }
  }

  async function updateSecretaryAutonomy(mode) {
    const previous = ((officeState.secretary || {}).autonomy || "draft");
    let confirmed = false;
    if (mode === "auto_apply") {
      confirmed = window.confirm(
        "비서 권한을 자동 적용(auto_apply)으로 올리겠습니까?\n\n" +
          "이 모드에서는 제가 만든 유지보수 패치가 검증을 통과하면 사람의 최종 승인 없이 원본 오케스트레이터 코드에 적용됩니다."
      );
      if (!confirmed) {
        if (secretaryAutonomySelect) secretaryAutonomySelect.value = previous;
        return;
      }
    }
    if (secretaryAutonomySelect) secretaryAutonomySelect.disabled = true;
    try {
      const response = await fetch("/api/office/secretary/autonomy", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, confirmed }),
      });
      const payload = await response.json();
      if (!response.ok) {
        const serverMessage = payload.error || payload.detail || "";
        if (response.status === 404) {
          throw new Error(
            "비서 권한 변경 API를 찾지 못했습니다. GUI 서버가 이전 코드로 실행 중일 가능성이 큽니다. GUI를 재시작한 뒤 다시 시도해 주세요."
          );
        }
        throw new Error(serverMessage || "secretary autonomy update failed");
      }
      if (payload.state) {
        officeState = payload.state;
        renderAll();
      }
      showOfficeNotice(payload.message || "비서 권한을 변경했습니다.");
    } catch (error) {
      if (secretaryAutonomySelect) secretaryAutonomySelect.value = previous;
      showOfficeNotice(error.message || String(error), "error");
      renderSecretaryAutonomyControls();
    } finally {
      if (secretaryAutonomySelect) secretaryAutonomySelect.disabled = false;
    }
  }

  async function updateSecretaryProfile(profile) {
    const previous = ((officeState.secretary || {}).profile || "advanced");
    if (secretaryProfileSelect) secretaryProfileSelect.disabled = true;
    try {
      const response = await fetch("/api/office/secretary/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile }),
      });
      const payload = await response.json();
      if (!response.ok) {
        const serverMessage = payload.error || payload.detail || "";
        if (response.status === 404) {
          throw new Error(
            "비서 모델 프로필 변경 API를 찾지 못했습니다. GUI 서버가 이전 코드로 실행 중일 가능성이 큽니다. GUI를 재시작한 뒤 다시 시도해 주세요."
          );
        }
        throw new Error(serverMessage || "secretary profile update failed");
      }
      if (payload.state) {
        officeState = payload.state;
        renderAll();
      }
      showOfficeNotice(payload.message || "비서 모델 프로필을 변경했습니다.");
    } catch (error) {
      if (secretaryProfileSelect) secretaryProfileSelect.value = previous;
      showOfficeNotice(error.message || String(error), "error");
      renderSecretaryProfileControls();
    } finally {
      if (secretaryProfileSelect) secretaryProfileSelect.disabled = false;
    }
  }

  function renderAll() {
    renderSummary();
    renderEmployees();
    renderRoles();
    renderRequests();
    renderSecretaryAutonomyControls();
    renderSecretaryProfileControls();
  }

  async function refreshState() {
    if (refreshInFlight) return;
    refreshInFlight = true;
    try {
      const response = await fetch("/api/office/state", { headers: { Accept: "application/json" } });
      if (!response.ok) return;
      officeState = await response.json();
      renderAll();
      hydrateSecretaryTranscriptFromServer();
    } catch (_error) {
      // Keep the last known state visible if polling fails.
    } finally {
      refreshInFlight = false;
    }
  }

  async function waitForGuiRestartAndReload(delayMs) {
    const initialDelay = Math.max(1200, Number(delayMs) || 0);
    await new Promise((resolve) => window.setTimeout(resolve, initialDelay));
    for (let attempt = 0; attempt < 20; attempt += 1) {
      try {
        const response = await fetch(`/api/office/state?restart_probe=${Date.now()}`, {
          cache: "no-store",
          headers: { Accept: "application/json" },
        });
        if (response.ok) {
          window.location.reload();
          return;
        }
      } catch (_error) {
        // The GUI process is expected to be briefly unavailable while exec reloads it.
      }
      await new Promise((resolve) => window.setTimeout(resolve, 600));
    }
    showOfficeNotice("GUI 재시작 후 자동 재연결을 확인하지 못했습니다. 브라우저 새로고침을 한 번 눌러주세요.", "error");
  }

  function handleRestartPayload(payload) {
    const restart = payload && payload.restart ? payload.restart : null;
    if (!restart || (!restart.scheduled && !restart.already_scheduled)) return;
    const delaySeconds = Number(restart.delay_seconds || 0.75);
    waitForGuiRestartAndReload((delaySeconds + 0.8) * 1000);
  }

  async function requestGuiRestart(reason) {
    const confirmed = window.confirm(
      "GUI 서버를 재시작합니다.\n\n현재 오피스 화면이 잠깐 끊겼다가 새 코드로 다시 열립니다. 계속할까요?"
    );
    if (!confirmed) return;
    if (officeRestartButton) officeRestartButton.disabled = true;
    try {
      const response = await fetch("/api/office/restart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: reason || "오피스 상단 버튼으로 GUI 재시작을 요청했습니다." }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "GUI restart request failed");
      showOfficeNotice(payload.message || "GUI 서버 재시작을 예약했습니다.");
      handleRestartPayload(payload);
    } catch (error) {
      showOfficeNotice(error.message || String(error), "error");
      if (officeRestartButton) officeRestartButton.disabled = false;
    }
  }

  function appendSecretaryMessage(role, message, command, link, links, options) {
    if (!secretaryLog) return null;
    const shouldPersist = !options || options.persist !== false;
    const node = document.createElement("div");
    node.className = `secretary-message ${role}`;
    const label = role === "user" ? "You" : role === "error" ? "Error" : "Secretary";
    node.innerHTML = `<span class="message-role">${escapeHtml(label)}</span><div>${formatMessageHtml(message)}</div>`;
    if (command && command.id) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = `${command.label || command.id} 확인 실행`;
      button.addEventListener("click", async () => {
        button.disabled = true;
        await confirmCommand(command.id);
      });
      node.appendChild(document.createElement("br"));
      node.appendChild(button);
    }
    if (link) {
      const anchor = document.createElement("a");
      anchor.className = "button-link";
      anchor.href = link;
      anchor.textContent = "관련 화면 열기";
      node.appendChild(document.createElement("br"));
      node.appendChild(anchor);
    }
    if (Array.isArray(links) && links.length) {
      links.forEach((item) => {
        if (!item || !item.href) return;
        const anchor = document.createElement("a");
        anchor.className = "button-link";
        anchor.href = item.href;
        anchor.textContent = item.label || item.href;
        node.appendChild(document.createElement("br"));
        node.appendChild(anchor);
      });
    }
    secretaryLog.appendChild(node);
    secretaryLog.scrollTop = secretaryLog.scrollHeight;
    if (shouldPersist) {
      persistSecretaryMessage({ role, message, command, link, links });
    }
    return node;
  }

  function updateSecretaryMessage(node, role, message, command, link, links, options) {
    if (!node) return appendSecretaryMessage(role, message, command, link, links, options);
    const shouldPersist = !options || options.persist !== false;
    node.className = `secretary-message ${role}`;
    const label = role === "user" ? "You" : role === "error" ? "Error" : "Secretary";
    node.innerHTML = `<span class="message-role">${escapeHtml(label)}</span><div>${formatMessageHtml(message)}</div>`;
    if (command && command.id) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = `${command.label || command.id} 확인 실행`;
      button.addEventListener("click", async () => {
        button.disabled = true;
        await confirmCommand(command.id);
      });
      node.appendChild(document.createElement("br"));
      node.appendChild(button);
    }
    if (link) {
      const anchor = document.createElement("a");
      anchor.className = "button-link";
      anchor.href = link;
      anchor.textContent = "관련 화면 열기";
      node.appendChild(document.createElement("br"));
      node.appendChild(anchor);
    }
    if (Array.isArray(links) && links.length) {
      links.forEach((item) => {
        if (!item || !item.href) return;
        const anchor = document.createElement("a");
        anchor.className = "button-link";
        anchor.href = item.href;
        anchor.textContent = item.label || item.href;
        node.appendChild(document.createElement("br"));
        node.appendChild(anchor);
      });
    }
    if (secretaryLog) secretaryLog.scrollTop = secretaryLog.scrollHeight;
    if (shouldPersist) {
      persistSecretaryMessage({ role, message, command, link, links });
    }
    return node;
  }

  function setSecretaryBusy(isBusy) {
    secretaryRequestInFlight = Boolean(isBusy);
    if (secretaryInput) {
      secretaryInput.disabled = secretaryRequestInFlight;
      secretaryInput.placeholder = secretaryRequestInFlight
        ? "제가 고민중입니다..."
        : "예: TASK-34 재작업 시켜줘\nShift+Enter로 줄바꿈, Enter로 전달";
    }
    if (secretaryForm) {
      const submitButton = secretaryForm.querySelector('button[type="submit"]');
      if (submitButton) {
        submitButton.disabled = secretaryRequestInFlight;
        submitButton.textContent = secretaryRequestInFlight ? "처리중..." : "전달";
      }
    }
  }

  function renderSecretaryTranscript(items) {
    if (!secretaryLog) return;
    const normalized = saveSecretaryTranscript(items || [], { skipServer: true });
    secretaryLog.innerHTML = "";
    normalized.forEach((item) => {
      appendSecretaryMessage(item.role, item.message, item.command, item.link, item.links, { persist: false });
    });
  }

  function initializeSecretaryTranscript() {
    const transcript = loadSecretaryTranscript();
    if (transcript.length) {
      renderSecretaryTranscript(transcript);
    } else {
      renderSecretaryTranscript([
        {
          role: "assistant",
          message: secretaryGreeting,
          created_at: new Date().toISOString(),
        },
      ]);
    }
    hydrateSecretaryTranscriptFromServer();
  }

  async function hydrateSecretaryTranscriptFromServer() {
    if (secretaryTranscriptHydrateInFlight) return;
    secretaryTranscriptHydrateInFlight = true;
    const serverTranscript = await loadSecretaryTranscriptFromServer();
    const localTranscript = loadSecretaryTranscript();
    try {
      const merged = mergeSecretaryTranscripts(localTranscript, serverTranscript);
      if (!secretaryTranscriptsEqual(merged, localTranscript)) {
        renderSecretaryTranscript(merged);
      }
      if (!serverTranscript.length && localTranscript.length) {
        scheduleSecretaryTranscriptSync(localTranscript);
      }
    } finally {
      secretaryTranscriptHydrateInFlight = false;
    }
  }

  async function resetSecretaryTranscript() {
    saveSecretaryTranscript([], { skipServer: true });
    try {
      await fetch("/api/office/secretary/session", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
      });
    } catch (_error) {
      // The local reset should still happen even when the server is temporarily unavailable.
    }
    renderSecretaryTranscript([]);
    appendSecretaryMessage(
      "assistant",
      "대화 세션을 초기화했습니다. 새 지시를 주시면 현재 오피스 상태를 기준으로 다시 도와드리겠습니다."
    );
  }

  async function sendSecretaryMessage(message) {
    if (secretaryRequestInFlight) return;
    setSecretaryBusy(true);
    appendSecretaryMessage("user", message);
    const pendingNode = appendSecretaryMessage(
      "assistant loading",
      "제가 고민중입니다...",
      null,
      "",
      [],
      { persist: false }
    );
    try {
      const response = await fetch("/api/office/secretary/messages", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "secretary request failed");
      updateSecretaryMessage(
        pendingNode,
        "assistant",
        payload.message || "처리했습니다.",
        payload.command,
        payload.links && payload.links.length ? "" : payload.link || "",
        payload.links || []
      );
      if (payload.state) {
        officeState = payload.state;
        renderAll();
      }
      handleRestartPayload(payload);
    } catch (error) {
      updateSecretaryMessage(pendingNode, "error", error.message || String(error));
    } finally {
      setSecretaryBusy(false);
      if (secretaryInput) secretaryInput.focus();
    }
  }

  async function confirmCommand(commandId) {
    try {
      const response = await fetch(`/api/office/commands/${encodeURIComponent(commandId)}/confirm`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "command failed");
      appendSecretaryMessage("assistant", payload.message || "실행했습니다.");
      if (payload.state) {
        officeState = payload.state;
        renderAll();
      }
      handleRestartPayload(payload);
    } catch (error) {
      appendSecretaryMessage("error", error.message || String(error));
    }
  }

  function autosizeTextarea(textarea) {
    if (!textarea || textarea.tagName !== "TEXTAREA") return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 160)}px`;
  }

  function submitChatFormOnEnter(event, form) {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
    event.preventDefault();
    if (form && typeof form.requestSubmit === "function") {
      form.requestSubmit();
      return;
    }
    if (form) form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  }

  function resizeCanvas() {
    if (!canvas || !ctx) return;
    const rect = canvas.getBoundingClientRect();
    const scale = Math.max(1, window.devicePixelRatio || 1);
    const width = Math.max(720, Math.floor(rect.width));
    const height = Math.max(420, Math.floor(rect.height));
    if (canvas.width !== Math.floor(width * scale) || canvas.height !== Math.floor(height * scale)) {
      canvas.width = Math.floor(width * scale);
      canvas.height = Math.floor(height * scale);
    }
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.imageSmoothingEnabled = false;
    drawOffice(width, height);
  }

  function roundedRect(x, y, width, height, radius) {
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + width - radius, y);
    ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
    ctx.lineTo(x + width, y + height - radius);
    ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
    ctx.lineTo(x + radius, y + height);
    ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
  }

  function drawText(text, x, y, maxWidth, size, color, weight) {
    ctx.fillStyle = color;
    ctx.font = `${weight || 700} ${size}px "Courier New", Monaco, monospace`;
    ctx.fillText(truncate(text, Math.max(8, Math.floor(maxWidth / (size * 0.55)))), x, y, maxWidth);
  }

  function pixelRect(x, y, width, height, color) {
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(x), Math.round(y), Math.round(width), Math.round(height));
  }

  function drawPixelOutline(x, y, width, height, fill, outline) {
    pixelRect(x - 4, y - 4, width + 8, height + 8, outline);
    pixelRect(x, y, width, height, fill);
  }

  function drawPixelLabel(text, x, y, width, fill, ink) {
    pixelRect(x, y, width, 22, fill);
    pixelRect(x, y + 20, width, 3, "rgba(0,0,0,0.22)");
    drawText(text, x + 8, y + 15, width - 16, 11, ink || "#fff6d7", 900);
  }

  function drawTileFloor(x, y, width, height, tile) {
    const cols = Math.ceil(width / tile);
    const rows = Math.ceil(height / tile);
    for (let row = 0; row < rows; row += 1) {
      for (let col = 0; col < cols; col += 1) {
        const tx = x + col * tile;
        const ty = y + row * tile;
        const even = (row + col) % 2 === 0;
        pixelRect(tx, ty, tile, tile, even ? "#b98958" : "#ad794b");
        pixelRect(tx, ty + tile - 3, tile, 3, "rgba(80, 53, 33, 0.18)");
        pixelRect(tx + tile - 3, ty, 3, tile, "rgba(80, 53, 33, 0.12)");
      }
    }
  }

  function drawWalls(x, y, width, height) {
    pixelRect(x - 18, y - 44, width + 36, 44, "#6e806f");
    pixelRect(x - 18, y - 54, width + 36, 12, "#425642");
    pixelRect(x - 18, y - 8, width + 36, 8, "#2b3b34");
    pixelRect(x - 18, y, 18, height, "#704e37");
    pixelRect(x + width, y, 18, height, "#6a4934");
    pixelRect(x - 18, y + height, width + 36, 18, "#5d3f2e");

    for (let wx = x + 52; wx < x + width - 80; wx += 150) {
      pixelRect(wx, y - 34, 82, 24, "#cbe5db");
      pixelRect(wx + 6, y - 28, 70, 12, "#8cb8b0");
      pixelRect(wx + 38, y - 34, 4, 24, "#425642");
    }
  }

  function drawRug(x, y, width, height, color) {
    pixelRect(x, y, width, height, "#5e3f37");
    for (let row = 0; row < height; row += 16) {
      pixelRect(x + 4, y + row + 4, width - 8, 8, color);
    }
  }

  function drawPlant(x, y) {
    pixelRect(x + 10, y + 34, 24, 20, "#6d4f37");
    pixelRect(x + 4, y + 18, 14, 22, "#2e6844");
    pixelRect(x + 18, y + 8, 12, 34, "#3f8554");
    pixelRect(x + 30, y + 18, 14, 22, "#2f6f48");
  }

  function drawCoffeeStation(x, y) {
    drawPixelOutline(x, y, 92, 54, "#835c3e", "#3a2a23");
    pixelRect(x + 12, y + 12, 22, 28, "#262c2f");
    pixelRect(x + 17, y + 17, 12, 8, "#7ed0de");
    pixelRect(x + 45, y + 14, 30, 12, "#f8df9f");
    pixelRect(x + 50, y + 30, 22, 8, "#d89944");
    drawPixelLabel("COFFEE", x + 2, y - 26, 88, "#4d382a", "#ffe9b0");
  }

  function drawServerRack(x, y) {
    drawPixelOutline(x, y, 48, 88, "#25384a", "#152330");
    for (let row = 0; row < 5; row += 1) {
      pixelRect(x + 8, y + 10 + row * 15, 32, 8, "#1a2630");
      pixelRect(x + 12, y + 13 + row * 15, 5, 3, row % 2 ? "#f1c75b" : "#72e08d");
      pixelRect(x + 22, y + 13 + row * 15, 12, 3, "#6aa5bf");
    }
  }

  function drawPixelDesk(x, y, width, height, label, color) {
    pixelRect(x + 8, y + height, width - 16, 12, "#443126");
    drawPixelOutline(x, y, width, height, color, "#2f211c");
    pixelRect(x + 12, y + 12, width - 24, 10, "rgba(255,255,255,0.18)");
    pixelRect(x + 16, y + 30, 30, 22, "#263241");
    pixelRect(x + 20, y + 34, 22, 11, "#83c7d6");
    pixelRect(x + width - 46, y + 28, 28, 20, "#f7e5b5");
    pixelRect(x + width - 42, y + 34, 20, 3, "#b47b45");
    drawPixelLabel(label, x + 8, y - 28, width - 16, "#263241", "#fff6d7");
  }

  function statusMood(status, activeRun, cooldown) {
    const text = String(status || "").toLowerCase();
    if (cooldown || text.includes("한도") || text.includes("cooldown")) return { emoji: "!", stress: 86, label: "LIMIT" };
    if (activeRun || text.includes("working")) return { emoji: "*", stress: 42, label: "WORK" };
    if (text.includes("미설치") || text.includes("not")) return { emoji: "?", stress: 68, label: "MISS" };
    return { emoji: ".", stress: 22, label: "OK" };
  }

  function drawStatusGauge(x, y, mood) {
    pixelRect(x - 20, y - 42, 40, 6, "#18221c");
    pixelRect(x - 18, y - 40, 36, 2, "#e4e1bf");
    const gaugeColor = mood.stress > 80 ? "#d84a3d" : mood.stress > 55 ? "#dfaa3d" : "#59c46d";
    pixelRect(x - 18, y - 40, Math.max(3, Math.round(36 * mood.stress / 100)), 2, gaugeColor);
    pixelRect(x + 16, y - 62, 20, 18, "#fff6d7");
    pixelRect(x + 20, y - 58, 12, 10, mood.stress > 80 ? "#f0b2a7" : "#d4f0c7");
    drawText(mood.emoji, x + 21, y - 49, 12, 11, "#263241", 900);
  }

  function drawPixelAgent(x, y, name, status, color, bob, activeRun, cooldown) {
    ctx.save();
    const walk = Math.sin((frame + bob) / 10) * (activeRun ? 4 : 1);
    ctx.translate(Math.round(x), Math.round(y + walk));
    pixelRect(-20, 36, 40, 8, "rgba(0,0,0,0.2)");
    pixelRect(-10, 16, 8, 24, "#27231e");
    pixelRect(4, 16, 8, 24, "#27231e");
    pixelRect(-16, -8, 32, 30, color);
    pixelRect(-12, -24, 24, 20, "#f5c98e");
    pixelRect(-12, -30, 24, 10, "#2d251e");
    pixelRect(-6, -18, 4, 4, "#1d2527");
    pixelRect(6, -18, 4, 4, "#1d2527");
    pixelRect(-4, -10, 10, 3, "#a65544");
    pixelRect(-22, -2, 8, 22, color);
    pixelRect(14, -2, 8, 22, color);
    const mood = statusMood(status, activeRun, cooldown);
    drawStatusGauge(0, -2, mood);
    drawText(name, -48, 58, 96, 11, "#1e241b", 900);
    drawText(mood.label, -28, 72, 56, 10, "#445044", 900);
    ctx.restore();
  }

  function drawVacantSeat(x, y, label) {
    ctx.save();
    ctx.translate(Math.round(x), Math.round(y));
    pixelRect(-22, 36, 44, 8, "rgba(0,0,0,0.18)");
    pixelRect(-14, 2, 28, 26, "#5f4635");
    pixelRect(-10, 8, 20, 12, "#2b3b44");
    pixelRect(-14, 28, 7, 16, "#3a2a23");
    pixelRect(7, 28, 7, 16, "#3a2a23");
    pixelRect(-34, -36, 68, 24, "#f0dfad");
    pixelRect(-30, -32, 60, 16, "#c08a4d");
    drawText("VACANT", -24, -20, 48, 10, "#253241", 900);
    drawText(label || "미배정", -42, 58, 84, 11, "#445044", 900);
    ctx.restore();
  }

  function drawDocuments(x, y, count) {
    const visible = Math.min(10, count || 0);
    for (let index = 0; index < visible; index += 1) {
      const offset = index * 5;
      pixelRect(x + offset, y - offset, 44, 54, "#f3dfac");
      pixelRect(x + offset + 4, y - offset + 4, 36, 46, index % 2 ? "#fff7dc" : "#ffe6a9");
      pixelRect(x + offset + 11, y - offset + 16, 20, 3, "#9d7040");
      pixelRect(x + offset + 11, y - offset + 25, 15, 3, "#9d7040");
    }
    if ((count || 0) > visible) {
      drawText(`+${count - visible}`, x + visible * 5 + 46, y + 18, 60, 16, "#d84a3d", 900);
    }
  }

  function drawSecretaryCharacter(x, y, docsCount, activeRun, name, color) {
    ctx.save();
    ctx.translate(x, y + Math.sin(frame / 14) * 2);
    pixelRect(-24, 36, 48, 8, "rgba(0,0,0,0.22)");
    pixelRect(-12, 16, 8, 22, "#2c2b35");
    pixelRect(6, 16, 8, 22, "#2c2b35");
    pixelRect(-18, -8, 36, 30, color || "#365c8a");
    pixelRect(-11, -24, 22, 20, "#f2c28c");
    pixelRect(-13, -30, 26, 9, "#282327");
    pixelRect(-5, -17, 4, 4, "#171c20");
    pixelRect(6, -17, 4, 4, "#171c20");
    pixelRect(-3, -10, 9, 3, "#9b4d43");
    pixelRect(16, 0, 14, 22, "#f2d38b");
    pixelRect(19, 4, 8, 13, "#fff7da");
    pixelRect(-30, -66, 176, 42, "#fff6d7");
    pixelRect(-22, -58, 160, 24, "#f0dca4");
    drawText(activeRun ? "진행 상황 추적 중!" : `검토 서류 ${docsCount || 0}건`, -14, -41, 146, 12, "#253241", 900);
    pixelRect(-16, -24, 12, 8, "#fff6d7");
    drawText(name || "Secretary", -38, 60, 96, 11, "#1e241b", 900);
    ctx.restore();
  }

  function drawVacantSecretarySpot(x, y) {
    ctx.save();
    ctx.translate(Math.round(x), Math.round(y));
    pixelRect(-22, 36, 44, 8, "rgba(0,0,0,0.18)");
    pixelRect(-15, 4, 30, 28, "#5f4635");
    pixelRect(-10, 10, 20, 12, "#263241");
    pixelRect(16, 2, 14, 20, "#f2d38b");
    pixelRect(19, 6, 8, 11, "#fff7da");
    pixelRect(-30, -58, 150, 36, "#fff6d7");
    pixelRect(-22, -50, 134, 20, "#f0dca4");
    drawText("비서 미배정", -14, -35, 118, 12, "#253241", 900);
    drawText("Assign Secretary", -48, 60, 104, 11, "#445044", 900);
    ctx.restore();
  }

  function drawTimeLighting(width, height) {
    const hour = new Date().getHours();
    let color = "rgba(255, 222, 140, 0.08)";
    if (hour >= 18 || hour < 6) color = "rgba(32, 50, 100, 0.22)";
    if (hour >= 22 || hour < 5) color = "rgba(10, 22, 56, 0.32)";
    if (hour >= 11 && hour < 15) color = "rgba(255, 244, 190, 0.08)";
    pixelRect(0, 0, width, height, color);
  }

  function drawClickMarker(x, y, label) {
    const pulse = Math.round(Math.sin(frame / 12) * 2);
    pixelRect(x, y + pulse, 16, 16, "#f0bf5a");
    pixelRect(x + 4, y + 4 + pulse, 8, 8, "#1b2430");
    if (label) {
      pixelRect(x + 20, y - 1 + pulse, 76, 18, "#1d2b35");
      drawText(label, x + 26, y + 12 + pulse, 64, 10, "#fff6d7", 900);
    }
  }

  function drawOffice(width, height) {
    if (!ctx) return;
    frame += 1;
    hotspots = [];
    ctx.clearRect(0, 0, width, height);
    ctx.imageSmoothingEnabled = false;

    const activeRun = (officeState.run || {}).active;
    const metrics = officeState.metrics || {};
    const roles = officeState.roles || [];

    pixelRect(0, 0, width, height, "#17232d");
    const tile = Math.max(24, Math.min(36, Math.floor(width / 34)));
    const roomX = Math.round(width * 0.045);
    const roomY = Math.round(height * 0.12);
    const roomW = Math.round(width * 0.91);
    const roomH = Math.round(height * 0.77);
    drawTileFloor(roomX, roomY, roomW, roomH, tile);
    drawWalls(roomX, roomY, roomW, roomH);
    const planningSummary = (planningState().summary || {});
    const planningBoardX = roomX + Math.round(roomW * 0.36);
    const planningBoardY = roomY - 42;
    drawPixelOutline(planningBoardX, planningBoardY, 268, 50, "#24394a", "#111c26");
    pixelRect(planningBoardX + 12, planningBoardY + 12, 58, 8, "#f0bf5a");
    pixelRect(planningBoardX + 82, planningBoardY + 12, 48, 8, "#60bf78");
    pixelRect(planningBoardX + 142, planningBoardY + 12, 42, 8, "#d84a3d");
    pixelRect(planningBoardX + 198, planningBoardY + 12, 44, 8, "#6aa5bf");
    drawText("PLANNING ROOM", planningBoardX + 14, planningBoardY + 36, 154, 13, "#fff6d7", 900);
    drawText(
      `${planningSummary.parent_count || 0}P ${planningSummary.subtask_count || 0}S`,
      planningBoardX + 178,
      planningBoardY + 36,
      74,
      12,
      "#f0dfad",
      900
    );
    addHotspot("planning", "Planning Room: 기획 보드 페이지 열기", planningBoardX - 8, planningBoardY - 8, 284, 66, {});
    drawClickMarker(planningBoardX + 236, planningBoardY - 14, "PLAN");
    drawRug(roomX + roomW * 0.38, roomY + roomH * 0.47, roomW * 0.25, roomH * 0.2, "#7f3e46");
    drawPlant(roomX + 18, roomY + 26);
    drawPlant(roomX + roomW - 68, roomY + 34);
    drawCoffeeStation(roomX + roomW - 132, roomY + roomH - 118);
    drawServerRack(roomX + roomW - 78, roomY + 86);
    drawServerRack(roomX + roomW - 132, roomY + 86);
    addHotspot("employees", "서버랙: 고용 가능 AI 직원 보기", roomX + roomW - 172, roomY + 54, 172, 150, {});
    drawClickMarker(roomX + roomW - 150, roomY + 62, "AI LIST");

    const desks = [
      ["planner", roomX + roomW * 0.17, roomY + roomH * 0.2, "PLAN"],
      ["worker", roomX + roomW * 0.43, roomY + roomH * 0.22, "BUILD"],
      ["pr_reviewer", roomX + roomW * 0.67, roomY + roomH * 0.2, "REVIEW"],
      ["image_worker", roomX + roomW * 0.2, roomY + roomH * 0.58, "ASSET"],
      ["secretary", roomX + roomW * 0.71, roomY + roomH * 0.56, "ASSIST"],
    ];

    desks.forEach(([roleKey, x, y, label], index) => {
      const deskColor = index % 2 ? "#4b6276" : "#506b46";
      drawPixelDesk(x - 74, y - 36, 148, 66, label, deskColor);
      const role = roles.find((item) => item.key === roleKey) || {};
      const employee = assignedEmployeeForRole(role);
      addHotspot("role", `${role.name || label} 책상: 역할 배정`, x - 84, y - 70, 168, 150, { roleKey });
      drawClickMarker(x + 56, y - 76, "ROLE");
      if (employee) {
        const name = role.employee_name || employee.name || roleKey;
        const status = activeRun ? "working" : employee.current_status || "standby";
        drawPixelAgent(
          x,
          y + 52,
          name,
          status,
          colorForEmployee(role.employee_key),
          index * 9,
          Boolean(activeRun),
          Boolean(employee.cooldown_until)
        );
      } else {
        drawVacantSeat(x, y + 52, role.name || label);
      }
    });

    const userX = roomX + roomW * 0.47;
    const userY = roomY + roomH * 0.69;
    drawPixelDesk(userX - 100, userY - 44, 200, 82, "DIRECTOR", "#764d35");
    drawPixelAgent(userX - 60, userY + 58, "You", activeRun ? "directing" : "reviewing", "#364f43", 33, Boolean(activeRun), false);
    drawDocuments(userX + 10, userY - 18, metrics.request_tasks || 0);
    const secretaryRole = roles.find((item) => item.key === "secretary") || {};
    const secretaryEmployee = assignedEmployeeForRole(secretaryRole);
    if (secretaryEmployee) {
      drawSecretaryCharacter(
        userX + 148,
        userY + 46,
        metrics.request_tasks || 0,
        Boolean(activeRun),
        secretaryRole.employee_name || secretaryEmployee.name || "Secretary",
        colorForEmployee(secretaryRole.employee_key)
      );
      addHotspot("secretary", "비서 캐릭터: 대화로 지시하기", userX + 96, userY - 40, 220, 150, {});
      drawClickMarker(userX + 248, userY - 30, "TALK");
    } else {
      drawVacantSecretarySpot(userX + 148, userY + 46);
      addHotspot("role", "비서 미배정: Secretary 역할 배정", userX + 96, userY - 40, 220, 150, {
        roleKey: "secretary",
      });
      drawClickMarker(userX + 248, userY - 30, "ASSIGN");
    }
    addHotspot("requests", "책상 위 서류: 검토 요청 열기", userX - 110, userY - 62, 260, 150, {});
    drawClickMarker(userX + 92, userY - 76, "DOCS");

    pixelRect(roomX + 18, roomY + roomH - 72, 308, 56, activeRun ? "#214d3e" : "#f0dfad");
    pixelRect(roomX + 18, roomY + roomH - 72, 308, 6, activeRun ? "#64bd7a" : "#c0924b");
    addHotspot("status", "상태 보드: 실행 현황 보기", roomX + 18, roomY + roomH - 72, 308, 56, {});
    drawText(
      activeRun ? `run #${activeRun.run_id} in progress` : "No active run-once",
      roomX + 34,
      roomY + roomH - 42,
      274,
      13,
      activeRun ? "#fff6d7" : "#253241",
      900
    );
    drawText(
      `${metrics.request_tasks || 0} docs · ${metrics.pr_review_backlog || 0} PR reviews`,
      roomX + 34,
      roomY + roomH - 22,
      274,
      11,
      activeRun ? "#d9f0de" : "#445044",
      900
    );

    drawPixelLabel("AI OFFICE TOWN", roomX + 22, roomY - 86, 188, "#20324a", "#fff6d7");
    drawPixelLabel(`${metrics.parents || 0}P ${metrics.subtasks || 0}S`, roomX + 224, roomY - 86, 126, "#513947", "#ffe8bd");
    drawTimeLighting(width, height);
  }

  function animationLoop() {
    resizeCanvas();
    window.requestAnimationFrame(animationLoop);
  }

  if (secretaryForm) {
    secretaryForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (secretaryRequestInFlight) return;
      const message = secretaryInput ? secretaryInput.value.trim() : "";
      if (!message) return;
      secretaryInput.value = "";
      autosizeTextarea(secretaryInput);
      await sendSecretaryMessage(message);
    });
  }

  if (secretaryInput) {
    autosizeTextarea(secretaryInput);
    secretaryInput.addEventListener("input", () => autosizeTextarea(secretaryInput));
    secretaryInput.addEventListener("keydown", (event) => {
      submitChatFormOnEnter(event, secretaryForm);
    });
  }

  if (secretaryReset) {
    secretaryReset.addEventListener("click", resetSecretaryTranscript);
  }

  if (secretaryAutonomySelect) {
    secretaryAutonomySelect.addEventListener("change", async () => {
      await updateSecretaryAutonomy(secretaryAutonomySelect.value);
    });
  }

  if (secretaryProfileSelect) {
    secretaryProfileSelect.addEventListener("change", async () => {
      await updateSecretaryProfile(secretaryProfileSelect.value);
    });
  }

  if (interactionClose) {
    interactionClose.addEventListener("click", closeInteraction);
  }

  if (officeGuideTab) {
    officeGuideTab.addEventListener("click", () => {
      showOfficeGuidePanel({ returnToProviderForm: Boolean(currentProviderForm()) });
    });
  }

  if (officePlanningTab) {
    officePlanningTab.addEventListener("click", (event) => {
      event.preventDefault();
      openPlanningPage();
    });
  }

  if (officeRestartButton) {
    officeRestartButton.addEventListener("click", () => {
      requestGuiRestart("오피스 상단 버튼으로 GUI 재시작을 요청했습니다.");
    });
  }

  if (interactionContent) {
    interactionContent.addEventListener("click", (event) => {
      const target = event.target;
      if (!target || !target.closest) return;
      const guideSection = target.closest("[data-guide-section]");
      if (guideSection) {
        showOfficeGuidePanel({
          initialSection: guideSection.getAttribute("data-guide-section") || "overview",
          preserveReturnState: true,
        });
        return;
      }
      const requestCategory = target.closest("[data-request-category]");
      if (requestCategory) {
        activeRequestCategory = requestCategory.getAttribute("data-request-category") || "";
        showRequestsPanel();
        return;
      }
      const action = target.closest("[data-office-panel]");
      if (!action) return;
      if (action.getAttribute("data-office-panel") === "provider-guide") {
        showProviderGuidePanel({ returnToProviderForm: Boolean(currentProviderForm()) });
      }
    });
    interactionContent.addEventListener("change", async (event) => {
      const target = event.target;
      if (!target || !target.matches || !target.matches("select[data-role-key], select[data-role-fallback-key]")) return;
      const roleKey = target.getAttribute("data-role-key") || target.getAttribute("data-role-fallback-key");
      const row = target.closest(".role-row");
      const primary = row ? row.querySelector(`select[data-role-key="${roleKey}"]`) : null;
      const fallback = row ? row.querySelector(`select[data-role-fallback-key="${roleKey}"]`) : null;
      await assignRole(roleKey, primary ? primary.value : "", fallback ? fallback.value : "");
    });
    interactionContent.addEventListener("change", (event) => {
      const target = event.target;
      if (!target || !target.matches || !target.matches('#provider-form select[name="provider_type"]')) return;
      updateProviderFormFields(target.form);
    });
    interactionContent.addEventListener("submit", async (event) => {
      const target = event.target;
      if (!target || !target.matches || !target.matches("#provider-form")) return;
      event.preventDefault();
      await registerProvider(target);
    });
  }

  if (canvas) {
    canvas.addEventListener("click", (event) => {
      const point = eventCanvasPoint(event);
      handleHotspot(findHotspot(point.x, point.y));
    });

    canvas.addEventListener("mousemove", (event) => {
      if (!hoverHint || !canvasWrap) return;
      const point = eventCanvasPoint(event);
      const hotspot = findHotspot(point.x, point.y);
      if (!hotspot) {
        hoverHint.hidden = true;
        canvas.style.cursor = "default";
        return;
      }
      const wrapRect = canvasWrap.getBoundingClientRect();
      hoverHint.textContent = hotspot.label;
      hoverHint.style.left = `${Math.min(event.clientX - wrapRect.left + 14, wrapRect.width - 250)}px`;
      hoverHint.style.top = `${Math.min(event.clientY - wrapRect.top + 14, wrapRect.height - 54)}px`;
      hoverHint.hidden = false;
      canvas.style.cursor = "pointer";
    });

    canvas.addEventListener("mouseleave", () => {
      if (hoverHint) hoverHint.hidden = true;
      canvas.style.cursor = "default";
    });
  }

  document.querySelectorAll("[data-secretary-message]").forEach((button) => {
    button.addEventListener("click", () => {
      const message = button.getAttribute("data-secretary-message") || "";
      if (message) sendSecretaryMessage(message);
    });
  });

  window.addEventListener("storage", (event) => {
    if (event.key !== secretaryTranscriptStorageKey) return;
    renderSecretaryTranscript(loadSecretaryTranscript());
  });

  renderAll();
  initializeSecretaryTranscript();
  refreshState();
  window.setInterval(refreshState, 15000);
  if (canvas && ctx) {
    window.addEventListener("resize", resizeCanvas);
    window.requestAnimationFrame(animationLoop);
  }
})();
