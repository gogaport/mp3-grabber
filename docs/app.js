(() => {
  const STORAGE_API_KEY = "mp3_grabber_api_base";

  const state = {
    mode: "audio", // "audio" | "video"
    apiBase: resolveInitialApiBase(),
    audioData: null,
    customCoverFile: null,
    customCoverObjectUrl: null,
    videoData: null,
    selectedQuality: 1080,
  };

  // DOM refs
  const els = {
    modeAudioBtn: document.getElementById("modeAudioBtn"),
    modeVideoBtn: document.getElementById("modeVideoBtn"),
    inspectForm: document.getElementById("inspectForm"),
    urlInput: document.getElementById("urlInput"),
    detectedBadge: document.getElementById("detectedBadge"),
    pasteBtn: document.getElementById("pasteBtn"),
    inspectBtn: document.getElementById("inspectBtn"),
    supportedServices: document.getElementById("supportedServices"),
    errorBox: document.getElementById("errorBox"),

    audioResult: document.getElementById("audioResult"),
    audioServiceTag: document.getElementById("audioServiceTag"),
    coverPickBtn: document.getElementById("coverPickBtn"),
    tgCoverImg: document.getElementById("tgCoverImg"),
    tgCoverFallback: document.getElementById("tgCoverFallback"),
    tgTitleLine: document.getElementById("tgTitleLine"),
    tgStats: document.getElementById("tgStats"),
    tgClock: document.getElementById("tgClock"),
    coverFileInput: document.getElementById("coverFileInput"),
    audioDownloadForm: document.getElementById("audioDownloadForm"),
    artistInput: document.getElementById("artistInput"),
    titleInput: document.getElementById("titleInput"),
    albumInput: document.getElementById("albumInput"),
    bitrateSelect: document.getElementById("bitrateSelect"),
    changeCoverBtn: document.getElementById("changeCoverBtn"),
    resetCoverBtn: document.getElementById("resetCoverBtn"),
    customCoverName: document.getElementById("customCoverName"),
    audioFilenamePreview: document.getElementById("audioFilenamePreview"),
    downloadMp3Btn: document.getElementById("downloadMp3Btn"),
    audioStatus: document.getElementById("audioStatus"),

    videoResult: document.getElementById("videoResult"),
    videoThumbImg: document.getElementById("videoThumbImg"),
    videoDurationBadge: document.getElementById("videoDurationBadge"),
    videoTitle: document.getElementById("videoTitle"),
    videoChannel: document.getElementById("videoChannel"),
    qualityGrid: document.getElementById("qualityGrid"),
    videoFormatSummary: document.getElementById("videoFormatSummary"),
    downloadMp4Btn: document.getElementById("downloadMp4Btn"),
    videoStatus: document.getElementById("videoStatus"),

    serverBtn: document.getElementById("serverBtn"),
    serverDot: document.getElementById("serverDot"),
    serverLabel: document.getElementById("serverLabel"),
    serverBanner: document.getElementById("serverBanner"),
    openServerModalFromBanner: document.getElementById("openServerModalFromBanner"),
    serverModal: document.getElementById("serverModal"),
    closeServerModal: document.getElementById("closeServerModal"),
    apiBaseInput: document.getElementById("apiBaseInput"),
    serverHealthMsg: document.getElementById("serverHealthMsg"),
    clearApiBaseBtn: document.getElementById("clearApiBaseBtn"),
    saveApiBaseBtn: document.getElementById("saveApiBaseBtn"),
  };

  function resolveInitialApiBase() {
    const saved = (localStorage.getItem(STORAGE_API_KEY) || "").trim();
    if (saved) return saved.replace(/\/+$/, "");
    const configured = (window.MP3_GRABBER_API_BASE || "").trim();
    if (configured) return configured.replace(/\/+$/, "");
    return "";
  }

  function apiUrl(path) {
    return `${state.apiBase}${path}`;
  }

  function isStaticHostWithoutApi() {
    const host = window.location.hostname;
    return (host.endsWith(".github.io") || window.location.protocol === "file:") && !state.apiBase;
  }

  function setButtonLoading(btn, loading, loadingText) {
    btn.disabled = loading;
    const label = btn.querySelector(".btn-label");
    const spinner = btn.querySelector(".spinner");
    if (loading) {
      if (!btn.dataset.origLabel) btn.dataset.origLabel = label.textContent;
      if (loadingText) label.textContent = loadingText;
      spinner.classList.remove("hidden");
    } else {
      if (btn.dataset.origLabel) label.textContent = btn.dataset.origLabel;
      spinner.classList.add("hidden");
    }
  }

  function showError(msg) {
    if (!msg) {
      els.errorBox.classList.add("hidden");
      els.errorBox.textContent = "";
      return;
    }
    els.errorBox.textContent = msg;
    els.errorBox.classList.remove("hidden");
  }

  function setStatus(el, msg, kind = "") {
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
      el.classList.remove("ok", "err");
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden", "ok", "err");
    if (kind) el.classList.add(kind);
  }

  function formatDuration(sec) {
    if (!sec || !Number.isFinite(sec)) return "—:—";
    const s = Math.max(0, Math.round(sec));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) {
      return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
    }
    return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }

  function estimateMp3Mb(durationSec, bitrateKbps) {
    if (!durationSec) return null;
    const bytes = (durationSec * bitrateKbps * 1000) / 8 + 80_000;
    return (bytes / (1024 * 1024)).toFixed(1);
  }

  function detectServiceName(urlStr) {
    try {
      const host = new URL(urlStr).hostname.toLowerCase().replace(/^www\./, "");
      if (["open.spotify.com", "spotify.com", "spotify.link", "spoti.fi"].includes(host)) return "Spotify";
      if (host.startsWith("music.yandex.")) return "Яндекс Музыка";
      if (host === "music.youtube.com") return "YouTube Music";
      if (["youtube.com", "m.youtube.com", "youtu.be"].includes(host)) return "YouTube";
      if (["soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"].includes(host)) return "SoundCloud";
      if (host === "music.apple.com") return "Apple Music";
      if (["deezer.com", "deezer.page.link", "link.deezer.com"].includes(host)) return "Deezer";
    } catch {
      return "";
    }
    return "";
  }

  function sanitizeDisplayFilename(name) {
    return name.replace(/[<>:"/\\|?*\x00-\x1f]+/g, " ").replace(/\s+/g, " ").trim() || "track";
  }

  function updateDetectedBadge() {
    const val = els.urlInput.value.trim();
    const label = detectServiceName(val);
    if (label) {
      els.detectedBadge.textContent = label;
      els.detectedBadge.classList.remove("hidden");
    } else {
      els.detectedBadge.classList.add("hidden");
    }
  }

  function switchMode(newMode) {
    state.mode = newMode;
    const isAudio = newMode === "audio";
    els.modeAudioBtn.classList.toggle("active", isAudio);
    els.modeAudioBtn.setAttribute("aria-selected", String(isAudio));
    els.modeVideoBtn.classList.toggle("active", !isAudio);
    els.modeVideoBtn.setAttribute("aria-selected", String(!isAudio));

    els.urlInput.placeholder = isAudio
      ? "Вставьте ссылку на трек (Spotify, Яндекс Музыка, YouTube Music, SoundCloud)..."
      : "Вставьте ссылку на видео YouTube (youtube.com или youtu.be)...";

    els.supportedServices.innerHTML = isAudio
      ? "<span>Spotify</span><span>Яндекс Музыка</span><span>YouTube Music</span><span>SoundCloud</span><span>Apple Music</span><span>Deezer</span>"
      : "<span>YouTube MP4</span><span>Full HD · 1080p</span><span>2K · 1440p</span><span>4K · 2160p</span>";

    showError("");
    els.audioResult.classList.toggle("hidden", !isAudio || !state.audioData);
    els.videoResult.classList.toggle("hidden", isAudio || !state.videoData);
  }

  function updateTelegramPreview() {
    const artist = els.artistInput.value.trim();
    const title = els.titleInput.value.trim() || "Название трека";
    const displayLine = artist ? `${artist} – ${title}` : title;
    els.tgTitleLine.textContent = displayLine;

    const duration = state.audioData?.duration;
    const bitrate = Number(els.bitrateSelect.value) || 320;
    const estMb = estimateMp3Mb(duration, bitrate);
    const durStr = formatDuration(duration);
    els.tgStats.textContent = estMb ? `${durStr}, ~${estMb} MB` : `${bitrate} kbps · MP3`;

    const now = new Date();
    els.tgClock.textContent = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`;

    els.audioFilenamePreview.textContent = `${sanitizeDisplayFilename(displayLine)}.mp3`;
  }

  function setCoverPreviewSrc(src) {
    if (src) {
      els.tgCoverImg.src = src;
      els.tgCoverImg.classList.remove("hidden");
      els.tgCoverFallback.classList.add("hidden");
    } else {
      els.tgCoverImg.removeAttribute("src");
      els.tgCoverImg.classList.add("hidden");
      els.tgCoverFallback.classList.remove("hidden");
    }
  }

  function clearCustomCover() {
    state.customCoverFile = null;
    if (state.customCoverObjectUrl) {
      URL.revokeObjectURL(state.customCoverObjectUrl);
      state.customCoverObjectUrl = null;
    }
    els.coverFileInput.value = "";
    els.resetCoverBtn.classList.add("hidden");
    els.customCoverName.textContent = "";
    if (state.audioData?.cover_url) {
      setCoverPreviewSrc(apiUrl(`/api/cover-proxy?url=${encodeURIComponent(state.audioData.cover_url)}`));
    } else {
      setCoverPreviewSrc("");
    }
  }

  function renderAudioResult(data) {
    state.audioData = data;
    clearCustomCover();

    els.audioServiceTag.textContent = data.service_label || "Audio";
    els.artistInput.value = data.artist || "";
    els.titleInput.value = data.title || "";
    els.albumInput.value = data.album || "";

    if (data.cover_url) {
      setCoverPreviewSrc(apiUrl(`/api/cover-proxy?url=${encodeURIComponent(data.cover_url)}`));
    } else {
      setCoverPreviewSrc("");
    }

    updateTelegramPreview();
    setStatus(els.audioStatus, "");
    els.videoResult.classList.add("hidden");
    els.audioResult.classList.remove("hidden");
  }

  function formatSizeMb(mb) {
    if (!mb || !Number.isFinite(mb)) return "MP4";
    if (mb >= 1024) return `~${(mb / 1024).toFixed(1)} GB`;
    return `~${mb} MB`;
  }

  function updateVideoLimitState() {
    const data = state.videoData;
    if (!data) return;
    const maxDur = data.max_video_duration_sec || 7200;
    const maxMb = data.max_video_size_mb || 1500;
    const activeQ = (data.qualities || []).find((q) => q.height === state.selectedQuality);

    if (data.is_live) {
      els.downloadMp4Btn.disabled = true;
      setStatus(els.videoStatus, "Прямые трансляции нельзя скачать.", "err");
      return;
    }
    if (data.duration && maxDur > 0 && data.duration > maxDur) {
      els.downloadMp4Btn.disabled = true;
      const hrs = Math.round(maxDur / 3600);
      setStatus(els.videoStatus, `Видео слишком длинное — лимит сервера ${hrs} ч.`, "err");
      return;
    }
    if (activeQ?.est_size_mb && maxMb > 0 && activeQ.est_size_mb > maxMb) {
      els.downloadMp4Btn.disabled = true;
      const limitStr = maxMb >= 1024 ? `${(maxMb / 1024).toFixed(1)} ГБ` : `${maxMb} МБ`;
      setStatus(
        els.videoStatus,
        `Выбранное качество (${formatSizeMb(activeQ.est_size_mb)}) превышает лимит сервера (${limitStr}). Выберите качество пониже.`,
        "err"
      );
      return;
    }

    els.downloadMp4Btn.disabled = false;
    setStatus(els.videoStatus, "");
  }

  function renderVideoResult(data) {
    state.videoData = data;
    state.selectedQuality = data.default_quality || 1080;

    els.videoThumbImg.src = data.thumbnail
      ? apiUrl(`/api/cover-proxy?url=${encodeURIComponent(data.thumbnail)}`)
      : "";
    els.videoTitle.textContent = data.title || "YouTube Video";
    els.videoChannel.textContent = data.channel || "";

    if (data.duration) {
      els.videoDurationBadge.textContent = formatDuration(data.duration);
      els.videoDurationBadge.classList.remove("hidden");
    } else {
      els.videoDurationBadge.classList.add("hidden");
    }

    els.qualityGrid.innerHTML = "";
    for (const q of data.qualities || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `quality-option${q.height === state.selectedQuality ? " selected" : ""}`;
      btn.dataset.height = String(q.height);
      btn.innerHTML = `
        <span class="quality-title">${q.label}</span>
        <span class="quality-sub">${formatSizeMb(q.est_size_mb)}</span>
      `;
      btn.addEventListener("click", () => {
        state.selectedQuality = q.height;
        els.qualityGrid.querySelectorAll(".quality-option").forEach((el) => {
          el.classList.toggle("selected", el === btn);
        });
        els.videoFormatSummary.textContent = `MP4 · ${q.label}`;
        updateVideoLimitState();
      });
      els.qualityGrid.appendChild(btn);
    }

    const activeQ = (data.qualities || []).find((q) => q.height === state.selectedQuality);
    els.videoFormatSummary.textContent = `MP4 · ${activeQ ? activeQ.label : `${state.selectedQuality}p`}`;
    updateVideoLimitState();
    els.audioResult.classList.add("hidden");
    els.videoResult.classList.remove("hidden");
  }

  function extractFilenameFromHeader(disposition, fallback) {
    if (!disposition) return fallback;
    const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match) {
      try {
        return decodeURIComponent(utf8Match[1]);
      } catch {
        // fall through
      }
    }
    const plainMatch = disposition.match(/filename="([^"]+)"/i);
    return plainMatch ? plainMatch[1] : fallback;
  }

  async function parseErrorResponse(resp) {
    try {
      const data = await resp.json();
      if (data?.detail) return String(data.detail);
    } catch {
      // ignore
    }
    return `Ошибка сервера (HTTP ${resp.status}).`;
  }

  function triggerBrowserDownload(blob, filename) {
    const objectUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 10_000);
  }

  async function checkServerHealth(showModalMsg = false) {
    if (isStaticHostWithoutApi()) {
      els.serverDot.className = "status-dot offline";
      els.serverLabel.textContent = "Указать сервер";
      els.serverBanner.classList.remove("hidden");
      return false;
    }

    try {
      const resp = await fetch(apiUrl("/api/health"), { method: "GET" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.status === "ok") {
        els.serverDot.className = "status-dot online";
        els.serverLabel.textContent = state.apiBase ? "Подключён" : "Сервер онлайн";
        els.serverBanner.classList.add("hidden");
        if (showModalMsg) {
          setStatus(els.serverHealthMsg, "Сервер доступен и готов к работе.", "ok");
        }
        return true;
      }
      throw new Error("Некорректный ответ");
    } catch {
      els.serverDot.className = "status-dot offline";
      els.serverLabel.textContent = "Нет связи";
      if (window.location.hostname.endsWith(".github.io")) {
        els.serverBanner.classList.remove("hidden");
      }
      if (showModalMsg) {
        setStatus(els.serverHealthMsg, "Не удалось подключиться к серверу. Проверьте URL и CORS.", "err");
      }
      return false;
    }
  }

  // Event listeners
  els.modeAudioBtn.addEventListener("click", () => switchMode("audio"));
  els.modeVideoBtn.addEventListener("click", () => switchMode("video"));

  els.urlInput.addEventListener("input", updateDetectedBadge);

  els.pasteBtn.addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        els.urlInput.value = text.trim();
        updateDetectedBadge();
        els.urlInput.focus();
      }
    } catch {
      els.urlInput.focus();
    }
  });

  els.inspectForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const url = els.urlInput.value.trim();
    if (!url) {
      showError("Вставьте ссылку на трек или видео.");
      return;
    }

    showError("");
    setButtonLoading(els.inspectBtn, true, "Ищем...");

    try {
      const resp = await fetch(apiUrl("/api/inspect"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, mode: state.mode }),
      });

      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp));
      }

      const data = await resp.json();
      if (state.mode === "video") {
        renderVideoResult(data);
      } else {
        renderAudioResult(data);
      }
    } catch (err) {
      const msg = err instanceof TypeError
        ? "Нет связи с сервером. Проверьте, запущен ли бэкенд (кнопка «Сервер» сверху)."
        : err.message;
      showError(msg);
    } finally {
      setButtonLoading(els.inspectBtn, false);
    }
  });

  // Live Telegram preview updates
  [els.artistInput, els.titleInput, els.albumInput, els.bitrateSelect].forEach((input) => {
    input.addEventListener("input", updateTelegramPreview);
    input.addEventListener("change", updateTelegramPreview);
  });

  // Custom cover upload
  const openCoverPicker = () => els.coverFileInput.click();
  els.coverPickBtn.addEventListener("click", openCoverPicker);
  els.changeCoverBtn.addEventListener("click", openCoverPicker);
  els.resetCoverBtn.addEventListener("click", clearCustomCover);

  els.coverFileInput.addEventListener("change", () => {
    const file = els.coverFileInput.files?.[0];
    if (!file) return;
    if (state.customCoverObjectUrl) URL.revokeObjectURL(state.customCoverObjectUrl);
    state.customCoverFile = file;
    state.customCoverObjectUrl = URL.createObjectURL(file);
    setCoverPreviewSrc(state.customCoverObjectUrl);
    els.resetCoverBtn.classList.remove("hidden");
    els.customCoverName.textContent = file.name;
  });

  els.tgCoverImg.addEventListener("error", () => {
    els.tgCoverImg.classList.add("hidden");
    els.tgCoverFallback.classList.remove("hidden");
  });

  // Download MP3
  els.audioDownloadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.audioData) return;

    const title = els.titleInput.value.trim();
    if (!title) {
      setStatus(els.audioStatus, "Укажите название трека.", "err");
      els.titleInput.focus();
      return;
    }

    setButtonLoading(els.downloadMp3Btn, true, "Готовим MP3...");
    setStatus(els.audioStatus, "Скачиваем аудио, обрезаем обложку в квадрат и записываем ID3v2.3 теги...");

    const formData = new FormData();
    formData.append("url", state.audioData.source_url || els.urlInput.value.trim());
    formData.append("service", state.audioData.service || "");
    formData.append("track_id", state.audioData.track_id || "");
    formData.append("title", title);
    formData.append("artist", els.artistInput.value.trim());
    formData.append("album", els.albumInput.value.trim());
    formData.append("cover_url", state.audioData.cover_url || "");
    formData.append("bitrate", els.bitrateSelect.value || "320");
    if (state.audioData.duration) {
      formData.append("duration", String(state.audioData.duration));
    }
    if (state.customCoverFile) {
      formData.append("cover_file", state.customCoverFile);
    }

    try {
      const resp = await fetch(apiUrl("/api/download/mp3"), {
        method: "POST",
        body: formData,
      });

      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp));
      }

      const blob = await resp.blob();
      const fallback = els.audioFilenamePreview.textContent || "track.mp3";
      const filename = extractFilenameFromHeader(resp.headers.get("Content-Disposition"), fallback);
      triggerBrowserDownload(blob, filename);
      setStatus(els.audioStatus, `Готово: ${filename}`, "ok");
    } catch (err) {
      setStatus(els.audioStatus, err.message || "Не удалось скачать MP3.", "err");
    } finally {
      setButtonLoading(els.downloadMp3Btn, false);
    }
  });

  // Download MP4
  els.downloadMp4Btn.addEventListener("click", async () => {
    if (!state.videoData) return;

    setButtonLoading(els.downloadMp4Btn, true, "Собираем MP4...");
    setStatus(els.videoStatus, `Скачиваем видео (${state.selectedQuality}p) и склеиваем в MP4 — для 2K/4K это может занять немного времени...`);

    try {
      const resp = await fetch(apiUrl("/api/download/mp4"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: state.videoData.source_url || els.urlInput.value.trim(),
          quality: state.selectedQuality,
        }),
      });

      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp));
      }

      const blob = await resp.blob();
      const filename = extractFilenameFromHeader(
        resp.headers.get("Content-Disposition"),
        `video_${state.selectedQuality}p.mp4`
      );
      triggerBrowserDownload(blob, filename);
      setStatus(els.videoStatus, `Готово: ${filename}`, "ok");
    } catch (err) {
      setStatus(els.videoStatus, err.message || "Не удалось скачать MP4.", "err");
    } finally {
      setButtonLoading(els.downloadMp4Btn, false);
    }
  });

  // Server modal controls
  function openServerModal() {
    els.apiBaseInput.value = state.apiBase;
    setStatus(els.serverHealthMsg, "");
    els.serverModal.classList.remove("hidden");
    els.apiBaseInput.focus();
  }

  function closeServerModal() {
    els.serverModal.classList.add("hidden");
  }

  els.serverBtn.addEventListener("click", openServerModal);
  els.openServerModalFromBanner.addEventListener("click", openServerModal);
  els.closeServerModal.addEventListener("click", closeServerModal);
  els.serverModal.addEventListener("click", (e) => {
    if (e.target === els.serverModal) closeServerModal();
  });

  els.clearApiBaseBtn.addEventListener("click", async () => {
    state.apiBase = "";
    localStorage.removeItem(STORAGE_API_KEY);
    els.apiBaseInput.value = "";
    await checkServerHealth(true);
  });

  els.saveApiBaseBtn.addEventListener("click", async () => {
    const val = els.apiBaseInput.value.trim().replace(/\/+$/, "");
    state.apiBase = val;
    if (val) {
      localStorage.setItem(STORAGE_API_KEY, val);
    } else {
      localStorage.removeItem(STORAGE_API_KEY);
    }
    const ok = await checkServerHealth(true);
    if (ok) {
      setTimeout(closeServerModal, 600);
    }
  });

  // Initial health check
  checkServerHealth(false);
})();
