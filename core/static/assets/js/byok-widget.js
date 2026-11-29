/**
 * InvestAide — BYOK Settings Web Component (`<byok-settings>`)
 * =============================================================
 * Reusable Vanilla JS Web Component with Shadow DOM.
 * Features exact 1:1 Lab & Model configurations matching AI Financial Analysis:
 *   - Google Gemini:
 *       • Gemini 3.5 Flash-Lite (gemini/gemini-3.5-flash-lite)
 *       • Gemini 3.1 Flash-Lite (gemini/gemini-3.1-flash-lite)
 *       • Gemini 3.8 Flash (gemini/gemini-3.8-flash)
 *       • Gemini 2.5 Flash (gemini/gemini-2.5-flash)
 *   - Groq (LPU):
 *       • Llama 3.3 70B Versatile (groq/llama-3.3-70b-versatile)
 *   - Hugging Face:
 *       • Qwen 2.5 72B Instruct (huggingface/Qwen/Qwen2.5-72B-Instruct)
 *       • Llama 3.3 70B Instruct (huggingface/meta-llama/Llama-3.3-70B-Instruct)
 *   - OpenRouter:
 *       • Llama 3.3 70B (openrouter/meta-llama/llama-3.3-70b-instruct)
 *       • DeepSeek V3 (openrouter/deepseek/deepseek-chat)
 *   - OpenAI GPT-4o:
 *       • GPT-4o (gpt-4o)
 *       • GPT-4o Mini (gpt-4o-mini)
 *   - Anthropic Claude:
 *       • Claude 3.5 Sonnet (anthropic/claude-3-5-sonnet-20241022)
 *       • Claude 3.5 Haiku (anthropic/claude-3-5-haiku-20241022)
 *
 * Keys stored individually per provider in localStorage ('rhp_analyzer_keys_map_v2').
 */

