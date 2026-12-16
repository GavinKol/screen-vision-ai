(() => {
  const loginView = document.getElementById("login-view");
  const appView = document.getElementById("app-view");
  const loginForm = document.getElementById("login-form");
  const loginUsername = document.getElementById("login-username");
  const loginPassword = document.getElementById("login-password");
  const loginError = document.getElementById("login-error");
  const setupWarning = document.getElementById("setup-warning");

  const shareBtn = document.getElementById("share-btn");
  const shareCtaBtn = document.getElementById("share-cta-btn");
  const freezeBtn = document.getElementById("freeze-btn");
  const qualitySelect = document.getElementById("quality-select");
  const screenVideo = document.getElementById("screen-video");
  const freezeCanvas = document.getElementById("freeze-canvas");
  const captureCanvas = document.getElementById("capture-canvas");
  const emptyStage = document.getElementById("empty-stage");
  const screenResBadge = document.getElementById("screen-res-badge");
  const liveDot = document.getElementById("live-dot");

  const pastedPreviewWrap = document.getElementById("pasted-preview-wrap");
  const pastedPreviewImg = document.getElementById("pasted-preview-img");
  const clearPastedBtn = document.getElementById("clear-pasted-btn");

  const attachFrameCb = document.getElementById("attach-frame-cb");
  const autowatchCb = document.getElementById("autowatch-cb");
  const autowatchInterval = document.getElementById("autowatch-interval");

  const chatMessages = document.getElementById("chat-messages");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const sendBtn = document.getElementById("send-btn");
  const clearChatBtn = document.getElementById("clear-chat-btn");
  const micBtn = document.getElementById("mic-btn");
  const ttsToggle = document.getElementById("tts-toggle");
  const modelSelect = document.getElementById("model-select");
  const activeSlotBadge = document.getElementById("active-slot-badge");
  const logoutBtn = document.getElementById("logout-btn");
  const popoutBtn = document.getElementById("popout-btn");
  const panelPopoutBtn = document.getElementById("panel-popout-btn");
  const dockBackBtn = document.getElementById("dock-back-btn");
  const chatSlot = document.getElementById("chat-slot");
  const chatPanel = document.getElementById("chat-panel");
  const popoutPlaceholder = document.getElementById("popout-placeholder");

  const keysBtn = document.getElementById("keys-btn");
  const poolDot = document.getElementById("pool-dot");
  const poolLabel = document.getElementById("pool-label");
  const keysModal = document.getElementById("keys-modal");
  const closeKeysModal = document.getElementById("close-keys-modal");
  const slotsList = document.getElementById("slots-list");
  const resetCooldownsBtn = document.getElementById("reset-cooldowns-btn");
  const addKeysForm = document.getElementById("add-keys-form");
  const newKeyProvider = document.getElementById("new-key-provider");
  const newKeysInput = document.getElementById("new-keys-input");

  let mediaStream = null;
  let isFrozen = false;
  let pastedDataUrl = null;
  let chatHistory = [];
  let isStreaming = false;
  let ttsEnabled = false;
  let autowatchTimer = null;
  let pipWindow = null;

  // --- Safe lightweight Markdown formatter ---
  function escapeHtml(str) {
    return str
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMarkdown(raw) {
    let text = escapeHtml(raw || "");
    // Fenced code blocks
    text = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
      return `<pre><code>${code.trimEnd()}</code></pre>`;
    });
    // Inline code
    text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    // Bold
    text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    // Line breaks outside <pre>
    const parts = text.split(/(<pre><code>[\s\S]*?<\/code><\/pre>)/g);
    return parts
      .map((part) => {
        if (part.startsWith("<pre>")) return part;
        return part
          .split(/\n{2,}/)
          .map((para) => `<p>${para.replace(/\n/g, "<br/>")}</p>`)
          .join("");
      })
      .join("");
  }

  // --- Auth & Initialization ---
  async function checkAuth() {
    try {
      const res = await fetch("/api/auth/me");
      const data = await res.json();
      if (!data.password_configured) {
        setupWarning.classList.remove("hidden");
        if (data.expected_username_hint) {
          loginUsername.value = data.expected_username_hint;
        }
      } else {
        setupWarning.classList.add("hidden");
      }

      if (data.authenticated) {
        showWorkspace();
      } else {
        showLogin();
      }
    } catch {
      showLogin();
    }
  }

  function showLogin() {
    appView.classList.add("hidden");
    loginView.classList.remove("hidden");
    stopScreenShare();
  }

  async function showWorkspace() {
    loginView.classList.add("hidden");
    appView.classList.remove("hidden");
    await Promise.all([refreshPoolStatus(), loadModels()]);
  }

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    loginError.classList.add("hidden");
    const submitBtn = document.getElementById("login-submit");
    submitBtn.disabled = true;
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: loginUsername.value.trim(),
          password: loginPassword.value,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        loginError.textContent = data.detail || "Login failed.";
        loginError.classList.remove("hidden");
        return;
      }
      loginPassword.value = "";
      await showWorkspace();
    } catch {
      loginError.textContent = "Network error connecting to server.";
      loginError.classList.remove("hidden");
    } finally {
      submitBtn.disabled = false;
    }
  });

  logoutBtn.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    showLogin();
  });

  // --- Pool & Models ---
  async function refreshPoolStatus() {
    try {
      const res = await fetch("/api/pool/status");
      if (res.status === 401) return showLogin();
      const data = await res.json();
      poolLabel.textContent = `Keys: ${data.healthy_keys}/${data.total_keys}`;
      if (data.healthy_keys > 0) {
        poolDot.classList.add("ok");
      } else {
        poolDot.classList.remove("ok");
      }
      renderSlotsModal(data.slots || []);
    } catch {
      // ignore transient errors
    }
  }

  async function loadModels() {
    try {
      const res = await fetch("/api/models");
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.models) && data.models.length > 0) {
        const current = modelSelect.value;
        modelSelect.innerHTML = "";
        data.models.forEach((m) => {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          modelSelect.appendChild(opt);
        });
        if (data.models.includes(current)) {
          modelSelect.value = current;
        }
      }
    } catch {
      // keep default
    }
  }

  function renderSlotsModal(slots) {
    if (!slots.length) {
      slotsList.innerHTML = `<div class="alert-box warning">No API keys loaded yet. Add keys below or set <code>GEMINI_API_KEYS</code> in Render Environment Variables.</div>`;
      return;
    }
    slotsList.innerHTML = "";
    slots.forEach((s) => {
      const item = document.createElement("div");
      item.className = "slot-item";
      const statusBadge = s.healthy
        ? `<span style="color:var(--success)">● Ready</span>`
        : `<span style="color:var(--warning)">⏳ Cooling (${s.cooldown_remaining_s}s)</span>`;
      const latency = s.last_latency_ms ? ` • ${s.last_latency_ms}ms` : "";
      const errNote = s.last_error ? `<div style="color:#fca5a5;font-size:0.74rem;">Last error: ${escapeHtml(s.last_error)}</div>` : "";
      item.innerHTML = `
        <div class="slot-info">
          <div><strong>${escapeHtml(s.slot_id)}</strong> (${escapeHtml(s.masked)}) ${statusBadge}</div>
          <div class="slot-stats">Reqs: ${s.total_requests} • Failures: ${s.total_failures}${latency} • Source: ${escapeHtml(s.source)}</div>
          ${errNote}
        </div>
        <button type="button" class="btn btn-danger btn-xs" data-remove="${escapeHtml(s.slot_id)}">Remove</button>
      `;
      slotsList.appendChild(item);
    });

    slotsList.querySelectorAll("[data-remove]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-remove");
        await fetch(`/api/pool/keys/${encodeURIComponent(id)}`, { method: "DELETE" });
        await refreshPoolStatus();
      });
    });
  }

  keysBtn.addEventListener("click", async () => {
    await refreshPoolStatus();
    keysModal.classList.remove("hidden");
  });

  closeKeysModal.addEventListener("click", () => keysModal.classList.add("hidden"));
  keysModal.addEventListener("click", (e) => {
    if (e.target === keysModal) keysModal.classList.add("hidden");
  });

  resetCooldownsBtn.addEventListener("click", async () => {
    await fetch("/api/pool/reset-cooldowns", { method: "POST" });
    await refreshPoolStatus();
  });

  addKeysForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = newKeysInput.value.trim();
    if (!raw) return;
    await fetch("/api/pool/keys", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        keys: raw,
        provider: newKeyProvider.value,
      }),
    });
    newKeysInput.value = "";
    await Promise.all([refreshPoolStatus(), loadModels()]);
  });

  // --- Screen Sharing & Frame Capture ---
  async function startScreenShare() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
      alert("Screen sharing requires a desktop browser over HTTPS (or localhost). You can still paste screenshots with Ctrl+V!");
      return;
    }
    try {
      stopScreenShare();
      mediaStream = await navigator.mediaDevices.getDisplayMedia({
        video: {
          cursor: "always",
          frameRate: { ideal: 15, max: 30 },
        },
        audio: false,
      });

      clearPastedImage();
      screenVideo.srcObject = mediaStream;
      await screenVideo.play();

      emptyStage.classList.add("hidden");
      freezeCanvas.classList.add("hidden");
      screenVideo.classList.remove("hidden");
      isFrozen = false;
      freezeBtn.disabled = false;
      freezeBtn.textContent = "❄ Freeze";
      shareBtn.textContent = "🔄 Switch Screen";
      liveDot.classList.add("live");
      attachFrameCb.checked = true;

      const track = mediaStream.getVideoTracks()[0];
      const updateBadge = () => {
        const vw = screenVideo.videoWidth;
        const vh = screenVideo.videoHeight;
        if (vw && vh) {
          screenResBadge.textContent = `Live ${vw}×${vh}`;
        } else {
          screenResBadge.textContent = "Live";
        }
      };
      screenVideo.onloadedmetadata = updateBadge;
      setTimeout(updateBadge, 400);

      track.addEventListener("ended", () => {
        stopScreenShare();
      });
    } catch (err) {
      if (err && err.name !== "NotAllowedError") {
        alert("Could not start screen share: " + err.message);
      }
    }
  }

  function stopScreenShare() {
    if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
    }
    screenVideo.srcObject = null;
    screenVideo.classList.add("hidden");
    freezeCanvas.classList.add("hidden");
    isFrozen = false;
    freezeBtn.disabled = true;
    freezeBtn.textContent = "❄ Freeze";
    shareBtn.textContent = "🖥 Share Screen";
    liveDot.classList.remove("live");
    screenResBadge.textContent = pastedDataUrl ? "Pasted Image" : "Not sharing";
    if (!pastedDataUrl) {
      emptyStage.classList.remove("hidden");
    }
  }

  function toggleFreeze() {
    if (!mediaStream) return;
    if (!isFrozen) {
      const vw = screenVideo.videoWidth || 1280;
      const vh = screenVideo.videoHeight || 720;
      freezeCanvas.width = vw;
      freezeCanvas.height = vh;
      const ctx = freezeCanvas.getContext("2d");
      ctx.drawImage(screenVideo, 0, 0, vw, vh);
      screenVideo.classList.add("hidden");
      freezeCanvas.classList.remove("hidden");
      isFrozen = true;
      freezeBtn.textContent = "▶ Resume Live";
      screenResBadge.textContent = `Frozen ${vw}×${vh}`;
    } else {
      freezeCanvas.classList.add("hidden");
      screenVideo.classList.remove("hidden");
      isFrozen = false;
      freezeBtn.textContent = "❄ Freeze";
      screenResBadge.textContent = `Live ${screenVideo.videoWidth}×${screenVideo.videoHeight}`;
    }
  }

  shareBtn.addEventListener("click", startScreenShare);
  shareCtaBtn.addEventListener("click", startScreenShare);
  freezeBtn.addEventListener("click", toggleFreeze);

  // Clipboard Ctrl+V screenshot support
  window.addEventListener("paste", (e) => {
    const items = e.clipboardData?.items || [];
    for (const item of items) {
      if (item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (!file) continue;
        const reader = new FileReader();
        reader.onload = () => {
          stopScreenShare();
          pastedDataUrl = reader.result;
          pastedPreviewImg.src = pastedDataUrl;
          emptyStage.classList.add("hidden");
          pastedPreviewWrap.classList.remove("hidden");
          screenResBadge.textContent = "Pasted Image";
          attachFrameCb.checked = true;
        };
        reader.readAsDataURL(file);
        break;
      }
    }
  });

  function clearPastedImage() {
    pastedDataUrl = null;
    pastedPreviewImg.removeAttribute("src");
    pastedPreviewWrap.classList.add("hidden");
    if (!mediaStream) {
      emptyStage.classList.remove("hidden");
      screenResBadge.textContent = "Not sharing";
    }
  }

  clearPastedBtn.addEventListener("click", clearPastedImage);

  function captureCurrentFrameBase64() {
    if (!attachFrameCb.checked) return null;

    if (pastedDataUrl) {
      return pastedDataUrl;
    }

    if (!mediaStream) return null;

    const source = isFrozen ? freezeCanvas : screenVideo;
    const srcW = isFrozen ? freezeCanvas.width : screenVideo.videoWidth;
    const srcH = isFrozen ? freezeCanvas.height : screenVideo.videoHeight;
    if (!srcW || !srcH) return null;

    const maxH = parseInt(qualitySelect.value, 10) || 1080;
    const scale = Math.min(1, maxH / srcH);
    const targetW = Math.round(srcW * scale);
    const targetH = Math.round(srcH * scale);

    captureCanvas.width = targetW;
    captureCanvas.height = targetH;
    const ctx = captureCanvas.getContext("2d");
    ctx.drawImage(source, 0, 0, targetW, targetH);

    const jpegQuality = maxH >= 1080 ? 0.86 : 0.76;
    return captureCanvas.toDataURL("image/jpeg", jpegQuality);
  }

  // --- Chat & Streaming ---
  function appendMessage(role, htmlContent, metaText = "") {
    const wrap = document.createElement("div");
    wrap.className = `msg ${role}`;
    const bubble = document.createElement("div");
    bubble.className = "msg-bubble";
    bubble.innerHTML = htmlContent;
    wrap.appendChild(bubble);

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.textContent = metaText;
    wrap.appendChild(meta);

    chatMessages.appendChild(wrap);
    chatMessages.scrollTop = chatMessages.scrollHeight;
    return { wrap, bubble, meta };
  }

  async function sendPrompt(promptText) {
    const trimmed = (promptText || "").trim();
    if (!trimmed || isStreaming) return;

    const frameDataUrl = captureCurrentFrameBase64();
    const attachedLabel = frameDataUrl ? "📸 Screen attached" : "Text only";

    appendMessage("user", `<p>${escapeHtml(trimmed)}</p>`, attachedLabel);
    chatInput.value = "";

    const assistantNode = appendMessage("assistant", "<p><em>Analyzing...</em></p>", "Routing to fastest key...");
    isStreaming = true;
    sendBtn.disabled = true;

    let accumulated = "";
    let slotMeta = null;

    try {
      const res = await fetch("/api/analyze/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          prompt: trimmed,
          history: chatHistory.slice(-10),
          image_base64: frameDataUrl,
          image_mime: "image/jpeg",
          model: modelSelect.value,
        }),
      });

      if (res.status === 401) {
        showLogin();
        return;
      }

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        assistantNode.bubble.innerHTML = `<p style="color:#fca5a5;">Error: ${escapeHtml(errData.detail || res.statusText)}</p>`;
        assistantNode.meta.textContent = "Failed";
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";

        for (const block of parts) {
          const line = block.trim();
          if (!line.startsWith("data:")) continue;
          const payloadStr = line.slice(5).trim();
          if (!payloadStr) continue;

          let evt;
          try {
            evt = JSON.parse(payloadStr);
          } catch {
            continue;
          }

          if (evt.type === "meta") {
            slotMeta = evt;
            const badgeText = `⚡ ${evt.slot_id} • ${evt.model} • ${evt.connect_ms}ms`;
            assistantNode.meta.textContent = badgeText;
            activeSlotBadge.textContent = `${evt.slot_id} (${evt.connect_ms}ms)`;
          } else if (evt.type === "delta") {
            accumulated += evt.text || "";
            assistantNode.bubble.innerHTML = renderMarkdown(accumulated);
            chatMessages.scrollTop = chatMessages.scrollHeight;
          } else if (evt.type === "done") {
            if (slotMeta) {
              assistantNode.meta.textContent = `⚡ ${slotMeta.slot_id} (${slotMeta.masked}) • ${slotMeta.model} • ${evt.total_ms}ms`;
            }
          } else if (evt.type === "error") {
            assistantNode.bubble.innerHTML = `<p style="color:#fca5a5;">${escapeHtml(evt.message)}</p>`;
            assistantNode.meta.textContent = "Key Pool Error";
          }
        }
      }

      if (accumulated) {
        chatHistory.push({ role: "user", text: trimmed });
        chatHistory.push({ role: "assistant", text: accumulated });
        if (ttsEnabled && "speechSynthesis" in window) {
          window.speechSynthesis.cancel();
          const plain = accumulated.replace(/[#*`_~]/g, "");
          const utter = new SpeechSynthesisUtterance(plain.slice(0, 650));
          window.speechSynthesis.speak(utter);
        }
      }
      refreshPoolStatus();
    } catch (err) {
      assistantNode.bubble.innerHTML = `<p style="color:#fca5a5;">Connection interrupted: ${escapeHtml(err.message)}</p>`;
    } finally {
      isStreaming = false;
      sendBtn.disabled = false;
    }
  }

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    sendPrompt(chatInput.value);
  });

  chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendPrompt(chatInput.value);
    }
  });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      sendPrompt(chip.getAttribute("data-prompt"));
    });
  });

  clearChatBtn.addEventListener("click", () => {
    chatHistory = [];
    chatMessages.innerHTML = `
      <div class="msg assistant">
        <div class="msg-bubble">Chat cleared. Ready for your next screen question!</div>
      </div>
    `;
  });

  // --- Always-on-Top Floating AI Assistant (Document Picture-in-Picture + Popup Fallback) ---
  function dockChatBack() {
    if (chatPanel.parentElement !== chatSlot) {
      chatSlot.appendChild(chatPanel);
    }
    chatPanel.style.height = "";
    chatPanel.style.borderRadius = "";
    popoutPlaceholder.classList.add("hidden");
    popoutBtn.textContent = "📌 Pop Out AI";
    panelPopoutBtn.textContent = "📌 Pop Out";
    if (pipWindow && !pipWindow.closed) {
      const win = pipWindow;
      pipWindow = null;
      win.close();
    }
    pipWindow = null;
  }

  async function togglePopoutAI() {
    if (pipWindow && !pipWindow.closed) {
      dockChatBack();
      return;
    }

    try {
      if ("documentPictureInPicture" in window) {
        pipWindow = await window.documentPictureInPicture.requestWindow({
          width: 420,
          height: 620,
        });
      } else {
        pipWindow = window.open(
          "",
          "ScreenVisionAIAssistant",
          "width=420,height=620,resizable=yes,scrollbars=yes"
        );
        if (!pipWindow) {
          alert("Please allow popups for this site to float the AI Assistant.");
          return;
        }
      }

      // Copy styles into the floating window
      const link = pipWindow.document.createElement("link");
      link.rel = "stylesheet";
      link.href = `${window.location.origin}/static/styles.css`;
      pipWindow.document.head.appendChild(link);
      pipWindow.document.title = "Screen Vision AI — Floating Assistant";
      pipWindow.document.body.style.margin = "0";
      pipWindow.document.body.style.height = "100vh";
      pipWindow.document.body.style.display = "flex";
      pipWindow.document.body.style.flexDirection = "column";

      chatPanel.style.height = "100vh";
      chatPanel.style.borderRadius = "0";
      pipWindow.document.body.appendChild(chatPanel);
      popoutPlaceholder.classList.remove("hidden");
      popoutBtn.textContent = "↙ Dock AI";
      panelPopoutBtn.textContent = "↙ Dock";

      pipWindow.addEventListener("pagehide", dockChatBack, { once: true });
      pipWindow.addEventListener("beforeunload", dockChatBack, { once: true });
    } catch (err) {
      dockChatBack();
      alert("Could not open floating AI window: " + err.message);
    }
  }

  popoutBtn.addEventListener("click", togglePopoutAI);
  panelPopoutBtn.addEventListener("click", togglePopoutAI);
  dockBackBtn.addEventListener("click", dockChatBack);

  // --- Auto-Watch Timer ---
  function updateAutowatch() {
    if (autowatchTimer) {
      clearInterval(autowatchTimer);
      autowatchTimer = null;
    }
    if (autowatchCb.checked) {
      const ms = parseInt(autowatchInterval.value, 10) || 20000;
      autowatchTimer = setInterval(() => {
        if (!isStreaming && (mediaStream || pastedDataUrl)) {
          sendPrompt("Briefly summarize what is currently active on my screen and point out anything important or new.");
        }
      }, ms);
    }
  }

  autowatchCb.addEventListener("change", updateAutowatch);
  autowatchInterval.addEventListener("change", updateAutowatch);

  // --- Voice Output (TTS) & Voice Input (STT) ---
  ttsToggle.addEventListener("click", () => {
    ttsEnabled = !ttsEnabled;
    ttsToggle.textContent = ttsEnabled ? "🔊 Voice On" : "🔊 Voice Off";
    if (!ttsEnabled && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
  });

  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SpeechRecognition) {
    const recognition = new SpeechRecognition();
    recognition.lang = "en-US";
    recognition.interimResults = false;
    let listening = false;

    micBtn.addEventListener("click", () => {
      if (listening) {
        recognition.stop();
        return;
      }
      recognition.start();
    });

    recognition.onstart = () => {
      listening = true;
      micBtn.classList.add("mic-listening");
    };
    recognition.onend = () => {
      listening = false;
      micBtn.classList.remove("mic-listening");
    };
    recognition.onresult = (event) => {
      const transcript = event.results[0]?.[0]?.transcript || "";
      if (transcript) {
        chatInput.value = transcript;
        sendPrompt(transcript);
      }
    };
  } else {
    micBtn.style.display = "none";
  }

  checkAuth();
})();
