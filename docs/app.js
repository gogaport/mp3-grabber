(() => {
  const STORAGE_API_KEY = "mp3_grabber_api_base";
  const STORAGE_PREFS_KEY = "mp3_grabber_prefs";
  const STORAGE_HISTORY_KEY = "mp3_grabber_history";
  const MAX_HISTORY_ITEMS = 15;

  const savedPrefs = loadPrefs();

  const state = {
    mode: "audio", // "audio" | "video" | "movie"
    apiBase: resolveInitialApiBase(),
    audioData: null,
    searchCandidates: [],
    selectedCandidateIdx: 0,
    collectionData: null,
    collectionAbort: null,
    collectionSessionFiles: new Map(), // trackIndex -> { name, bytes }
    collectionFailedIndices: [],
    customCoverFile: null,
    customCoverObjectUrl: null,
    videoData: null,
    selectedQuality: savedPrefs.videoQuality || 1080,
    activeVideoJobId: null,
    activeVideoEventSource: null,
    activeVideoPollTimer: null,
    previewUrl: "",
    previewButtonEl: null,
    previewUsedProxy: false,
    movieData: null,
    movieCandidates: [],
    selectedMovieIdx: 0,
  };

  const previewAudio = new Audio();
  previewAudio.preload = "none";

  // DOM refs
  const els = {
    modeAudioBtn: document.getElementById("modeAudioBtn"),
    modeVideoBtn: document.getElementById("modeVideoBtn"),
    modeMovieBtn: document.getElementById("modeMovieBtn"),
    inspectForm: document.getElementById("inspectForm"),
    urlInput: document.getElementById("urlInput"),
    detectedBadge: document.getElementById("detectedBadge"),
    pasteBtn: document.getElementById("pasteBtn"),
    inspectBtn: document.getElementById("inspectBtn"),
    supportedServices: document.getElementById("supportedServices"),
    historySection: document.getElementById("historySection"),
    historyList: document.getElementById("historyList"),
    clearHistoryBtn: document.getElementById("clearHistoryBtn"),
    errorBox: document.getElementById("errorBox"),

    audioResult: document.getElementById("audioResult"),
    audioServiceTag: document.getElementById("audioServiceTag"),
    tgPreviewPill: document.getElementById("tgPreviewPill"),
    searchAlternatives: document.getElementById("searchAlternatives"),
    toggleAltsBtn: document.getElementById("toggleAltsBtn"),
    altToggleLabel: document.getElementById("altToggleLabel"),
    altList: document.getElementById("altList"),
    tgStage: document.getElementById("tgStage"),
    coverPickBtn: document.getElementById("coverPickBtn"),
    tgPlayIcon: document.getElementById("tgPlayIcon"),
    tgPauseIcon: document.getElementById("tgPauseIcon"),
    tgCoverImg: document.getElementById("tgCoverImg"),
    tgCoverFallback: document.getElementById("tgCoverFallback"),
    tgTitleLine: document.getElementById("tgTitleLine"),
    tgStats: document.getElementById("tgStats"),
    tgClock: document.getElementById("tgClock"),
    tgHint: document.getElementById("tgHint"),
    coverFileInput: document.getElementById("coverFileInput"),
    audioDownloadForm: document.getElementById("audioDownloadForm"),
    artistInput: document.getElementById("artistInput"),
    swapArtistTitleBtn: document.getElementById("swapArtistTitleBtn"),
    titleInput: document.getElementById("titleInput"),
    albumInput: document.getElementById("albumInput"),
    bitrateSelect: document.getElementById("bitrateSelect"),
    changeCoverBtn: document.getElementById("changeCoverBtn"),
    downloadCoverBtn: document.getElementById("downloadCoverBtn"),
    resetCoverBtn: document.getElementById("resetCoverBtn"),
    customCoverName: document.getElementById("customCoverName"),
    audioFilenamePreview: document.getElementById("audioFilenamePreview"),
    downloadMp3Btn: document.getElementById("downloadMp3Btn"),
    audioStatus: document.getElementById("audioStatus"),

    collectionResult: document.getElementById("collectionResult"),
    colCoverImg: document.getElementById("colCoverImg"),
    colCoverFallback: document.getElementById("colCoverFallback"),
    colTypeBadge: document.getElementById("colTypeBadge"),
    colCountLabel: document.getElementById("colCountLabel"),
    colTitle: document.getElementById("colTitle"),
    colSubtitle: document.getElementById("colSubtitle"),
    colTruncatedNote: document.getElementById("colTruncatedNote"),
    colSelectAll: document.getElementById("colSelectAll"),
    colBitrateSelect: document.getElementById("colBitrateSelect"),
    colRetryFailedBtn: document.getElementById("colRetryFailedBtn"),
    colCancelBtn: document.getElementById("colCancelBtn"),
    colDownloadZipBtn: document.getElementById("colDownloadZipBtn"),
    colProgressWrap: document.getElementById("colProgressWrap"),
    colProgressFill: document.getElementById("colProgressFill"),
    colProgressText: document.getElementById("colProgressText"),
    colTrackList: document.getElementById("colTrackList"),
    colStatus: document.getElementById("colStatus"),

    videoResult: document.getElementById("videoResult"),
    videoThumbImg: document.getElementById("videoThumbImg"),
    videoDurationBadge: document.getElementById("videoDurationBadge"),
    videoTitle: document.getElementById("videoTitle"),
    videoChannel: document.getElementById("videoChannel"),
    qualityGrid: document.getElementById("qualityGrid"),
    videoProgressWrap: document.getElementById("videoProgressWrap"),
    videoProgressFill: document.getElementById("videoProgressFill"),
    videoProgressText: document.getElementById("videoProgressText"),
    videoProgressMeta: document.getElementById("videoProgressMeta"),
    videoFormatSummary: document.getElementById("videoFormatSummary"),
    videoRedownloadLink: document.getElementById("videoRedownloadLink"),
    videoCancelBtn: document.getElementById("videoCancelBtn"),
    downloadMp4Btn: document.getElementById("downloadMp4Btn"),
    videoStatus: document.getElementById("videoStatus"),

    movieResult: document.getElementById("movieResult"),
    movieLangPill: document.getElementById("movieLangPill"),
    movieCountPill: document.getElementById("movieCountPill"),
    movieAlternatives: document.getElementById("movieAlternatives"),
    toggleMovieAltsBtn: document.getElementById("toggleMovieAltsBtn"),
    movieAltToggleLabel: document.getElementById("movieAltToggleLabel"),
    movieAltList: document.getElementById("movieAltList"),
    moviePosterImg: document.getElementById("moviePosterImg"),
    moviePosterFallback: document.getElementById("moviePosterFallback"),
    movieTitle: document.getElementById("movieTitle"),
    movieMetaRow: document.getElementById("movieMetaRow"),
    movieGenres: document.getElementById("movieGenres"),
    movieOverview: document.getElementById("movieOverview"),
    movieBestWrap: document.getElementById("movieBestWrap"),
    movieEmptyNote: document.getElementById("movieEmptyNote"),
    movieFreeSection: document.getElementById("movieFreeSection"),
    movieFreeList: document.getElementById("movieFreeList"),
    movieSubSection: document.getElementById("movieSubSection"),
    movieSubList: document.getElementById("movieSubList"),
    movieCatalogSection: document.getElementById("movieCatalogSection"),
    movieCatalogList: document.getElementById("movieCatalogList"),
    movieStatus: document.getElementById("movieStatus"),
    movieSourcesNote: document.getElementById("movieSourcesNote"),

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

  function loadPrefs() {
    try {
      const raw = localStorage.getItem(STORAGE_PREFS_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function savePrefs(patch) {
    try {
      const next = { ...loadPrefs(), ...patch };
      localStorage.setItem(STORAGE_PREFS_KEY, JSON.stringify(next));
    } catch {
      // ignore storage errors
    }
  }

  function loadHistory() {
    try {
      const raw = localStorage.getItem(STORAGE_HISTORY_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  function addHistoryItem({ query, label, mode }) {
    const cleanQuery = (query || "").trim();
    const cleanLabel = (label || cleanQuery).trim();
    if (!cleanQuery) return;
    const item = {
      query: cleanQuery,
      label: cleanLabel.slice(0, 72),
      mode: mode === "video" || mode === "movie" ? mode : "audio",
      ts: Date.now(),
    };
    const items = loadHistory().filter(
      (entry) => !(entry.query === item.query && entry.mode === item.mode)
    );
    items.unshift(item);
    try {
      localStorage.setItem(STORAGE_HISTORY_KEY, JSON.stringify(items.slice(0, MAX_HISTORY_ITEMS)));
    } catch {
      // ignore
    }
    renderHistory();
  }

  function renderHistory() {
    const items = loadHistory();
    els.historyList.innerHTML = "";
    if (!items.length) {
      els.historySection.classList.add("hidden");
      return;
    }
    els.historySection.classList.remove("hidden");
    for (const entry of items.slice(0, 8)) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "history-chip";
      chip.title = entry.query;

      const kind = document.createElement("span");
      kind.className = "history-chip-kind";
      kind.textContent = entry.mode === "video" ? "MP4" : entry.mode === "movie" ? "КИНО" : "MP3";

      const txt = document.createElement("span");
      txt.className = "history-chip-text";
      txt.textContent = entry.label || entry.query;

      chip.append(kind, txt);
      chip.addEventListener("click", () => {
        if (state.mode !== entry.mode) switchMode(entry.mode);
        els.urlInput.value = entry.query;
        updateDetectedBadge();
        runInspect();
      });
      els.historyList.appendChild(chip);
    }
  }

  function applySavedPrefs() {
    if (savedPrefs.bitrate && ["192", "256", "320"].includes(String(savedPrefs.bitrate))) {
      els.bitrateSelect.value = String(savedPrefs.bitrate);
      els.colBitrateSelect.value = String(savedPrefs.bitrate);
    }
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
    if (state.mode === "movie") {
      els.detectedBadge.classList.add("hidden");
      return;
    }
    const val = els.urlInput.value.trim();
    const label = detectServiceName(val);
    if (label) {
      els.detectedBadge.textContent = label;
      els.detectedBadge.classList.remove("hidden");
    } else {
      els.detectedBadge.classList.add("hidden");
    }
  }

  // Shared audio preview player (native catalog preview + lazy prefetch/catalog fallback)
  let previewRequestSeq = 0;

  function setPreviewButtonLoading(btn, loading) {
    if (!btn) return;
    btn.classList.toggle("is-loading", loading);
    if (btn !== els.coverPickBtn) {
      btn.textContent = loading ? "…" : (btn.classList.contains("is-playing") ? "❚❚" : "▶");
    }
  }

  function setPreviewButtonPlaying(btn, playing) {
    if (!btn) return;
    btn.classList.remove("is-loading");
    btn.classList.toggle("is-playing", playing);
    if (btn === els.coverPickBtn) {
      els.tgPlayIcon.classList.toggle("hidden", playing);
      els.tgPauseIcon.classList.toggle("hidden", !playing);
    } else {
      btn.textContent = playing ? "❚❚" : "▶";
    }
  }

  function stopPreviewPlayback() {
    previewRequestSeq += 1;
    previewAudio.pause();
    previewAudio.removeAttribute("src");
    previewAudio.load();
    if (state.previewButtonEl) {
      setPreviewButtonLoading(state.previewButtonEl, false);
      setPreviewButtonPlaying(state.previewButtonEl, false);
    }
    state.previewUrl = "";
    state.previewButtonEl = null;
    state.previewUsedProxy = false;
  }

  function _canProxyPreview(url) {
    return /^https?:\/\//i.test(url) && !url.includes("/api/preview/");
  }

  function startResolvedPreviewPlayback(rawUrl, btnEl) {
    if (!rawUrl) return;
    const playUrl = rawUrl.startsWith("/") ? apiUrl(rawUrl) : rawUrl;
    state.previewUrl = rawUrl;
    state.previewButtonEl = btnEl;
    state.previewUsedProxy = false;
    setPreviewButtonPlaying(btnEl, true);
    previewAudio.src = playUrl;
    previewAudio.play().catch(() => {
      if (!state.previewUsedProxy && state.previewUrl === rawUrl && _canProxyPreview(rawUrl)) {
        state.previewUsedProxy = true;
        previewAudio.src = apiUrl(`/api/preview-proxy?url=${encodeURIComponent(rawUrl)}`);
        previewAudio.play().catch(() => stopPreviewPlayback());
      } else {
        stopPreviewPlayback();
      }
    });
  }

  async function toggleTrackPreview(track, btnEl, { allowPrefetchWait = false, statusEl = null } = {}) {
    if (!track || !btnEl) return;

    // Clicking the currently playing or loading button stops playback
    if (state.previewButtonEl === btnEl && (btnEl.classList.contains("is-playing") || btnEl.classList.contains("is-loading"))) {
      stopPreviewPlayback();
      return;
    }

    stopPreviewPlayback();

    if (track.preview_url) {
      startResolvedPreviewPlayback(track.preview_url, btnEl);
      return;
    }

    const reqId = ++previewRequestSeq;
    state.previewButtonEl = btnEl;
    setPreviewButtonLoading(btnEl, true);

    try {
      const resp = await fetch(apiUrl("/api/preview/resolve"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: track.source_url || "",
          service: track.service || "",
          artist: track.artist || "",
          title: track.title || "",
          duration: track.duration || null,
          allow_prefetch_wait: allowPrefetchWait,
        }),
      });
      if (reqId !== previewRequestSeq) return;
      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp));
      }
      const data = await resp.json();
      if (reqId !== previewRequestSeq) return;
      if (!data.audio_url) {
        throw new Error("Превью для этого трека недоступно.");
      }
      track.preview_url = data.audio_url;
      if (btnEl === els.coverPickBtn && els.tgPreviewPill) {
        els.tgPreviewPill.textContent = data.mode === "prefetch" ? "Полное аудио" : "Превью 30с";
        els.tgPreviewPill.classList.remove("hidden");
      }
      startResolvedPreviewPlayback(data.audio_url, btnEl);
    } catch (err) {
      if (reqId !== previewRequestSeq) return;
      stopPreviewPlayback();
      if (btnEl !== els.coverPickBtn) {
        btnEl.classList.add("is-unavailable");
        btnEl.title = err.message || "Превью недоступно";
      } else if (statusEl) {
        setStatus(statusEl, err.message || "Превью для этого трека недоступно.", "err");
      }
    }
  }

  previewAudio.addEventListener("ended", stopPreviewPlayback);
  previewAudio.addEventListener("error", () => {
    if (state.previewUrl && !state.previewUsedProxy && _canProxyPreview(state.previewUrl)) {
      const retryUrl = state.previewUrl;
      state.previewUsedProxy = true;
      previewAudio.src = apiUrl(`/api/preview-proxy?url=${encodeURIComponent(retryUrl)}`);
      previewAudio.play().catch(() => stopPreviewPlayback());
      return;
    }
    stopPreviewPlayback();
  });

  function switchMode(newMode) {
    stopPreviewPlayback();
    state.mode = newMode === "video" || newMode === "movie" ? newMode : "audio";
    const isAudio = state.mode === "audio";
    const isVideo = state.mode === "video";
    const isMovie = state.mode === "movie";

    els.modeAudioBtn.classList.toggle("active", isAudio);
    els.modeAudioBtn.setAttribute("aria-selected", String(isAudio));
    els.modeVideoBtn.classList.toggle("active", isVideo);
    els.modeVideoBtn.setAttribute("aria-selected", String(isVideo));
    els.modeMovieBtn.classList.toggle("active", isMovie);
    els.modeMovieBtn.setAttribute("aria-selected", String(isMovie));

    if (isAudio) {
      els.urlInput.placeholder = "Ссылка на трек/плейлист или «Исполнитель – Название»...";
      els.supportedServices.innerHTML =
        "<span>Spotify</span><span>Яндекс Музыка</span><span>YouTube Music</span><span>SoundCloud</span><span>Apple Music</span><span>Deezer</span>";
    } else if (isVideo) {
      els.urlInput.placeholder = "Вставьте ссылку на видео YouTube (youtube.com или youtu.be)...";
      els.supportedServices.innerHTML =
        "<span>YouTube MP4</span><span>Full HD · 1080p</span><span>2K · 1440p</span><span>4K · 2160p</span>";
    } else {
      els.urlInput.placeholder = "Название фильма или сериала (например, «Брат 1997» или «Интерстеллар»)...";
      els.supportedServices.innerHTML =
        "<span>YouTube · полные</span><span>Rutube</span><span>Archive.org</span><span>TMDB / JustWatch</span><span>Русский язык</span>";
    }

    updateDetectedBadge();
    showError("");
    els.audioResult.classList.toggle("hidden", !isAudio || !state.audioData);
    els.collectionResult.classList.toggle("hidden", !isAudio || !state.collectionData);
    els.videoResult.classList.toggle("hidden", !isVideo || !state.videoData);
    els.movieResult.classList.toggle("hidden", !isMovie || !state.movieData);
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

  function updateCoverActionVisibility() {
    const hasCover = Boolean(state.customCoverFile || state.audioData?.cover_url);
    els.downloadCoverBtn.classList.toggle("hidden", !hasCover);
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
    updateCoverActionVisibility();
  }

  function applyCustomCoverFile(file) {
    if (!file || !file.type.startsWith("image/")) {
      setStatus(els.audioStatus, "Выберите корректное изображение (JPEG, PNG или WebP).", "err");
      return;
    }
    if (state.customCoverObjectUrl) URL.revokeObjectURL(state.customCoverObjectUrl);
    state.customCoverFile = file;
    state.customCoverObjectUrl = URL.createObjectURL(file);
    setCoverPreviewSrc(state.customCoverObjectUrl);
    els.resetCoverBtn.classList.remove("hidden");
    els.customCoverName.textContent = file.name || "Обложка из буфера";
    setStatus(els.audioStatus, "");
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

  function triggerRemotePrefetch(track) {
    if (!track || !track.source_url) return;
    fetch(apiUrl("/api/prefetch"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: track.source_url,
        service: track.service || "",
        artist: track.artist || "",
        title: track.title || "",
        duration: track.duration || null,
      }),
    }).catch(() => {});
  }

  function applyAudioTrackToEditor(data) {
    stopPreviewPlayback();
    state.audioData = data;
    clearCustomCover();

    els.audioServiceTag.textContent = data.service_label || "Audio";
    els.artistInput.value = data.artist || "";
    els.titleInput.value = data.title || "";
    els.albumInput.value = data.album || "";

    const hasPreview = Boolean(data.preview_url);
    els.tgPreviewPill.textContent = hasPreview ? "Превью 30с" : "Прослушать";
    els.tgPreviewPill.classList.remove("hidden");
    els.coverPickBtn.title = "Нажмите, чтобы прослушать трек";
    els.tgHint.textContent =
      "Нажмите ▶ на обложке, чтобы прослушать трек. Перетащите картинку сюда или нажмите Ctrl+V, чтобы заменить обложку.";

    if (data.cover_url) {
      setCoverPreviewSrc(apiUrl(`/api/cover-proxy?url=${encodeURIComponent(data.cover_url)}`));
    } else {
      setCoverPreviewSrc("");
    }

    updateTelegramPreview();
    setStatus(els.audioStatus, "");
  }

  function renderSearchAlternatives(candidates, selectedIdx) {
    els.altList.innerHTML = "";
    if (!candidates || candidates.length <= 1) {
      els.searchAlternatives.classList.add("hidden");
      return;
    }

    els.searchAlternatives.classList.remove("hidden");
    els.altToggleLabel.textContent = `Не тот трек? Ещё варианты (${candidates.length})`;

    candidates.forEach((cand, idx) => {
      const row = document.createElement("div");
      row.className = `alt-item${idx === selectedIdx ? " is-selected" : ""}`;
      row.setAttribute("role", "listitem");

      if (cand.cover_url) {
        const img = document.createElement("img");
        img.className = "alt-cover";
        img.alt = "";
        img.loading = "lazy";
        img.src = apiUrl(`/api/cover-proxy?url=${encodeURIComponent(cand.cover_url)}`);
        img.addEventListener("error", () => {
          const fb = document.createElement("div");
          fb.className = "alt-cover-fallback";
          fb.textContent = "♪";
          img.replaceWith(fb);
        });
        row.appendChild(img);
      } else {
        const fb = document.createElement("div");
        fb.className = "alt-cover-fallback";
        fb.textContent = "♪";
        row.appendChild(fb);
      }

      const main = document.createElement("div");
      main.className = "alt-main";
      const tEl = document.createElement("div");
      tEl.className = "alt-title";
      tEl.textContent = cand.title || "Без названия";
      const sEl = document.createElement("div");
      sEl.className = "alt-sub";
      const srcTag = (cand.service_label || "").replace(/^Поиск\s*·\s*/, "");
      sEl.textContent = [cand.artist || "Неизвестный", srcTag].filter(Boolean).join(" · ");
      main.append(tEl, sEl);
      row.appendChild(main);

      if (cand.duration) {
        const dur = document.createElement("span");
        dur.className = "alt-dur";
        dur.textContent = formatDuration(cand.duration);
        row.appendChild(dur);
      }

      const playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "alt-play-btn";
      playBtn.textContent = "▶";
      playBtn.title = "Прослушать превью";
      playBtn.setAttribute("aria-label", "Прослушать превью");
      playBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleTrackPreview(cand, playBtn, { allowPrefetchWait: cand.service === "soundcloud" });
      });
      row.appendChild(playBtn);

      row.addEventListener("click", () => {
        if (state.selectedCandidateIdx === idx) return;
        state.selectedCandidateIdx = idx;
        applyAudioTrackToEditor(cand);
        triggerRemotePrefetch(cand);
        els.altList.querySelectorAll(".alt-item").forEach((el, i) => {
          el.classList.toggle("is-selected", i === idx);
        });
      });

      els.altList.appendChild(row);
    });
  }

  function renderAudioResult(data) {
    state.collectionData = null;
    const alts = Array.isArray(data.alternatives) ? data.alternatives : [];
    const primary = { ...data };
    delete primary.alternatives;
    state.searchCandidates = alts.length ? [primary, ...alts] : [primary];
    state.selectedCandidateIdx = 0;

    // Collapse alternatives by default unless multiple exist (show toggle bar; expand on click)
    els.toggleAltsBtn.setAttribute("aria-expanded", "false");
    els.altList.classList.add("hidden");
    renderSearchAlternatives(state.searchCandidates, 0);
    applyAudioTrackToEditor(primary);

    els.collectionResult.classList.add("hidden");
    els.videoResult.classList.add("hidden");
    els.movieResult.classList.add("hidden");
    els.audioResult.classList.remove("hidden");
  }

  // Zero-dependency PKZIP STORE archive builder (MP3s are already compressed; UTF-8 filenames supported).
  const CRC32_TABLE = (() => {
    const tbl = new Uint32Array(256);
    for (let i = 0; i < 256; i++) {
      let c = i;
      for (let k = 0; k < 8; k++) c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
      tbl[i] = c >>> 0;
    }
    return tbl;
  })();

  function crc32(bytes) {
    let c = 0xffffffff;
    for (let i = 0; i < bytes.length; i++) {
      c = CRC32_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
    }
    return (c ^ 0xffffffff) >>> 0;
  }

  function buildStoreZip(files) {
    const encoder = new TextEncoder();
    const usedNames = new Set();
    const localParts = [];
    const centralParts = [];
    let offset = 0;

    for (const file of files) {
      let name = file.name || "track.mp3";
      if (usedNames.has(name.toLowerCase())) {
        const dot = name.lastIndexOf(".");
        const base = dot > 0 ? name.slice(0, dot) : name;
        const ext = dot > 0 ? name.slice(dot) : "";
        let n = 2;
        while (usedNames.has(`${base} (${n})${ext}`.toLowerCase())) n++;
        name = `${base} (${n})${ext}`;
      }
      usedNames.add(name.toLowerCase());

      const nameBytes = encoder.encode(name);
      const data = file.bytes;
      const crc = crc32(data);
      const size = data.length;

      const localHeader = new Uint8Array(30 + nameBytes.length);
      const lv = new DataView(localHeader.buffer);
      lv.setUint32(0, 0x04034b50, true);
      lv.setUint16(4, 20, true); // version needed
      lv.setUint16(6, 0x0800, true); // UTF-8 filename flag
      lv.setUint16(8, 0, true); // method: STORE
      lv.setUint32(14, crc, true);
      lv.setUint32(18, size, true);
      lv.setUint32(22, size, true);
      lv.setUint16(26, nameBytes.length, true);
      localHeader.set(nameBytes, 30);

      localParts.push(localHeader, data);

      const centralHeader = new Uint8Array(46 + nameBytes.length);
      const cv = new DataView(centralHeader.buffer);
      cv.setUint32(0, 0x02014b50, true);
      cv.setUint16(4, 20, true);
      cv.setUint16(6, 20, true);
      cv.setUint16(8, 0x0800, true);
      cv.setUint16(10, 0, true);
      cv.setUint32(16, crc, true);
      cv.setUint32(20, size, true);
      cv.setUint32(24, size, true);
      cv.setUint16(28, nameBytes.length, true);
      cv.setUint32(42, offset, true);
      centralHeader.set(nameBytes, 46);
      centralParts.push(centralHeader);

      offset += localHeader.length + size;
    }

    const centralSize = centralParts.reduce((acc, part) => acc + part.length, 0);
    const eocd = new Uint8Array(22);
    const ev = new DataView(eocd.buffer);
    ev.setUint32(0, 0x06054b50, true);
    ev.setUint16(8, files.length, true);
    ev.setUint16(10, files.length, true);
    ev.setUint32(12, centralSize, true);
    ev.setUint32(16, offset, true);

    return new Blob([...localParts, ...centralParts, eocd], { type: "application/zip" });
  }

  function pluralTracks(n) {
    const abs = Math.abs(n) % 100;
    const last = abs % 10;
    if (abs > 10 && abs < 20) return `${n} треков`;
    if (last === 1) return `${n} трек`;
    if (last >= 2 && last <= 4) return `${n} трека`;
    return `${n} треков`;
  }

  function updateCollectionRetryButton() {
    const failedCount = state.collectionFailedIndices.length;
    if (failedCount > 0 && !state.collectionAbort) {
      els.colRetryFailedBtn.textContent = `Повторить ошибки (${failedCount})`;
      els.colRetryFailedBtn.classList.remove("hidden");
    } else {
      els.colRetryFailedBtn.classList.add("hidden");
    }
  }

  function updateCollectionSelectedButton() {
    const checks = Array.from(els.colTrackList.querySelectorAll(".col-track-check"));
    const selected = checks.filter((c) => c.checked).length;
    els.colSelectAll.checked = checks.length > 0 && selected === checks.length;
    els.colSelectAll.indeterminate = selected > 0 && selected < checks.length;
    const lbl = els.colDownloadZipBtn.querySelector(".btn-label");
    if (!state.collectionAbort && lbl) {
      lbl.textContent = selected > 0 ? `Скачать ZIP (${selected})` : "Выберите треки";
      els.colDownloadZipBtn.disabled = selected === 0;
    }
  }

  async function fetchSingleTrackMp3(track, bitrate, signal) {
    const formData = new FormData();
    formData.append("url", track.source_url || "");
    formData.append("service", track.service || "");
    formData.append("track_id", track.track_id || "");
    formData.append("title", track.title || "Track");
    formData.append("artist", track.artist || "");
    formData.append("album", track.album || "");
    formData.append("cover_url", track.cover_url || "");
    formData.append("bitrate", String(bitrate || 320));
    if (track.duration) formData.append("duration", String(track.duration));

    const resp = await fetch(apiUrl("/api/download/mp3"), {
      method: "POST",
      body: formData,
      signal,
    });
    if (!resp.ok) {
      throw new Error(await parseErrorResponse(resp));
    }
    const blob = await resp.blob();
    const fallback = `${sanitizeDisplayFilename(track.artist ? `${track.artist} – ${track.title}` : track.title)}.mp3`;
    const filename = extractFilenameFromHeader(resp.headers.get("Content-Disposition"), fallback);
    return { blob, filename };
  }

  function renderCollectionResult(data) {
    stopPreviewPlayback();
    if (state.collectionAbort) {
      state.collectionAbort.abort();
      state.collectionAbort = null;
    }
    state.collectionData = data;
    state.collectionSessionFiles = new Map();
    state.collectionFailedIndices = [];
    state.audioData = null;

    const kindLabel = data.collection_type === "album" ? "Альбом" : "Плейлист";
    els.colTypeBadge.textContent = `${kindLabel} · ${data.service_label || "Audio"}`;
    els.colTitle.textContent = data.title || kindLabel;
    els.colSubtitle.textContent = data.subtitle || "";
    const tracks = data.tracks || [];
    els.colCountLabel.textContent = pluralTracks(tracks.length);

    if (data.cover_url) {
      els.colCoverImg.src = apiUrl(`/api/cover-proxy?url=${encodeURIComponent(data.cover_url)}`);
      els.colCoverImg.classList.remove("hidden");
      els.colCoverFallback.classList.add("hidden");
    } else {
      els.colCoverImg.removeAttribute("src");
      els.colCoverImg.classList.add("hidden");
      els.colCoverFallback.classList.remove("hidden");
    }

    if (data.truncated) {
      els.colTruncatedNote.textContent = `Показаны первые ${tracks.length} из ${data.total_count} треков (лимит сервера на одну выгрузку).`;
      els.colTruncatedNote.classList.remove("hidden");
    } else {
      els.colTruncatedNote.classList.add("hidden");
    }

    els.colProgressWrap.classList.add("hidden");
    els.colProgressFill.style.width = "0%";
    els.colCancelBtn.classList.add("hidden");
    updateCollectionRetryButton();
    setStatus(els.colStatus, "");

    els.colTrackList.innerHTML = "";
    tracks.forEach((tr, idx) => {
      const row = document.createElement("div");
      row.className = "col-track-row";
      row.dataset.index = String(idx);
      row.setAttribute("role", "listitem");

      const check = document.createElement("input");
      check.type = "checkbox";
      check.className = "col-track-check";
      check.checked = true;
      check.dataset.index = String(idx);
      check.addEventListener("change", updateCollectionSelectedButton);

      const num = document.createElement("span");
      num.className = "col-track-num";
      num.textContent = String(idx + 1).padStart(2, "0");

      const main = document.createElement("div");
      main.className = "col-track-main";
      const tEl = document.createElement("div");
      tEl.className = "col-track-title";
      tEl.textContent = tr.title || "Без названия";
      const aEl = document.createElement("div");
      aEl.className = "col-track-artist";
      aEl.textContent = tr.artist || "Неизвестный исполнитель";
      main.append(tEl, aEl);

      const dur = document.createElement("span");
      dur.className = "col-track-dur";
      dur.textContent = tr.duration ? formatDuration(tr.duration) : "";

      const st = document.createElement("span");
      st.className = "col-track-state";

      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "col-track-dl";
      dlBtn.textContent = "MP3";
      dlBtn.title = "Скачать этот трек отдельно";
      dlBtn.addEventListener("click", async () => {
        dlBtn.disabled = true;
        row.classList.remove("is-err", "is-done");
        row.classList.add("is-active");
        st.className = "col-track-state";
        st.textContent = "…";
        try {
          const { blob, filename } = await fetchSingleTrackMp3(tr, els.colBitrateSelect.value);
          triggerBrowserDownload(blob, filename);
          row.classList.remove("is-active");
          row.classList.add("is-done");
          st.className = "col-track-state ok";
          st.textContent = "✓";
          st.title = filename;
        } catch (err) {
          row.classList.remove("is-active");
          row.classList.add("is-err");
          st.className = "col-track-state err";
          st.textContent = "✕";
          st.title = err.message || "Ошибка";
        } finally {
          dlBtn.disabled = false;
        }
      });

      row.append(check, num, main);
      const playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "col-track-play";
      playBtn.textContent = "▶";
      playBtn.title = "Превью 30 сек";
      playBtn.setAttribute("aria-label", "Прослушать превью");
      playBtn.addEventListener("click", () =>
        toggleTrackPreview(tr, playBtn, { allowPrefetchWait: false })
      );
      row.appendChild(playBtn);
      row.append(dur, st, dlBtn);
      els.colTrackList.appendChild(row);
    });

    updateCollectionSelectedButton();
    els.audioResult.classList.add("hidden");
    els.videoResult.classList.add("hidden");
    els.movieResult.classList.add("hidden");
    els.collectionResult.classList.remove("hidden");
  }

  async function runCollectionBatch(indicesToDownload, isRetry) {
    const data = state.collectionData;
    if (!data || state.collectionAbort || !indicesToDownload.length) return;

    const controller = new AbortController();
    state.collectionAbort = controller;
    const bitrate = els.colBitrateSelect.value || "320";
    const total = indicesToDownload.length;

    if (!isRetry) {
      state.collectionSessionFiles = new Map();
    }
    state.collectionFailedIndices = [];

    els.colDownloadZipBtn.disabled = true;
    els.colDownloadZipBtn.querySelector(".spinner").classList.remove("hidden");
    els.colDownloadZipBtn.querySelector(".btn-label").textContent = isRetry ? "Повторяем..." : "Скачиваем...";
    els.colRetryFailedBtn.classList.add("hidden");
    els.colCancelBtn.classList.remove("hidden");
    els.colProgressWrap.classList.remove("hidden");
    els.colProgressFill.style.width = "2%";
    setStatus(els.colStatus, "");

    const newFailed = [];
    let doneCount = 0;
    let nextCursor = 0;
    const CONCURRENCY = Math.min(2, total);

    async function worker() {
      while (true) {
        if (controller.signal.aborted) break;
        const pos = nextCursor++;
        if (pos >= total) break;

        const idx = indicesToDownload[pos];
        const tr = data.tracks[idx];
        const row = els.colTrackList.querySelector(`.col-track-row[data-index="${idx}"]`);
        const st = row?.querySelector(".col-track-state");
        const label = tr.artist ? `${tr.artist} – ${tr.title}` : tr.title;

        els.colProgressText.textContent = `Скачиваем (${doneCount}/${total}): ${label}`;
        if (row) {
          row.classList.remove("is-done", "is-err");
          row.classList.add("is-active");
          row.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
        if (st) {
          st.className = "col-track-state";
          st.textContent = "…";
        }

        try {
          const { blob, filename } = await fetchSingleTrackMp3(tr, bitrate, controller.signal);
          const bytes = new Uint8Array(await blob.arrayBuffer());
          state.collectionSessionFiles.set(idx, { name: filename, bytes });
          if (row) {
            row.classList.remove("is-active");
            row.classList.add("is-done");
          }
          if (st) {
            st.className = "col-track-state ok";
            st.textContent = "✓";
            st.title = filename;
          }
        } catch (err) {
          if (controller.signal.aborted) {
            if (row) row.classList.remove("is-active");
            if (st) st.textContent = "";
            break;
          }
          newFailed.push(idx);
          if (row) {
            row.classList.remove("is-active");
            row.classList.add("is-err");
          }
          if (st) {
            st.className = "col-track-state err";
            st.textContent = "✕";
            st.title = err.message || "Не удалось скачать";
          }
        }

        doneCount += 1;
        els.colProgressFill.style.width = `${Math.round((doneCount / total) * 100)}%`;
        els.colProgressText.textContent = `Готово ${doneCount} из ${total}...`;
      }
    }

    await Promise.all(Array.from({ length: CONCURRENCY }, () => worker()));

    const wasAborted = controller.signal.aborted;
    state.collectionAbort = null;
    state.collectionFailedIndices = newFailed.sort((a, b) => a - b);
    els.colDownloadZipBtn.querySelector(".spinner").classList.add("hidden");
    els.colCancelBtn.classList.add("hidden");
    updateCollectionSelectedButton();
    updateCollectionRetryButton();

    const orderedDownloaded = Array.from(state.collectionSessionFiles.entries())
      .sort((a, b) => a[0] - b[0])
      .map((entry) => entry[1]);

    if (orderedDownloaded.length > 0) {
      els.colProgressText.textContent = `Собираем ZIP-архив (${orderedDownloaded.length} MP3)...`;
      const zipBlob = buildStoreZip(orderedDownloaded);
      const zipName = `${sanitizeDisplayFilename(data.title || "playlist")}.zip`;
      triggerBrowserDownload(zipBlob, zipName);
      const suffix = state.collectionFailedIndices.length > 0
        ? ` (не удалось скачать: ${state.collectionFailedIndices.length} — можно повторить)`
        : "";
      const prefix = wasAborted ? "Остановлено — сохранено" : "Готово";
      setStatus(els.colStatus, `${prefix}: ${zipName} — ${pluralTracks(orderedDownloaded.length)}${suffix}`, "ok");
      els.colProgressText.textContent = `Готово: ${orderedDownloaded.length} MP3`;
    } else if (wasAborted) {
      setStatus(els.colStatus, "Выгрузка остановлена.", "");
    } else {
      setStatus(els.colStatus, "Не удалось скачать выбранные треки.", "err");
    }
  }

  function formatSizeMb(mb) {
    if (!mb || !Number.isFinite(mb)) return "MP4";
    if (mb >= 1024) return `~${(mb / 1024).toFixed(1)} GB`;
    return `~${mb} MB`;
  }

  function cleanupActiveVideoStream() {
    if (state.activeVideoEventSource) {
      state.activeVideoEventSource.close();
      state.activeVideoEventSource = null;
    }
    if (state.activeVideoPollTimer) {
      clearInterval(state.activeVideoPollTimer);
      state.activeVideoPollTimer = null;
    }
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

    if (!state.activeVideoJobId) {
      els.downloadMp4Btn.disabled = false;
      setStatus(els.videoStatus, "");
    }
  }

  function renderVideoResult(data) {
    cleanupActiveVideoStream();
    state.activeVideoJobId = null;
    state.videoData = data;

    const availHeights = (data.qualities || []).map((q) => q.height);
    const preferred = loadPrefs().videoQuality;
    if (preferred && availHeights.includes(Number(preferred))) {
      state.selectedQuality = Number(preferred);
    } else {
      state.selectedQuality = data.default_quality || 1080;
    }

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

    els.videoProgressWrap.classList.add("hidden");
    els.videoProgressFill.style.width = "0%";
    els.videoCancelBtn.classList.add("hidden");
    els.videoRedownloadLink.classList.add("hidden");
    setButtonLoading(els.downloadMp4Btn, false);

    els.qualityGrid.innerHTML = "";
    for (const q of data.qualities || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `quality-option${q.height === state.selectedQuality ? " selected" : ""}`;
      btn.dataset.height = String(q.height);

      const titleSpan = document.createElement("span");
      titleSpan.className = "quality-title";
      titleSpan.textContent = q.label;

      const subSpan = document.createElement("span");
      subSpan.className = "quality-sub";
      subSpan.textContent = formatSizeMb(q.est_size_mb);

      btn.append(titleSpan, subSpan);
      btn.addEventListener("click", () => {
        if (state.activeVideoJobId) return;
        state.selectedQuality = q.height;
        savePrefs({ videoQuality: q.height });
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
    els.collectionResult.classList.add("hidden");
    els.movieResult.classList.add("hidden");
    els.videoResult.classList.remove("hidden");
  }

  function isSafeExternalUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url.trim());
  }

  function formatRuntimeMin(mins) {
    if (!mins || !Number.isFinite(mins)) return "";
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    if (h > 0 && m > 0) return `${h} ч ${m} мин`;
    if (h > 0) return `${h} ч`;
    return `${m} мин`;
  }

  function accessPillClass(access) {
    if (access === "free") return "movie-access-pill is-free";
    if (access === "ads") return "movie-access-pill is-ads";
    return "movie-access-pill is-sub";
  }

  function buildWatchOptionRow(opt) {
    const row = document.createElement("div");
    row.className = "movie-option-item";
    row.setAttribute("role", "listitem");

    const main = document.createElement("div");
    main.className = "movie-option-main";

    const top = document.createElement("div");
    top.className = "movie-option-top";

    const platform = document.createElement("span");
    platform.className = "movie-option-platform";
    platform.textContent = opt.platform || "Площадка";
    top.appendChild(platform);

    const acc = document.createElement("span");
    acc.className = accessPillClass(opt.access);
    acc.textContent = opt.access_label || "Бесплатно";
    top.appendChild(acc);

    if (opt.language && opt.language !== "Русский") {
      const lang = document.createElement("span");
      lang.className = "movie-access-pill is-sub";
      lang.textContent = opt.language;
      top.appendChild(lang);
    }

    main.appendChild(top);

    if (opt.title) {
      const titleEl = document.createElement("div");
      titleEl.className = "movie-option-title";
      titleEl.textContent = opt.title;
      titleEl.title = opt.title;
      main.appendChild(titleEl);
    }

    const reasonParts = [];
    if (opt.channel && opt.channel.toLowerCase() !== (opt.platform || "").toLowerCase()) {
      reasonParts.push(opt.channel);
    }
    if (opt.reason) reasonParts.push(opt.reason);
    if (reasonParts.length) {
      const reasonEl = document.createElement("div");
      reasonEl.className = "movie-option-reason";
      reasonEl.textContent = reasonParts.join(" · ");
      main.appendChild(reasonEl);
    }

    row.appendChild(main);

    if (isSafeExternalUrl(opt.url)) {
      const link = document.createElement("a");
      link.className = "btn-ghost btn-sm movie-watch-btn";
      link.href = opt.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "Открыть ↗";
      row.appendChild(link);
    }
    return row;
  }

  function renderMovieAlternatives(candidates, selectedIdx) {
    els.movieAltList.innerHTML = "";
    if (!candidates || candidates.length <= 1) {
      els.movieAlternatives.classList.add("hidden");
      return;
    }

    els.movieAlternatives.classList.remove("hidden");
    els.movieAltToggleLabel.textContent = `Не тот фильм? Ещё варианты (${candidates.length})`;

    candidates.forEach((cand, idx) => {
      const row = document.createElement("div");
      row.className = `alt-item${idx === selectedIdx ? " is-selected" : ""}`;
      row.setAttribute("role", "listitem");

      if (cand.poster_url) {
        const img = document.createElement("img");
        img.className = "alt-cover";
        img.alt = "";
        img.loading = "lazy";
        img.src = apiUrl(`/api/cover-proxy?url=${encodeURIComponent(cand.poster_url)}`);
        img.addEventListener("error", () => {
          const fb = document.createElement("div");
          fb.className = "alt-cover-fallback";
          fb.textContent = "🎬";
          img.replaceWith(fb);
        });
        row.appendChild(img);
      } else {
        const fb = document.createElement("div");
        fb.className = "alt-cover-fallback";
        fb.textContent = "🎬";
        row.appendChild(fb);
      }

      const main = document.createElement("div");
      main.className = "alt-main";

      const titleEl = document.createElement("div");
      titleEl.className = "alt-title";
      titleEl.textContent = cand.title || "Без названия";

      const subParts = [];
      if (cand.year) subParts.push(String(cand.year));
      if (cand.media_type === "tv") subParts.push("Сериал");
      if (cand.original_title && cand.original_title !== cand.title) subParts.push(cand.original_title);
      if (cand.rating) subParts.push(`★ ${cand.rating}`);

      const subEl = document.createElement("div");
      subEl.className = "alt-sub";
      subEl.textContent = subParts.join(" · ") || "Фильм";

      main.append(titleEl, subEl);
      row.appendChild(main);

      row.addEventListener("click", () => {
        if (idx === state.selectedMovieIdx) return;
        selectMovieCandidate(idx);
      });
      els.movieAltList.appendChild(row);
    });
  }

  async function selectMovieCandidate(idx) {
    const cand = state.movieCandidates[idx];
    if (!cand) return;
    state.selectedMovieIdx = idx;
    renderMovieAlternatives(state.movieCandidates, idx);
    els.toggleMovieAltsBtn.setAttribute("aria-expanded", "false");
    els.movieAltList.classList.add("hidden");
    setStatus(els.movieStatus, `Ищем бесплатные варианты для «${cand.title}»...`);

    try {
      const resp = await fetch(apiUrl("/api/movies/watch"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cand),
      });
      if (!resp.ok) {
        throw new Error(await parseErrorResponse(resp));
      }
      const watchData = await resp.json();
      setStatus(els.movieStatus, "");
      renderMovieResult(
        {
          ...watchData,
          candidates: state.movieCandidates,
        },
        idx
      );
    } catch (err) {
      setStatus(els.movieStatus, err.message || "Не удалось подобрать площадки для этого фильма.", "err");
    }
  }

  function renderMovieResult(data, selectedIdx = 0) {
    state.movieData = data;
    const movie = data.movie || {};
    const candidates = Array.isArray(data.candidates) && data.candidates.length ? data.candidates : [movie];
    state.movieCandidates = candidates;
    state.selectedMovieIdx = selectedIdx;

    els.toggleMovieAltsBtn.setAttribute("aria-expanded", "false");
    els.movieAltList.classList.add("hidden");
    renderMovieAlternatives(candidates, selectedIdx);

    // Poster
    if (movie.poster_url) {
      els.moviePosterImg.src = apiUrl(`/api/cover-proxy?url=${encodeURIComponent(movie.poster_url)}`);
      els.moviePosterImg.classList.remove("hidden");
      els.moviePosterFallback.classList.add("hidden");
    } else {
      els.moviePosterImg.removeAttribute("src");
      els.moviePosterImg.classList.add("hidden");
      els.moviePosterFallback.classList.remove("hidden");
    }

    els.movieTitle.textContent = movie.title || "Фильм";

    // Meta row: original title, year, type, duration, rating
    els.movieMetaRow.innerHTML = "";
    if (movie.rating) {
      const ratingEl = document.createElement("span");
      ratingEl.className = "movie-rating-pill";
      ratingEl.textContent = `★ ${movie.rating}`;
      els.movieMetaRow.appendChild(ratingEl);
    }
    const metaParts = [];
    if (movie.year) metaParts.push(String(movie.year));
    if (movie.media_type === "tv") metaParts.push("Сериал");
    if (movie.duration_min) metaParts.push(formatRuntimeMin(movie.duration_min));
    if (movie.original_title && movie.original_title !== movie.title) {
      metaParts.push(movie.original_title);
    }
    if (metaParts.length) {
      const span = document.createElement("span");
      span.textContent = metaParts.join(" · ");
      els.movieMetaRow.appendChild(span);
    }

    // Genres
    els.movieGenres.innerHTML = "";
    const genres = Array.isArray(movie.genres) ? movie.genres.filter(Boolean) : [];
    if (genres.length) {
      genres.forEach((g) => {
        const chip = document.createElement("span");
        chip.className = "movie-genre-chip";
        chip.textContent = g;
        els.movieGenres.appendChild(chip);
      });
      els.movieGenres.classList.remove("hidden");
    } else {
      els.movieGenres.classList.add("hidden");
    }

    // Overview
    if (movie.overview) {
      els.movieOverview.textContent = movie.overview;
      els.movieOverview.classList.remove("hidden");
    } else {
      els.movieOverview.textContent = "";
      els.movieOverview.classList.add("hidden");
    }

    const freeOptions = Array.isArray(data.free_options) ? data.free_options : [];
    const bestOption = data.best_option || null;
    const subOptions = Array.isArray(data.subscription_options) ? data.subscription_options : [];
    const catalogLinks = Array.isArray(data.catalog_links) ? data.catalog_links : [];

    // Header count pill
    if (freeOptions.length > 0) {
      els.movieCountPill.textContent = `Найдено бесплатно: ${freeOptions.length}`;
      els.movieCountPill.classList.remove("hidden");
    } else {
      els.movieCountPill.textContent = "Прямых бесплатных нет";
      els.movieCountPill.classList.remove("hidden");
    }

    // Best option hero card
    els.movieBestWrap.innerHTML = "";
    if (bestOption && isSafeExternalUrl(bestOption.url)) {
      const card = document.createElement("div");
      card.className = "movie-best-card";

      const main = document.createElement("div");
      main.className = "movie-best-main";

      const badges = document.createElement("div");
      badges.className = "movie-best-badges";

      const bestBadge = document.createElement("span");
      bestBadge.className = "movie-badge-best";
      bestBadge.textContent = bestOption.badge || "Лучший вариант";
      badges.appendChild(bestBadge);

      const accessBadge = document.createElement("span");
      accessBadge.className = accessPillClass(bestOption.access);
      accessBadge.textContent = bestOption.access_label || "Бесплатно";
      badges.appendChild(accessBadge);

      if (bestOption.language && bestOption.language !== "Русский") {
        const langBadge = document.createElement("span");
        langBadge.className = "movie-access-pill is-sub";
        langBadge.textContent = bestOption.language;
        badges.appendChild(langBadge);
      }

      const plat = document.createElement("div");
      plat.className = "movie-best-platform";
      plat.textContent = bestOption.channel && bestOption.channel.toLowerCase() !== (bestOption.platform || "").toLowerCase()
        ? `${bestOption.platform} · ${bestOption.channel}`
        : (bestOption.platform || "Бесплатный просмотр");

      const ttl = document.createElement("div");
      ttl.className = "movie-best-title";
      ttl.textContent = bestOption.title || movie.title || "";
      ttl.title = ttl.textContent;

      const reason = document.createElement("div");
      reason.className = "movie-best-reason";
      reason.textContent = bestOption.reason || "Лучший найденный вариант";

      main.append(badges, plat, ttl, reason);

      const watchBtn = document.createElement("a");
      watchBtn.className = "btn-primary movie-watch-btn";
      watchBtn.href = bestOption.url;
      watchBtn.target = "_blank";
      watchBtn.rel = "noopener noreferrer";
      watchBtn.textContent = "Смотреть бесплатно ↗";

      card.append(main, watchBtn);
      els.movieBestWrap.appendChild(card);
      els.movieBestWrap.classList.remove("hidden");
      els.movieEmptyNote.classList.add("hidden");
    } else {
      els.movieBestWrap.classList.add("hidden");
      els.movieEmptyNote.classList.remove("hidden");
    }

    // Remaining free/ads options (exclude the best option already shown in the hero card)
    const remainingFree = bestOption
      ? freeOptions.filter((o) => o.url !== bestOption.url)
      : freeOptions;

    els.movieFreeList.innerHTML = "";
    if (remainingFree.length) {
      remainingFree.forEach((opt) => els.movieFreeList.appendChild(buildWatchOptionRow(opt)));
      els.movieFreeSection.classList.remove("hidden");
    } else {
      els.movieFreeSection.classList.add("hidden");
    }

    // Subscription options
    els.movieSubList.innerHTML = "";
    if (subOptions.length) {
      subOptions.forEach((opt) => els.movieSubList.appendChild(buildWatchOptionRow(opt)));
      els.movieSubSection.classList.remove("hidden");
    } else {
      els.movieSubSection.classList.add("hidden");
    }

    // Legal catalog fallback links
    els.movieCatalogList.innerHTML = "";
    if (catalogLinks.length) {
      catalogLinks.forEach((item) => {
        if (!isSafeExternalUrl(item.url)) return;
        const chip = document.createElement("a");
        chip.className = "movie-catalog-chip";
        chip.href = item.url;
        chip.target = "_blank";
        chip.rel = "noopener noreferrer";
        chip.title = item.reason || item.title || "";
        chip.setAttribute("role", "listitem");

        const nameSpan = document.createElement("span");
        nameSpan.textContent = item.platform;
        const arrow = document.createElement("span");
        arrow.className = "arrow";
        arrow.textContent = "↗";
        chip.append(nameSpan, arrow);
        els.movieCatalogList.appendChild(chip);
      });
      els.movieCatalogSection.classList.remove("hidden");
    } else {
      els.movieCatalogSection.classList.add("hidden");
    }

    const sources = Array.isArray(data.sources_checked) ? data.sources_checked : [];
    els.movieSourcesNote.textContent = sources.length
      ? `Проверено: ${sources.join(", ")} · только легальные источники`
      : "Только легальные источники";

    setStatus(els.movieStatus, "");
    els.audioResult.classList.add("hidden");
    els.collectionResult.classList.add("hidden");
    els.videoResult.classList.add("hidden");
    els.movieResult.classList.remove("hidden");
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

  function triggerNativeUrlDownload(url, filename) {
    const a = document.createElement("a");
    a.href = url;
    if (filename) a.download = filename;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  async function checkServerHealth(showModalMsg = false, retryBudget = 2) {
    if (isStaticHostWithoutApi()) {
      els.serverDot.className = "status-dot offline";
      els.serverLabel.textContent = "Указать сервер";
      els.serverBanner.classList.remove("hidden");
      return false;
    }

    const slowTimer = setTimeout(() => {
      els.serverDot.className = "status-dot waking";
      els.serverLabel.textContent = "Пробуждаем...";
    }, 1400);

    try {
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 18000);
      const resp = await fetch(apiUrl("/api/health"), { method: "GET", signal: controller.signal });
      clearTimeout(timeoutId);
      clearTimeout(slowTimer);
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
      clearTimeout(slowTimer);
      if (retryBudget > 0 && !showModalMsg) {
        els.serverDot.className = "status-dot waking";
        els.serverLabel.textContent = "Пробуждаем...";
        await new Promise((r) => setTimeout(r, 2800));
        return checkServerHealth(false, retryBudget - 1);
      }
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

  async function runInspect() {
    const url = els.urlInput.value.trim();
    if (!url) {
      showError(
        state.mode === "video"
          ? "Вставьте ссылку на видео с YouTube."
          : state.mode === "movie"
            ? "Введите название фильма или сериала."
            : "Вставьте ссылку или введите название трека."
      );
      return;
    }

    showError("");
    stopPreviewPlayback();
    setButtonLoading(els.inspectBtn, true, "Ищем...");

    try {
      if (state.mode === "movie") {
        const resp = await fetch(apiUrl("/api/movies/search"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query: url }),
        });
        if (!resp.ok) {
          throw new Error(await parseErrorResponse(resp));
        }
        const data = await resp.json();
        renderMovieResult(data, 0);
        const movieTitle = data.movie?.title || url;
        const movieYear = data.movie?.year ? ` (${data.movie.year})` : "";
        addHistoryItem({ query: url, label: `${movieTitle}${movieYear}`, mode: "movie" });
        return;
      }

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
        addHistoryItem({ query: data.source_url || url, label: data.title || url, mode: "video" });
      } else if (data.kind === "collection") {
        renderCollectionResult(data);
        addHistoryItem({ query: data.source_url || url, label: data.title || url, mode: "audio" });
      } else {
        renderAudioResult(data);
        const histLabel = data.artist ? `${data.artist} – ${data.title}` : (data.title || url);
        addHistoryItem({ query: data.source_url || url, label: histLabel, mode: "audio" });
      }
    } catch (err) {
      const msg = err instanceof TypeError
        ? "Нет связи с сервером. Проверьте, запущен ли бэкенд (кнопка «Сервер» сверху)."
        : err.message;
      showError(msg);
    } finally {
      setButtonLoading(els.inspectBtn, false);
    }
  }

  // Event listeners
  els.modeAudioBtn.addEventListener("click", () => switchMode("audio"));
  els.modeVideoBtn.addEventListener("click", () => switchMode("video"));
  els.modeMovieBtn.addEventListener("click", () => switchMode("movie"));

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

  els.clearHistoryBtn.addEventListener("click", () => {
    try {
      localStorage.removeItem(STORAGE_HISTORY_KEY);
    } catch {
      // ignore
    }
    renderHistory();
  });

  els.inspectForm.addEventListener("submit", (e) => {
    e.preventDefault();
    runInspect();
  });

  // Search alternatives toggle
  els.toggleAltsBtn.addEventListener("click", () => {
    const expanded = els.toggleAltsBtn.getAttribute("aria-expanded") === "true";
    els.toggleAltsBtn.setAttribute("aria-expanded", String(!expanded));
    els.altList.classList.toggle("hidden", expanded);
  });

  els.toggleMovieAltsBtn.addEventListener("click", () => {
    const expanded = els.toggleMovieAltsBtn.getAttribute("aria-expanded") === "true";
    els.toggleMovieAltsBtn.setAttribute("aria-expanded", String(!expanded));
    els.movieAltList.classList.toggle("hidden", expanded);
  });

  els.moviePosterImg.addEventListener("error", () => {
    els.moviePosterImg.classList.add("hidden");
    els.moviePosterFallback.classList.remove("hidden");
  });

  // Swap Artist <-> Title button
  els.swapArtistTitleBtn.addEventListener("click", () => {
    const a = els.artistInput.value;
    els.artistInput.value = els.titleInput.value;
    els.titleInput.value = a;
    updateTelegramPreview();
  });

  // Playlist / Album batch download controls
  els.colCoverImg.addEventListener("error", () => {
    els.colCoverImg.classList.add("hidden");
    els.colCoverFallback.classList.remove("hidden");
  });

  els.colSelectAll.addEventListener("change", () => {
    const checked = els.colSelectAll.checked;
    els.colTrackList.querySelectorAll(".col-track-check").forEach((c) => {
      c.checked = checked;
    });
    updateCollectionSelectedButton();
  });

  els.colBitrateSelect.addEventListener("change", () => {
    const val = els.colBitrateSelect.value;
    els.bitrateSelect.value = val;
    savePrefs({ bitrate: val });
  });

  els.colCancelBtn.addEventListener("click", () => {
    if (state.collectionAbort) {
      state.collectionAbort.abort();
    }
  });

  els.colDownloadZipBtn.addEventListener("click", () => {
    const checks = Array.from(els.colTrackList.querySelectorAll(".col-track-check"));
    const selectedIndices = checks
      .filter((c) => c.checked)
      .map((c) => Number(c.dataset.index));
    runCollectionBatch(selectedIndices, false);
  });

  els.colRetryFailedBtn.addEventListener("click", () => {
    if (!state.collectionFailedIndices.length) return;
    runCollectionBatch([...state.collectionFailedIndices], true);
  });

  // Live Telegram preview updates + persist bitrate
  [els.artistInput, els.titleInput, els.albumInput].forEach((input) => {
    input.addEventListener("input", updateTelegramPreview);
    input.addEventListener("change", updateTelegramPreview);
  });

  els.bitrateSelect.addEventListener("change", () => {
    const val = els.bitrateSelect.value;
    els.colBitrateSelect.value = val;
    savePrefs({ bitrate: val });
    updateTelegramPreview();
  });

  // Telegram cover click: always play/pause track preview (with lazy catalog/prefetch fallback)
  const openCoverPicker = () => els.coverFileInput.click();
  els.coverPickBtn.addEventListener("click", () => {
    if (!state.audioData) return;
    toggleTrackPreview(state.audioData, els.coverPickBtn, {
      allowPrefetchWait: true,
      statusEl: els.audioStatus,
    });
  });
  els.changeCoverBtn.addEventListener("click", openCoverPicker);
  els.resetCoverBtn.addEventListener("click", clearCustomCover);

  // Download cover art
  els.downloadCoverBtn.addEventListener("click", async () => {
    const base = sanitizeDisplayFilename(
      els.artistInput.value.trim()
        ? `${els.artistInput.value.trim()} – ${els.titleInput.value.trim() || "cover"}`
        : (els.titleInput.value.trim() || "cover")
    );
    if (state.customCoverFile) {
      const ext = (state.customCoverFile.name.split(".").pop() || "jpg").toLowerCase();
      triggerBrowserDownload(state.customCoverFile, `${base} cover.${ext}`);
      return;
    }
    if (!state.audioData?.cover_url) return;
    try {
      const resp = await fetch(apiUrl(`/api/cover-proxy?url=${encodeURIComponent(state.audioData.cover_url)}`));
      if (!resp.ok) throw new Error("Обложка недоступна.");
      const blob = await resp.blob();
      const ext = blob.type.includes("png") ? "png" : blob.type.includes("webp") ? "webp" : "jpg";
      triggerBrowserDownload(blob, `${base} cover.${ext}`);
    } catch (err) {
      setStatus(els.audioStatus, err.message || "Не удалось скачать обложку.", "err");
    }
  });

  els.coverFileInput.addEventListener("change", () => {
    const file = els.coverFileInput.files?.[0];
    if (!file) return;
    applyCustomCoverFile(file);
  });

  // Drag & Drop cover onto tgStage
  ["dragenter", "dragover"].forEach((evName) => {
    els.tgStage.addEventListener(evName, (ev) => {
      ev.preventDefault();
      els.tgStage.classList.add("is-dragover");
    });
  });
  ["dragleave", "drop"].forEach((evName) => {
    els.tgStage.addEventListener(evName, (ev) => {
      ev.preventDefault();
      els.tgStage.classList.remove("is-dragover");
    });
  });
  els.tgStage.addEventListener("drop", (ev) => {
    const file = ev.dataTransfer?.files?.[0];
    if (file) applyCustomCoverFile(file);
  });

  // Global Ctrl+V clipboard image paste when audio editor is open
  document.addEventListener("paste", (ev) => {
    if (els.audioResult.classList.contains("hidden")) return;
    const items = ev.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          ev.preventDefault();
          applyCustomCoverFile(file);
          return;
        }
      }
    }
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

    stopPreviewPlayback();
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

  // MP4 Streaming Job with live progress + native browser file download
  function handleVideoJobUpdate(job) {
    if (!job || (state.activeVideoJobId && job.job_id && job.job_id !== state.activeVideoJobId)) return;

    const pct = Math.max(0, Math.min(100, Number(job.percent) || 0));
    els.videoProgressFill.style.width = `${Math.max(2, pct)}%`;
    els.videoProgressText.textContent = job.stage_label
      ? `${job.stage_label} ${pct > 0 && pct < 100 ? `(${Math.round(pct)}%)` : ""}`.trim()
      : `Загрузка ${Math.round(pct)}%`;

    const metaParts = [];
    if (job.total_mb > 0) {
      metaParts.push(`${job.downloaded_mb} / ${job.total_mb} МБ`);
    } else if (job.downloaded_mb > 0) {
      metaParts.push(`${job.downloaded_mb} МБ`);
    }
    if (job.speed_mb_s > 0) metaParts.push(`${job.speed_mb_s} МБ/с`);
    if (job.eta_sec > 0) metaParts.push(`~${job.eta_sec}с`);
    els.videoProgressMeta.textContent = metaParts.join(" · ");

    if (job.status === "ready") {
      cleanupActiveVideoStream();
      state.activeVideoJobId = null;
      els.videoCancelBtn.classList.add("hidden");
      setButtonLoading(els.downloadMp4Btn, false);
      els.videoProgressFill.style.width = "100%";

      const fileUrl = apiUrl(job.download_url);
      const sizeText = job.file_size_mb ? ` (${job.file_size_mb} МБ)` : "";
      els.videoRedownloadLink.href = fileUrl;
      els.videoRedownloadLink.download = job.filename || `video_${state.selectedQuality}p.mp4`;
      els.videoRedownloadLink.classList.remove("hidden");
      els.videoProgressText.textContent = `Готово${sizeText}`;
      els.videoProgressMeta.textContent = "";

      triggerNativeUrlDownload(fileUrl, job.filename);
      setStatus(els.videoStatus, `Готово: ${job.filename}${sizeText}`, "ok");
    } else if (job.status === "error") {
      cleanupActiveVideoStream();
      state.activeVideoJobId = null;
      els.videoCancelBtn.classList.add("hidden");
      setButtonLoading(els.downloadMp4Btn, false);
      setStatus(els.videoStatus, job.error || "Не удалось скачать MP4.", "err");
    } else if (job.status === "cancelled") {
      cleanupActiveVideoStream();
      state.activeVideoJobId = null;
      els.videoCancelBtn.classList.add("hidden");
      els.videoProgressWrap.classList.add("hidden");
      setButtonLoading(els.downloadMp4Btn, false);
      setStatus(els.videoStatus, "Скачивание отменено.", "");
    }
  }

  function startVideoJobPolling(jobId) {
    cleanupActiveVideoStream();
    state.activeVideoPollTimer = setInterval(async () => {
      if (state.activeVideoJobId !== jobId) {
        cleanupActiveVideoStream();
        return;
      }
      try {
        const resp = await fetch(apiUrl(`/api/jobs/mp4/${encodeURIComponent(jobId)}`));
        if (!resp.ok) {
          throw new Error(await parseErrorResponse(resp));
        }
        handleVideoJobUpdate(await resp.json());
      } catch (err) {
        cleanupActiveVideoStream();
        state.activeVideoJobId = null;
        els.videoCancelBtn.classList.add("hidden");
        setButtonLoading(els.downloadMp4Btn, false);
        setStatus(els.videoStatus, err.message || "Потеряна связь с задачей скачивания.", "err");
      }
    }, 900);
  }

  els.videoCancelBtn.addEventListener("click", async () => {
    const jobId = state.activeVideoJobId;
    if (!jobId) return;
    cleanupActiveVideoStream();
    state.activeVideoJobId = null;
    els.videoCancelBtn.classList.add("hidden");
    els.videoProgressWrap.classList.add("hidden");
    setButtonLoading(els.downloadMp4Btn, false);
    setStatus(els.videoStatus, "Скачивание отменено.", "");
    fetch(apiUrl(`/api/jobs/mp4/${encodeURIComponent(jobId)}`), { method: "DELETE" }).catch(() => {});
  });

  els.downloadMp4Btn.addEventListener("click", async () => {
    if (!state.videoData || state.activeVideoJobId) return;

    cleanupActiveVideoStream();
    els.videoRedownloadLink.classList.add("hidden");
    els.videoProgressWrap.classList.remove("hidden");
    els.videoProgressFill.style.width = "3%";
    els.videoProgressText.textContent = `Запускаем загрузку (${state.selectedQuality}p)...`;
    els.videoProgressMeta.textContent = "";
    els.videoCancelBtn.classList.remove("hidden");
    setButtonLoading(els.downloadMp4Btn, true, "Собираем MP4...");
    setStatus(els.videoStatus, "");

    try {
      const resp = await fetch(apiUrl("/api/jobs/mp4"), {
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

      const job = await resp.json();
      state.activeVideoJobId = job.job_id;
      handleVideoJobUpdate(job);

      if (job.status === "ready" || job.status === "error" || job.status === "cancelled") {
        return;
      }

      if (typeof EventSource !== "undefined") {
        const es = new EventSource(apiUrl(`/api/jobs/mp4/${encodeURIComponent(job.job_id)}/events`));
        state.activeVideoEventSource = es;
        es.onmessage = (ev) => {
          try {
            handleVideoJobUpdate(JSON.parse(ev.data));
          } catch {
            // ignore malformed frame
          }
        };
        es.onerror = () => {
          if (state.activeVideoJobId === job.job_id) {
            startVideoJobPolling(job.job_id);
          }
        };
      } else {
        startVideoJobPolling(job.job_id);
      }
    } catch (err) {
      cleanupActiveVideoStream();
      state.activeVideoJobId = null;
      els.videoCancelBtn.classList.add("hidden");
      els.videoProgressWrap.classList.add("hidden");
      setButtonLoading(els.downloadMp4Btn, false);
      setStatus(els.videoStatus, err.message || "Не удалось скачать MP4.", "err");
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
    await checkServerHealth(true, 0);
  });

  els.saveApiBaseBtn.addEventListener("click", async () => {
    const val = els.apiBaseInput.value.trim().replace(/\/+$/, "");
    state.apiBase = val;
    if (val) {
      localStorage.setItem(STORAGE_API_KEY, val);
    } else {
      localStorage.removeItem(STORAGE_API_KEY);
    }
    const ok = await checkServerHealth(true, 0);
    if (ok) {
      setTimeout(closeServerModal, 600);
    }
  });

  // Parse URL params & Web Share Target (?url=, ?q=, ?text=, ?title=, ?mode=)
  function handleIncomingShareOrQuery() {
    const params = new URLSearchParams(window.location.search);
    const rawUrl = (params.get("url") || "").trim();
    const rawQ = (params.get("q") || "").trim();
    const rawText = (params.get("text") || "").trim();
    const rawTitle = (params.get("title") || "").trim();
    const rawMode = (params.get("mode") || "").trim().toLowerCase();

    let target = rawUrl || rawQ;
    if (!target && rawText) {
      const urlMatch = rawText.match(/https?:\/\/\S+/i);
      target = urlMatch ? urlMatch[0].replace(/[),.;]+$/, "") : rawText;
    }
    if (!target && rawTitle) {
      target = rawTitle;
    }
    if (!target) return;

    if (rawMode === "video") {
      switchMode("video");
    } else if (rawMode === "movie" || rawMode === "movies") {
      switchMode("movie");
    } else if (rawMode === "audio") {
      switchMode("audio");
    }

    els.urlInput.value = target;
    updateDetectedBadge();
    try {
      window.history.replaceState({}, "", window.location.pathname);
    } catch {
      // ignore
    }
    runInspect();
  }

  // Register lightweight PWA Service Worker
  if ("serviceWorker" in navigator && window.location.protocol !== "file:") {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
  }

  // Initialize UI
  applySavedPrefs();
  renderHistory();
  checkServerHealth(false, 2).then(() => {
    handleIncomingShareOrQuery();
  });
})();