(function () {
  const ACTIVE_PROVIDER_STORAGE = 'rhp_analyzer_active_provider_v2';
  const MULTI_KEYS_STORAGE = 'rhp_analyzer_keys_map_v2';
  const MULTI_MODELS_STORAGE = 'rhp_analyzer_models_map_v2';
  const TAVILY_STORAGE = 'rhp_analyzer_tavily_key';
  const EXA_STORAGE = 'rhp_analyzer_exa_key';

  const PROVIDER_LIST = [
    { id: "gemini", label: "Google Gemini", hint: "Free Tier (Best Context)" },
    { id: "groq", label: "Groq (LPU)", hint: "Llama 3.3 70B (Ultra-Fast)" },
    { id: "huggingface", label: "Hugging Face", hint: "Qwen 2.5 / Llama 3.3" },
    { id: "openrouter", label: "OpenRouter", hint: "Free Tier / Top Models" },
    { id: "openai", label: "OpenAI GPT-4o", hint: "sk-..." },
    { id: "anthropic", label: "Anthropic Claude", hint: "sk-ant-..." },
  ];

  const AVAILABLE_MODELS = {
    gemini: [
      { id: "gemini/gemini-3.5-flash-lite", name: "Gemini 3.5 Flash-Lite", tag: "Fast & Light • 500 RPD (Recommended)" },
      { id: "gemini/gemini-3.1-flash-lite", name: "Gemini 3.1 Flash-Lite", tag: "High Quota • 500 RPD" },
      { id: "gemini/gemini-3.8-flash", name: "Gemini 3.8 Flash", tag: "Preview • 20 RPD" },
      { id: "gemini/gemini-2.5-flash", name: "Gemini 2.5 Flash", tag: "Stable • 20 RPD" },
    ],
    groq: [
      { id: "groq/llama-3.3-70b-versatile", name: "Llama 3.3 70B Versatile", tag: "128k Context • Recommended" },
    ],
    huggingface: [
      { id: "huggingface/Qwen/Qwen2.5-72B-Instruct", name: "Qwen 2.5 72B Instruct", tag: "Top Open Reasoning on Tables" },
      { id: "huggingface/meta-llama/Llama-3.3-70B-Instruct", name: "Llama 3.3 70B Instruct", tag: "Meta Flagship on HF" },
    ],
    openrouter: [
      { id: "openrouter/meta-llama/llama-3.3-70b-instruct", name: "Llama 3.3 70B", tag: "128k Context" },
      { id: "openrouter/deepseek/deepseek-chat", name: "DeepSeek V3", tag: "Active Flagship" },
    ],
    openai: [
      { id: "gpt-4o", name: "GPT-4o", tag: "128k Context • Flagship" },
      { id: "gpt-4o-mini", name: "GPT-4o Mini", tag: "Fast & Cost-Efficient" },
    ],
    anthropic: [
      { id: "anthropic/claude-3-5-sonnet-20241022", name: "Claude 3.5 Sonnet", tag: "Highest Analytical Accuracy" },
      { id: "anthropic/claude-3-5-haiku-20241022", name: "Claude 3.5 Haiku", tag: "Fast & Lightweight" },
    ],
  };

  const DEFAULT_MODELS = {
    gemini: "gemini/gemini-3.5-flash-lite",
    groq: "groq/llama-3.3-70b-versatile",
    huggingface: "huggingface/Qwen/Qwen2.5-72B-Instruct",
    openrouter: "openrouter/meta-llama/llama-3.3-70b-instruct",
    openai: "gpt-4o",
    anthropic: "anthropic/claude-3-5-sonnet-20241022",
  };

  const KEY_PLACEHOLDERS = {
    gemini: "AIzaSy...",
    groq: "gsk_...",
    huggingface: "hf_...",
    openrouter: "sk-or-v1-...",
    openai: "sk-...",
    anthropic: "sk-ant-...",
  };

  function loadState() {
    let activeProvider = "gemini";
    let keysMap = {};
    let modelsMap = { ...DEFAULT_MODELS };
    let tavilyKey = "";
    let exaKey = "";

    try {
      const storedProv = localStorage.getItem(ACTIVE_PROVIDER_STORAGE);
      activeProvider = (storedProv && storedProv !== "undefined" && storedProv !== "null") ? storedProv.trim() : "gemini";
      
      const rawKeys = localStorage.getItem(MULTI_KEYS_STORAGE);
      if (rawKeys && rawKeys !== "undefined" && rawKeys !== "null") {
        try { keysMap = JSON.parse(rawKeys) || {}; } catch (_) { keysMap = {}; }
      }
      const rawModels = localStorage.getItem(MULTI_MODELS_STORAGE);
      if (rawModels && rawModels !== "undefined" && rawModels !== "null") {
        try { modelsMap = { ...DEFAULT_MODELS, ...(JSON.parse(rawModels) || {}) }; } catch (_) { modelsMap = { ...DEFAULT_MODELS }; }
      }
      
      const storedTavily = localStorage.getItem(TAVILY_STORAGE);
      tavilyKey = (storedTavily && storedTavily !== "undefined" && storedTavily !== "null") ? storedTavily.trim() : "";
      
      const storedExa = localStorage.getItem(EXA_STORAGE);
      exaKey = (storedExa && storedExa !== "undefined" && storedExa !== "null") ? storedExa.trim() : "";

      // Fallback migration from older rc_byok_config_v1 if present
      const oldCfg = localStorage.getItem("rc_byok_config_v1");
      if (oldCfg && oldCfg !== "undefined" && oldCfg !== "null") {
        try {
          const parsedOld = JSON.parse(oldCfg);
          if (parsedOld && parsedOld.llmApiKey && !keysMap[parsedOld.provider || "gemini"]) {
            keysMap[parsedOld.provider || "gemini"] = parsedOld.llmApiKey;
          }
          if (parsedOld && parsedOld.tavilyApiKey && !tavilyKey) {
            tavilyKey = parsedOld.tavilyApiKey;
          }
        } catch (_) {}
      }
    } catch (e) {
      console.warn("Error loading BYOK state from localStorage:", e);
    }

    return { activeProvider, keysMap, modelsMap, tavilyKey, exaKey };
  }

  // Global window accessor
  window.RC_BYOK = {
    getConfig: function () {
      const { activeProvider, keysMap, modelsMap, tavilyKey, exaKey } = loadState();
      return {
        provider: activeProvider,
        model: modelsMap[activeProvider] || DEFAULT_MODELS[activeProvider],
        llmApiKey: keysMap[activeProvider] || "",
        tavilyApiKey: tavilyKey || "",
        exaApiKey: exaKey || ""
      };
    },
    hasKeys: function () {
      const cfg = this.getConfig();
      return !!(cfg.llmApiKey && cfg.llmApiKey.trim());
    },
    getHeaders: function () {
      const cfg = this.getConfig();
      const headers = {};
      if (cfg.provider) headers["X-LLM-Provider"] = cfg.provider;
      if (cfg.model) headers["X-LLM-Model"] = cfg.model;
      if (cfg.llmApiKey) {
        headers["X-LLM-Key"] = cfg.llmApiKey.trim();
        headers["X-API-Key"] = cfg.llmApiKey.trim();
      }
      if (cfg.tavilyApiKey) headers["X-Tavily-Key"] = cfg.tavilyApiKey.trim();
      if (cfg.exaApiKey) headers["X-Exa-Key"] = cfg.exaApiKey.trim();
      return headers;
    },
    openModal: function () {
      const el = document.querySelector("byok-settings");
      if (el && typeof el.openModal === "function") {
        el.openModal();
      }
    }
  };

  class ByokSettings extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.selectedProvider = "gemini";
    }

    connectedCallback() {
      this.render();
      this.bindEvents();
      this.updateStatusDot();
      window.addEventListener("rc-byok-updated", () => this.updateStatusDot());
    }

    openModal() {
      const modal = this.shadowRoot.getElementById("byok-modal-backdrop");
      if (modal) {
        const { activeProvider } = loadState();
        this.selectedProvider = activeProvider;
        this.syncModalState();
        modal.classList.add("active");
      }
    }

    closeModal() {
      const modal = this.shadowRoot.getElementById("byok-modal-backdrop");
      if (modal) modal.classList.remove("active");
    }

    updateStatusDot() {
      const dot = this.shadowRoot.getElementById("byok-status-dot");
      if (dot) {
        const hasKey = window.RC_BYOK.hasKeys();
        dot.className = hasKey ? "dot-active" : "dot-inactive";
        dot.title = hasKey ? "AI Key Configured" : "AI Key Not Set (Using server default)";
      }
    }

    syncModalState() {
      const { keysMap, modelsMap, tavilyKey, exaKey } = loadState();
      const prov = this.selectedProvider;

      // Update Active Provider Cards
      const provCards = this.shadowRoot.querySelectorAll(".prov-card");
      provCards.forEach(card => {
        const pId = card.getAttribute("data-provider");
        if (pId === prov) {
          card.classList.add("selected");
        } else {
          card.classList.remove("selected");
        }
        const hasK = !!(keysMap[pId] && keysMap[pId].trim());
        const dot = card.querySelector(".saved-key-dot");
        if (dot) dot.style.display = hasK ? "inline-block" : "none";
      });

      // Update Section 2: Model Radio Options
      const modelContainer = this.shadowRoot.getElementById("models-list");
      const models = AVAILABLE_MODELS[prov] || [];
      const currentSelectedModel = modelsMap[prov] || DEFAULT_MODELS[prov];

      const provLabel = PROVIDER_LIST.find(p => p.id === prov)?.label || prov;
      this.shadowRoot.getElementById("sec2-label").innerText = `2. SELECT MODEL FOR ${provLabel.toUpperCase()}`;

      let modelsHtml = "";
      models.forEach(m => {
        const isChecked = m.id === currentSelectedModel;
        modelsHtml += `
          <label class="model-option ${isChecked ? "active" : ""}">
            <input type="radio" name="model_choice" value="${m.id}" ${isChecked ? "checked" : ""} />
            <div class="model-info">
              <span class="model-name">${m.name}</span>
              <span class="model-tag">${m.tag}</span>
            </div>
          </label>
        `;
      });
      modelContainer.innerHTML = modelsHtml;

      // Bind radio click animation
      modelContainer.querySelectorAll("input[type=radio]").forEach(radio => {
        radio.addEventListener("change", (e) => {
          modelContainer.querySelectorAll(".model-option").forEach(o => o.classList.remove("active"));
          radio.closest(".model-option").classList.add("active");
        });
      });

      // Update Section 3: API Key Input
      const keyInput = this.shadowRoot.getElementById("llm-key-input");
      const keyLabel = this.shadowRoot.getElementById("sec3-label");
      if (keyLabel) keyLabel.innerText = `3. API KEY FOR ${provLabel.toUpperCase()}`;
      if (keyInput) {
        keyInput.value = keysMap[prov] || "";
        keyInput.placeholder = KEY_PLACEHOLDERS[prov] || "Enter API Key...";
      }

      // Update Section 4: Tavily Key
      const tavilyInput = this.shadowRoot.getElementById("tavily-key-input");
      if (tavilyInput) tavilyInput.value = tavilyKey || "";

      // Update Section 5: Exa Key
      const exaInput = this.shadowRoot.getElementById("exa-key-input");
      if (exaInput) exaInput.value = exaKey || "";
    }

    render() {
      this.shadowRoot.innerHTML = `
        <style>
          :host {
            display: inline-block;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            color: #F8FAFC;
          }

          .byok-trigger-btn {
            display: inline-flex;
            align-items: center;
            gap: 7px;
            background: rgba(14, 140, 228, 0.12);
            border: 1px solid rgba(56, 189, 248, 0.35);
            color: #38BDF8;
            padding: 5px 12px;
            border-radius: 20px;
            font-size: 0.78rem;
            font-weight: 600;
            cursor: pointer;
            transition: all 0.2s ease;
            box-shadow: 0 2px 5px rgba(0,0,0,0.25);
            user-select: none;
          }

          .byok-trigger-btn:hover {
            background: rgba(14, 140, 228, 0.22);
            border-color: #38BDF8;
            transform: translateY(-1px);
            box-shadow: 0 4px 10px rgba(56, 189, 248, 0.25);
          }

          .dot-active {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background-color: #10B981;
            box-shadow: 0 0 7px #10B981;
          }

          .dot-inactive {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background-color: #F59E0B;
            box-shadow: 0 0 5px #F59E0B;
          }

          .modal-backdrop {
            display: none;
            position: fixed;
            top: 0;
            left: 0;
            width: 100vw;
            height: 100vh;
            background: rgba(4, 7, 13, 0.78);
            backdrop-filter: blur(6px);
            z-index: 999999;
            align-items: center;
            justify-content: center;
          }

          .modal-backdrop.active {
            display: flex;
          }

          .modal-card {
            background: #0B101B;
            border: 1px solid rgba(56, 189, 248, 0.28);
            border-radius: 12px;
            width: 92%;
            max-width: 580px;
            max-height: 88vh;
            display: flex;
            flex-direction: column;
            box-shadow: 0 25px 50px rgba(0,0,0,0.85), 0 0 35px rgba(14, 140, 228, 0.15);
            overflow: hidden;
            animation: fadeInScale 0.2s cubic-bezier(0.16, 1, 0.3, 1);
          }

          @keyframes fadeInScale {
            from { opacity: 0; transform: scale(0.96); }
            to { opacity: 1; transform: scale(1); }
          }

          .modal-header {
            padding: 16px 22px;
            background: rgba(14, 140, 228, 0.08);
            border-bottom: 1px solid rgba(255, 255, 255, 0.08);
            display: flex;
            justify-content: space-between;
            align-items: center;
          }

          .modal-title {
            font-size: 0.95rem;
            font-weight: 700;
            color: #38BDF8;
            display: flex;
            align-items: center;
            gap: 8px;
          }

          .close-btn {
            background: none;
            border: none;
            color: #94A3B8;
            font-size: 1.25rem;
            line-height: 1;
            cursor: pointer;
            transition: color 0.15s;
          }

          .close-btn:hover { color: #F8FAFC; }

          .modal-body {
            padding: 20px 22px;
            display: flex;
            flex-direction: column;
            gap: 18px;
            overflow-y: auto;
          }

          .privacy-box {
            display: flex;
            align-items: flex-start;
            gap: 10px;
            background: rgba(14, 140, 228, 0.06);
            border: 1px solid rgba(56, 189, 248, 0.2);
            border-radius: 8px;
            padding: 10px 14px;
            font-size: 0.74rem;
            color: #BAE6FD;
            line-height: 1.45;
          }

          .section-title {
            font-size: 0.72rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            color: #94A3B8;
            margin-bottom: 8px;
          }

          /* Provider Grid */
          .providers-grid {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 8px;
          }

          .prov-card {
            background: #080D17;
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 8px;
            padding: 10px;
            cursor: pointer;
            transition: all 0.15s ease;
            position: relative;
            text-align: left;
          }

          .prov-card:hover {
            background: rgba(14, 140, 228, 0.1);
            border-color: rgba(56, 189, 248, 0.4);
          }

          .prov-card.selected {
            border-color: #38BDF8;
            background: rgba(14, 140, 228, 0.18);
            box-shadow: 0 0 10px rgba(56, 189, 248, 0.2);
          }

          .prov-name {
            font-size: 0.8rem;
            font-weight: 600;
            color: #F8FAFC;
            display: flex;
            align-items: center;
            justify-content: space-between;
          }

          .prov-hint {
            font-size: 0.68rem;
            color: #64748B;
            margin-top: 3px;
          }

          .saved-key-dot {
            width: 6px;
            height: 6px;
            border-radius: 50%;
            background: #10B981;
            display: none;
          }

          /* Models List */
          .models-list {
            display: flex;
            flex-direction: column;
            gap: 6px;
          }

          .model-option {
            display: flex;
            align-items: center;
            gap: 10px;
            background: #080D17;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 8px;
            padding: 10px 14px;
            cursor: pointer;
            transition: all 0.15s ease;
          }

          .model-option:hover {
            border-color: rgba(56, 189, 248, 0.35);
          }

          .model-option.active {
            border-color: #0E8CE4;
            background: rgba(14, 140, 228, 0.12);
          }

          .model-info {
            display: flex;
            justify-content: space-between;
            align-items: center;
            width: 100%;
          }

          .model-name {
            font-size: 0.82rem;
            font-weight: 600;
            color: #F8FAFC;
          }

          .model-tag {
            font-size: 0.72rem;
            color: #94A3B8;
            font-family: 'JetBrains Mono', monospace;
          }

          /* Input Fields */
          .input-box {
            background: #080D17;
            border: 1px solid rgba(255, 255, 255, 0.12);
            color: #F8FAFC;
            padding: 9px 12px;
            border-radius: 6px;
            font-size: 0.82rem;
            width: 100%;
            box-sizing: border-box;
            outline: none;
            transition: border-color 0.2s;
          }

          .input-box:focus {
            border-color: #38BDF8;
            box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.15);
          }

          .modal-footer {
            padding: 14px 22px;
            background: rgba(0, 0, 0, 0.3);
            border-top: 1px solid rgba(255, 255, 255, 0.08);
            display: flex;
            justify-content: flex-end;
            gap: 10px;
          }

          .btn-save {
            background: linear-gradient(135deg, #0E8CE4, #0284C7);
            color: #FFFFFF;
            border: none;
            border-radius: 6px;
            padding: 8px 18px;
            font-size: 0.82rem;
            font-weight: 600;
            cursor: pointer;
            transition: opacity 0.2s;
          }
          .btn-save:hover { opacity: 0.9; }

          .btn-cancel {
            background: transparent;
            color: #94A3B8;
            border: 1px solid rgba(255, 255, 255, 0.15);
            border-radius: 6px;
            padding: 8px 16px;
            font-size: 0.82rem;
            cursor: pointer;
          }
          .btn-cancel:hover { color: #FFF; border-color: #FFF; }
        </style>

        <button class="byok-trigger-btn" id="byok-trigger" type="button">
          <span id="byok-status-dot" class="dot-inactive"></span>
          <span>AI Settings</span>
        </button>

        <div class="modal-backdrop" id="byok-modal-backdrop">
          <div class="modal-card">
            <div class="modal-header">
              <div class="modal-title">
                <span>🔑 LLM Provider & Model Settings</span>
              </div>
              <button class="close-btn" id="close-modal">&times;</button>
            </div>

            <div class="modal-body">
              <div class="privacy-box">
                🛡️ Keys are stored <b>individually per provider</b> in your browser's <code>localStorage</code>. Switching providers preserves your existing keys without re-entering them.
              </div>

              <!-- 1. Active Provider -->
              <div>
                <div class="section-title">1. SELECT ACTIVE PROVIDER</div>
                <div class="providers-grid">
                  ${PROVIDER_LIST.map(p => `
                    <div class="prov-card" data-provider="${p.id}">
                      <div class="prov-name">
                        <span>${p.label}</span>
                        <span class="saved-key-dot" title="Key Saved"></span>
                      </div>
                      <div class="prov-hint">${p.hint}</div>
                    </div>
                  `).join('')}
                </div>
              </div>

              <!-- 2. Models List -->
              <div>
                <div class="section-title" id="sec2-label">2. SELECT MODEL</div>
                <div id="models-list" class="models-list"></div>
              </div>

              <!-- 3. Key Input -->
              <div>
                <div class="section-title" id="sec3-label">3. API KEY</div>
                <div style="position: relative; display: flex; align-items: center;">
                  <input type="password" id="llm-key-input" class="input-box" style="padding-right: 38px;" autocomplete="off" />
                  <button type="button" class="btn-toggle-eye" data-target="llm-key-input" title="Show/Hide Key" style="position: absolute; right: 10px; background: none; border: none; color: #94A3B8; cursor: pointer; padding: 4px; font-size: 0.9rem; line-height: 1; user-select: none;">
                    👁️
                  </button>
                </div>
              </div>

              <!-- 4. Tavily -->
              <div>
                <div class="section-title">🌐 WEB SEARCH (TAVILY AI) — OPTIONAL</div>
                <div style="position: relative; display: flex; align-items: center;">
                  <input type="password" id="tavily-key-input" class="input-box" placeholder="tvly-..." style="padding-right: 38px;" autocomplete="off" />
                  <button type="button" class="btn-toggle-eye" data-target="tavily-key-input" title="Show/Hide Key" style="position: absolute; right: 10px; background: none; border: none; color: #94A3B8; cursor: pointer; padding: 4px; font-size: 0.9rem; line-height: 1; user-select: none;">
                    👁️
                  </button>
                </div>
                <div style="color: #64748B; font-size: 0.7rem; margin-top: 4px;">
                  Used by Captain Quirk for live financial news and catalyst discovery.
                </div>
              </div>

              <!-- 5. Exa -->
              <div style="margin-top: 10px;">
                <div class="section-title">🌐 DEEP RESEARCH (EXA AI) — OPTIONAL (Deep Research Boost)</div>
                <div style="position: relative; display: flex; align-items: center;">
                  <input type="password" id="exa-key-input" class="input-box" placeholder="exa-..." style="padding-right: 38px;" autocomplete="off" />
                  <button type="button" class="btn-toggle-eye" data-target="exa-key-input" title="Show/Hide Key" style="position: absolute; right: 10px; background: none; border: none; color: #94A3B8; cursor: pointer; padding: 4px; font-size: 0.9rem; line-height: 1; user-select: none;">
                    👁️
                  </button>
                </div>
                <div style="color: #64748B; font-size: 0.7rem; margin-top: 4px;">
                  Enables parallel deep-web retrieval across institutional filings, whitepapers, and thematic research.
                </div>
              </div>
            </div>

            <div class="modal-footer">
              <button class="btn-cancel" id="cancel-btn" type="button">Cancel</button>
              <button class="btn-save" id="save-btn" type="button">Save & Activate</button>
            </div>
          </div>
        </div>
      `;
    }

    bindEvents() {
      const trigger = this.shadowRoot.getElementById("byok-trigger");
      const close = this.shadowRoot.getElementById("close-modal");
      const cancelBtn = this.shadowRoot.getElementById("cancel-btn");
      const backdrop = this.shadowRoot.getElementById("byok-modal-backdrop");
      const saveBtn = this.shadowRoot.getElementById("save-btn");

      if (trigger) trigger.addEventListener("click", () => this.openModal());
      if (close) close.addEventListener("click", () => this.closeModal());
      if (cancelBtn) cancelBtn.addEventListener("click", () => this.closeModal());
      if (backdrop) {
        backdrop.addEventListener("click", (e) => {
          if (e.target === backdrop) this.closeModal();
        });
      }

      // Close on Escape key
      window.addEventListener("keydown", (e) => {
        if (e.key === "Escape") this.closeModal();
      });

      // Show/Hide password toggles (eye icons)
      this.shadowRoot.querySelectorAll(".btn-toggle-eye").forEach(btn => {
        btn.addEventListener("click", () => {
          const targetId = btn.getAttribute("data-target");
          const input = this.shadowRoot.getElementById(targetId);
          if (input) {
            if (input.type === "password") {
              input.type = "text";
              btn.style.color = "#38BDF8";
            } else {
              input.type = "password";
              btn.style.color = "#94A3B8";
            }
          }
        });
      });

      // Provider selection
      this.shadowRoot.querySelectorAll(".prov-card").forEach(card => {
        card.addEventListener("click", () => {
          const pId = card.getAttribute("data-provider");
          this.selectedProvider = pId;
          this.syncModalState();
        });
      });

      // Save & Activate
      if (saveBtn) {
        saveBtn.addEventListener("click", () => {
          const prov = this.selectedProvider;
          const { keysMap, modelsMap } = loadState();

          const selectedRadio = this.shadowRoot.querySelector("input[name=model_choice]:checked");
          const selectedModel = selectedRadio ? selectedRadio.value : DEFAULT_MODELS[prov];
          const newKey = this.shadowRoot.getElementById("llm-key-input").value.trim();
          const newTavily = this.shadowRoot.getElementById("tavily-key-input").value.trim();
          const newExa = this.shadowRoot.getElementById("exa-key-input").value.trim();

          // Save active provider
          localStorage.setItem(ACTIVE_PROVIDER_STORAGE, prov);

          // Save keys map
          if (newKey) {
            keysMap[prov] = newKey;
          } else {
            delete keysMap[prov];
          }
          localStorage.setItem(MULTI_KEYS_STORAGE, JSON.stringify(keysMap));

          // Save models map
          modelsMap[prov] = selectedModel;
          localStorage.setItem(MULTI_MODELS_STORAGE, JSON.stringify(modelsMap));

          // Save Tavily
          if (newTavily) {
            localStorage.setItem(TAVILY_STORAGE, newTavily);
          } else {
            localStorage.removeItem(TAVILY_STORAGE);
          }

          // Save Exa
          if (newExa) {
            localStorage.setItem(EXA_STORAGE, newExa);
          } else {
            localStorage.removeItem(EXA_STORAGE);
          }

          window.dispatchEvent(new CustomEvent("rc-byok-updated"));
          this.closeModal();
        });
      }
    }
  }

  customElements.define("byok-settings", ByokSettings);
})();
